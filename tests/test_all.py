import json
import os
import re
import socket
import sys
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chronoshield  # noqa
import chronoshield.__main__  # noqa
from chronoshield import analysis, fixtures, presentation, protocol, replay, server  # noqa
from chronoshield.store import Store  # noqa

RUNS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "runs")
# the same nine scenarios recorded on the emulated QNX target (round 2)
TARGET_RUNS = os.path.join(RUNS, "target")
# round 4 on the target, and the same captures projected onto the revision-5
# timing table (20 ms period, 15 ms deadline) by tools/project_timing.py
TARGET4_RUNS = os.path.join(RUNS, "target4")
PROJECTED_RUNS = os.path.join(RUNS, "projected")


def load_capture(name, root=None):
    st = Store()
    with open(os.path.join(root or RUNS, "qnx_emulated_%s.jsonl" % name), "rb") as f:
        for line in f:
            if line.strip():
                st.add_line(line.strip())
    return st


def stream(scn, seed=1):
    s = Store()
    for e in fixtures.generate(scn, seed):
        assert s.add_dict(e)
    return s


class Protocol(unittest.TestCase):
    def test_valid_and_invalid(self):
        good = fixtures.generate("normal")[1]
        protocol.validate(good)
        for bad in ({}, dict(good, v=2), dict(good, kind="x"),
                    dict(good, ts_ns=-1), dict(good, src="evil")):
            with self.assertRaises(protocol.ProtocolError):
                protocol.validate(bad)

    def test_oversize_and_garbage(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_line(b"x" * 5000)
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_line(b"{not json")

    def test_state_aliases_normalised(self):
        ev = {"v": 1, "seq": 9, "ts_ns": 1, "kind": "state", "src": "controller",
              "task": "controller", "state": "running"}
        self.assertEqual(protocol.validate(ev)["state"], "up")
        self.assertEqual(protocol.validate(dict(ev, state="stopped"))["state"], "down")
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(ev, state="sideways"))
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(ev, task="nobody"))

    def test_ipc_error_field(self):
        base = {"v": 1, "seq": 3, "ts_ns": 5, "kind": "ipc", "src": "sensor",
                "frm": "sensor", "to": "controller", "send_ns": 5,
                "reply_ns": 5, "timeout": False}
        self.assertEqual(protocol.validate(dict(base, err="ESRCH"))["err"], "ESRCH")
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(base, err="WAT"))
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(base, err="ETIMEDOUT"))       # timeout is False
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(base, timeout=True, err="ESRCH"))

    def test_malformed_types_are_rejected_not_crashing(self):
        """A malformed value must raise ProtocolError, never TypeError.

        validate() used a list as a dict key (kind, state), which raised
        TypeError out of Store.add_dict/add_line: they only catch
        ProtocolError, so one bad line from the wire killed the ingest loop.
        """
        state = {"v": 1, "seq": 1, "ts_ns": 1, "kind": "state",
                 "src": "sensor", "task": "sensor", "state": "up"}
        job = [e for e in fixtures.generate("normal") if e["kind"] == "job"][0]
        ipc = {"v": 1, "seq": 2, "ts_ns": 3, "kind": "ipc", "src": "sensor",
               "frm": "sensor", "to": "controller", "send_ns": 3,
               "reply_ns": 3, "timeout": False}
        cfg = {"v": 1, "seq": 4, "ts_ns": 5, "kind": "config", "src": "sensor",
               "mutex_protocol": "PTHREAD_PRIO_NONE"}
        bad = [dict(state, state=["up"]),
               dict(state, kind=["state"]),
               dict(state, task=["sensor"]),
               dict(state, src=["sensor"]),
               dict(job, task={"sensor": 1}),
               dict(ipc, timeout="yes"),
               dict(ipc, to=["controller"]),
               dict(cfg, mutex_protocol=["PTHREAD_PRIO_NONE"]),
               dict(cfg, mutex_protocol=7),
               dict(cfg, mutex_protocol="lower case"),
               dict(cfg, mutex_protocol="")]
        for ev in bad:
            with self.assertRaises(protocol.ProtocolError, msg=repr(ev)):
                protocol.validate(ev)
        # and the store counts them as invalid instead of raising
        st = Store()
        self.assertFalse(st.add_dict(dict(state, state=["up"])))
        self.assertEqual(st.stats["invalid"], 1)
        self.assertFalse(st.add_line(json.dumps(dict(state, kind=["state"]))))
        self.assertEqual(st.stats["invalid"], 2)

    def test_config_event_round_trips(self):
        cfg = {"v": 1, "seq": 1, "ts_ns": 0, "kind": "config", "src": "sensor",
               "mutex_protocol": "PTHREAD_PRIO_NONE", "period_ns": 20_000_000,
               "deadline_ns": 15_000_000}
        self.assertEqual(protocol.validate(cfg)["mutex_protocol"],
                         "PTHREAD_PRIO_NONE")
        # a protocol this build does not know is still a valid token
        self.assertEqual(protocol.validate(dict(cfg, mutex_protocol="PTHREAD_FUTURE_ONE"))
                         ["mutex_protocol"], "PTHREAD_FUTURE_ONE")

    def test_job_ordering_rules(self):
        j = [e for e in fixtures.generate("normal") if e["kind"] == "job"][0]
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate(dict(j, end_ns=j["start_ns"] - 1))


class StoreTests(unittest.TestCase):
    def test_dedupe(self):
        s = Store()
        e = fixtures.generate("normal")[0]
        self.assertTrue(s.add(e))
        self.assertFalse(s.add(dict(e)))
        self.assertEqual(s.stats["duplicates"], 1)

    def test_out_of_order_same_result(self):
        evs = fixtures.generate("cpu_load")
        a, b = Store(), Store()
        for e in evs:
            a.add(e)
        for e in reversed(evs):
            b.add(e)
        self.assertEqual(a.events(), b.events())
        ia = [i.id for i in analysis.detect(a.events())]
        ib = [i.id for i in analysis.detect(b.events())]
        self.assertEqual(ia, ib)

    def test_bounded_overflow(self):
        s = Store(max_events=50)
        for e in fixtures.generate("normal"):
            s.add(e)
        self.assertEqual(len(s), 50)
        self.assertGreater(s.stats["dropped_overflow"], 0)


class Priorities(unittest.TestCase):
    """The priority map must match target/csevents.h, or the evidence lies."""

    def test_map_matches_the_target_header(self):
        header = os.path.join(os.path.dirname(__file__), "..", "target",
                              "csevents.h")
        with open(header) as f:
            text = f.read()
        want = {}
        for name, key in (("SENSOR", "sensor"), ("CONTROLLER", "controller"),
                          ("ACTUATOR", "actuator"), ("LOGGER", "logger")):
            m = re.search(r"#define\s+CS_PRIO_%s\s+(\d+)" % name, text)
            self.assertIsNotNone(m, "CS_PRIO_%s missing from csevents.h" % name)
            want[key] = int(m.group(1))
        self.assertEqual(analysis.PRIORITIES, want)

    def test_evidence_cites_the_map(self):
        inc = [i for i in analysis.detect(stream("priority_inversion").events())
               if i.rule == "priority_inversion"]
        self.assertEqual(inc[0].evidence["task_priority"],
                         analysis.PRIORITIES["sensor"])


class Metrics(unittest.TestCase):
    def test_percentiles_nearest_rank(self):
        v = list(range(1, 101))
        self.assertEqual(analysis.percentile(v, 95), 95)
        self.assertEqual(analysis.percentile(v, 99), 99)
        self.assertEqual(analysis.summarize([1, 2, 3, 4])["median"], 2.5)

    def test_job_metrics(self):
        ev = {"expected_release_ns": 100, "actual_release_ns": 110,
              "start_ns": 130, "end_ns": 200, "deadline_ns": 190}
        m = analysis.job_metrics(ev)
        self.assertEqual((m["release_jitter_ns"], m["sched_delay_ns"], m["exec_ns"],
                          m["lateness_ns"], m["miss"]), (10, 20, 70, 10, True))


def _gone_base():
    evs = [{"v": 1, "seq": 1, "ts_ns": 0, "kind": "state", "src": "controller",
            "task": "controller", "state": "up"}]
    for n in range(10):
        evs.append({"v": 1, "seq": n + 2, "ts_ns": n * 10_000_000,
                    "kind": "job", "src": "controller", "task": "controller",
                    "job": n, "expected_release_ns": n * 10_000_000,
                    "actual_release_ns": n * 10_000_000,
                    "start_ns": n * 10_000_000 + 1_000,
                    "end_ns": n * 10_000_000 + 300_000,
                    "deadline_ns": n * 10_000_000 + 7_000_000})
    return evs


def ambiguous_gone_events():
    """Controller silent with only EIO to corroborate: probably gone, unconfirmed."""
    evs = _gone_base()
    for k in range(3):
        evs.append({"v": 1, "seq": 100 + k, "ts_ns": 400_000_000 + k * 10_000_000,
                    "kind": "ipc", "src": "sensor", "frm": "sensor",
                    "to": "controller",
                    "send_ns": 400_000_000 + k * 10_000_000,
                    "reply_ns": 400_000_000 + k * 10_000_000,
                    "timeout": False, "err": "EIO"})
    return [protocol.validate(e) for e in evs]


def silent_gone_events():
    """Controller silent with nothing to explain it."""
    evs = _gone_base()
    evs.append({"v": 1, "seq": 200, "ts_ns": 900_000_000, "kind": "heartbeat",
                "src": "sensor", "task": "sensor"})
    return [protocol.validate(e) for e in evs]


class Incidents(unittest.TestCase):
    def rules(self, scn):
        return {i.rule for i in analysis.detect(stream(scn).events())}

    def test_normal_has_no_misses(self):
        r = self.rules("normal")
        self.assertNotIn("deadline_miss", r)
        self.assertNotIn("heartbeat_timeout", r)
        self.assertNotIn("ipc_timeout", r)
        # a clean baseline run must not produce a single incident
        self.assertEqual(r, set())

    def test_cpu_load(self):
        r = self.rules("cpu_load")
        self.assertIn("deadline_miss", r)
        self.assertIn("consecutive_deadline_misses", r)

    def test_delayed_ipc(self):
        self.assertIn("ipc_delay", self.rules("delayed_ipc"))

    def test_missing_heartbeat(self):
        inc = [i for i in analysis.detect(stream("missing_heartbeat").events())
               if i.rule == "heartbeat_timeout"]
        self.assertTrue(inc)
        self.assertEqual(inc[0].component, "sensor")

    def test_termination_is_reported_as_gone_not_as_a_duplicate_heartbeat(self):
        # the dedicated process-gone rule owns a dead component; the missing
        # heartbeat is the same event and must not be reported twice
        inc = analysis.detect(stream("component_termination").events())
        self.assertIn("component_gone", {i.rule for i in inc})
        self.assertEqual(
            [i.component for i in inc
             if i.rule == "heartbeat_timeout" and i.component == "controller"],
            [])

    def test_heartbeat_timeout_does_not_prescribe_a_restart(self):
        seen = 0
        for name in fixtures.SCENARIOS:
            for i in analysis.detect(stream(name).events()):
                if i.rule != "heartbeat_timeout":
                    continue
                seen += 1
                self.assertNotIn("restart", i.recommendation.lower(), name)
                self.assertIn("not why", i.recommendation, name)
        self.assertGreater(seen, 0)

    def test_only_an_observed_exit_recommends_a_restart(self):
        """This tool never prescribes a restart without an observed exit."""
        cases = [(n, analysis.detect(stream(n).events()))
                 for n in fixtures.SCENARIOS]
        cases.append(("ambiguous-eio", analysis.detect(ambiguous_gone_events())))
        cases.append(("silent-only", analysis.detect(silent_gone_events())))
        if os.path.isdir(TARGET4_RUNS):
            cases.append(("target4-termination", analysis.detect(
                load_capture("component_termination", TARGET4_RUNS).events())))
        confirmed_n = unconfirmed_n = 0
        for name, incidents in cases:
            for i in incidents:
                rec = i.recommendation.lower()
                if (i.rule == "component_gone"
                        and i.evidence.get("confirmed_by")):
                    confirmed_n += 1
                    self.assertIn("restart", rec, (name, rec))
                    continue
                if "restart" in rec:
                    unconfirmed_n += 1
                for phrase in ("restart %s" % i.component, "restart it"):
                    if phrase in rec:
                        self.assertIn("do not " + phrase, rec, (name, rec))
        self.assertGreater(confirmed_n, 0)
        self.assertGreater(unconfirmed_n, 0)

    def test_component_gone_rule(self):
        inc = [i for i in analysis.detect(stream("component_termination").events())
               if i.rule == "component_gone"]
        self.assertEqual([i.component for i in inc], ["controller"])
        self.assertEqual(inc[0].evidence["confirmed_by"], "state=down")
        self.assertEqual(inc[0].severity, "critical")
        self.assertGreater(inc[0].evidence["gap_ns"],
                           inc[0].evidence["silence_limit_ns"])

    def test_component_gone_not_fired_by_missing_heartbeats(self):
        # the sensor keeps running and keeps emitting jobs: it is not gone
        r = self.rules("missing_heartbeat")
        self.assertIn("heartbeat_timeout", r)
        self.assertNotIn("component_gone", r)

    def test_component_gone_not_fired_by_slow_replies(self):
        # message_loss stalls jobs for a while; that is not a dead process
        r = self.rules("message_loss")
        self.assertIn("ipc_timeout", r)
        self.assertNotIn("component_gone", r)

    def test_component_gone_confirmed_by_ipc_error(self):
        evs = [{"v": 1, "seq": 1, "ts_ns": 1, "kind": "state", "src": "controller",
                "task": "controller", "state": "up"}]
        for n in range(2, 8):
            evs.append({"v": 1, "seq": n, "ts_ns": n * 10_000_000, "kind": "job",
                        "src": "controller", "task": "controller", "job": n,
                        "expected_release_ns": n * 10_000_000,
                        "actual_release_ns": n * 10_000_000,
                        "start_ns": n * 10_000_000,
                        "end_ns": n * 10_000_000 + 100_000,
                        "deadline_ns": n * 10_000_000 + 7_000_000})
        evs.append({"v": 1, "seq": 8, "ts_ns": 900_000_000, "kind": "ipc",
                    "src": "sensor", "frm": "sensor", "to": "controller",
                    "send_ns": 900_000_000, "reply_ns": 900_000_000,
                    "timeout": False, "err": "ESRCH"})
        evs.append({"v": 1, "seq": 9, "ts_ns": 2_000_000_000, "kind": "heartbeat",
                    "src": "sensor", "task": "sensor"})
        inc = analysis.detect([protocol.validate(e) for e in evs])
        gone = [i for i in inc if i.rule == "component_gone"]
        self.assertTrue(gone)
        self.assertEqual(gone[0].evidence["confirmed_by"], "ipc ESRCH to controller")
        self.assertIn("ipc_peer_gone", {i.rule for i in inc})

    def test_ipc_peer_gone_rule(self):
        ev = {"v": 1, "seq": 1, "ts_ns": 5, "kind": "ipc", "src": "sensor",
              "frm": "sensor", "to": "controller", "send_ns": 5,
              "reply_ns": 5, "timeout": False, "err": "ESRCH"}
        self.assertEqual([i.rule for i in analysis.detect([ev])], ["ipc_peer_gone"])

    def test_sensor_job_is_a_fraction_of_its_deadline(self):
        # the workload is sized so a clean baseline has no deadline misses:
        # the sensor's job must sit well under half its deadline
        stats = analysis.task_stats(stream("normal").events())["sensor"]
        self.assertLess(stats["latency_ns"]["p99"], 7_500_000)   # half of 15 ms

    def test_priority_inversion_rule(self):
        inc = [i for i in analysis.detect(stream("priority_inversion").events())
               if i.rule == "priority_inversion"]
        # periodic blocking, one incident for the whole episode
        self.assertEqual(len(inc), 1)
        self.assertEqual(inc[0].component, "sensor")
        ev = inc[0].evidence
        self.assertGreaterEqual(ev["blocked_jobs"], 3)
        self.assertGreater(ev["sched_delay_median_ns"], ev["sched_delay_limit_ns"])
        self.assertLessEqual(ev["exec_median_ns"], ev["exec_limit_ns"])
        self.assertIn(inc[0].severity, ("high", "critical"))
        # and the wait really does push the job past its deadline
        self.assertGreater(ev["deadline_misses"], 0)

    def test_intermittent_blocking_is_one_incident(self):
        # blocked jobs separated by two unblocked ones are one episode, not
        # three separate incidents
        evs = []
        seq = 0
        for n in range(40):
            seq += 1
            blocked = 10 <= n < 30 and n % 3 != 2
            evs.append({
                "v": 1, "seq": seq, "ts_ns": n * 10_000_000, "kind": "job",
                "src": "sensor", "task": "sensor", "job": n,
                "expected_release_ns": n * 10_000_000,
                "actual_release_ns": n * 10_000_000,
                "start_ns": n * 10_000_000 + (3_000_000 if blocked else 2_000),
                "end_ns": n * 10_000_000 + (3_000_000 if blocked else 2_000) + 300_000,
                "deadline_ns": n * 10_000_000 + 8_000_000})
        inc = [i for i in analysis.detect([protocol.validate(e) for e in evs])
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        self.assertEqual(inc[0].evidence["blocked_jobs"], 13)

    def test_startup_gap_is_not_component_gone(self):
        # components are up, the sensor starts a second later: the state event
        # must not start the silence clock
        evs = [{"v": 1, "seq": 1, "ts_ns": 1_000_000_000, "kind": "state",
                "src": "controller", "task": "controller", "state": "up"}]
        for n in range(20):
            evs.append({"v": 1, "seq": n + 2, "ts_ns": 2_000_000_000 + n * 10_000_000,
                        "kind": "job", "src": "controller", "task": "controller",
                        "job": n,
                        "expected_release_ns": 2_000_000_000 + n * 10_000_000,
                        "actual_release_ns": 2_000_000_000 + n * 10_000_000,
                        "start_ns": 2_000_000_000 + n * 10_000_000 + 1_000,
                        "end_ns": 2_000_000_000 + n * 10_000_000 + 300_000,
                        "deadline_ns": 2_000_000_000 + n * 10_000_000 + 7_000_000})
        self.assertEqual(
            [i.rule for i in analysis.detect([protocol.validate(e) for e in evs])], [])

    def test_ambiguous_send_error_corroborates_but_is_not_peer_gone(self):
        evs = []
        seq = 0
        for n in range(10):
            seq += 1
            evs.append({"v": 1, "seq": seq, "ts_ns": n * 10_000_000,
                        "kind": "job", "src": "controller", "task": "controller",
                        "job": n,
                        "expected_release_ns": n * 10_000_000,
                        "actual_release_ns": n * 10_000_000,
                        "start_ns": n * 10_000_000 + 1_000,
                        "end_ns": n * 10_000_000 + 300_000,
                        "deadline_ns": n * 10_000_000 + 7_000_000})
        for k in range(3):
            seq += 1
            evs.append({"v": 1, "seq": seq, "ts_ns": 400_000_000 + k * 10_000_000,
                        "kind": "ipc", "src": "sensor", "frm": "sensor",
                        "to": "controller", "send_ns": 400_000_000 + k * 10_000_000,
                        "reply_ns": 400_000_000 + k * 10_000_000,
                        "timeout": False, "err": "EIO"})
        inc = analysis.detect([protocol.validate(e) for e in evs])
        gone = [i for i in inc if i.rule == "component_gone"]
        self.assertTrue(gone)
        self.assertIsNone(gone[0].evidence["confirmed_by"])
        self.assertIn("EIO", gone[0].evidence["corroborated_by"])
        self.assertEqual(gone[0].severity, "critical")
        self.assertNotIn("ipc_peer_gone", {i.rule for i in inc})

    def test_inversion_class_follows_the_recorded_mutex_protocol(self):
        """The finding says what the capture proves, not what we assume.

        The wait is resource blocking: measured. Whether a middle-priority
        thread kept the holder off the CPU is a separate claim, and nothing in
        the stream shows it, so preemption stays suspected. The mutex protocol
        is the fact the stream can settle, and it is recorded in a config
        event: no inheritance means a middle priority *could* have preempted
        the holder, inheritance means it could not.
        """
        evs = fixtures.generate("priority_inversion")
        inc = [i for i in analysis.detect([protocol.validate(e) for e in evs])
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        self.assertEqual(inc[0].evidence["mutex_protocol"], "PTHREAD_PRIO_NONE")
        # the fixture emits spans showing the interference thread burning while
        # the holder was inside its work, so preemption is proved here
        self.assertEqual(inc[0].evidence["inversion_class"],
                         "priority-inversion-preempted")
        self.assertTrue(inc[0].evidence["preemption_proved"])
        self.assertGreaterEqual(
            inc[0].evidence["waits_explained_by_preemption"], 3)

        # same capture, holder inside its slow operation instead: resource
        # blocking, and preemption is not claimed
        slept = [dict(e, name="holder_sleep") if e["kind"] == "span"
                 and e["name"] == "critical_work" else e
                 for e in evs if not (e["kind"] == "span"
                                      and e["name"] == "interference")]
        inc2 = [i for i in analysis.detect([protocol.validate(e) for e in slept])
                if i.rule == "priority_inversion"]
        self.assertEqual(inc2[0].evidence["inversion_class"],
                         "resource-blocking-holder-sleep")
        self.assertFalse(inc2[0].evidence["preemption_proved"])
        self.assertIn("not preemption", inc2[0].suspected_factors[0])

        # no spans at all: the capture cannot attribute the wait
        bare = [e for e in evs if e["kind"] != "span"]
        inc3 = [i for i in analysis.detect([protocol.validate(e) for e in bare])
                if i.rule == "priority_inversion"]
        self.assertEqual(inc3[0].evidence["inversion_class"],
                         "resource-blocking-no-inheritance")
        self.assertFalse(inc3[0].evidence["preemption_proved"])
        self.assertIsNone(inc3[0].evidence["waits_explained_by_preemption"])
        self.assertIn("no span events", inc3[0].suspected_factors[2])

        # inheritance recorded: preemption is ruled out whatever the spans say
        inherited = [dict(e, mutex_protocol="PTHREAD_PRIO_INHERIT")
                     if e["kind"] == "config" else e
                     for e in bare]
        inc4 = [i for i in analysis.detect([protocol.validate(e) for e in inherited])
                if i.rule == "priority_inversion"]
        self.assertEqual(inc4[0].evidence["inversion_class"],
                         "resource-blocking-inheritance")
        self.assertIn("not an inversion", inc4[0].suspected_factors[0])

    @unittest.skipUnless(os.path.isdir(TARGET4_RUNS), "no round-4 captures")
    def test_round4_inversion_cannot_claim_preemption(self):
        inc = [i for i in analysis.detect(load_capture("priority_inversion",
                                                       TARGET4_RUNS).events())
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        self.assertFalse(inc[0].evidence["preemption_proved"])
        self.assertEqual(inc[0].evidence["inversion_class"], "unclassified")
        self.assertEqual(inc[0].evidence["mutex_protocol"], "not recorded")
        self.assertIsNone(inc[0].evidence["waits_explained_by_preemption"])

    def test_inversion_recommendation_points_at_the_critical_section(self):
        inc = [i for i in analysis.detect(stream("priority_inversion").events())
               if i.rule == "priority_inversion"]
        self.assertIn("critical section", inc[0].recommendation)
        self.assertIn("priority inversion", inc[0].recommendation)

    def test_priority_inversion_not_fired_by_cpu_contention(self):
        # cpu_load stretches other components' own work: that explains the wait
        self.assertNotIn("priority_inversion", self.rules("cpu_load"))

    def test_sustained_jitter_threshold_is_reported(self):
        inc = [i for i in analysis.detect(stream("clock_jitter").events())
               if i.rule == "sustained_jitter"]
        self.assertTrue(inc)
        ev = inc[0].evidence
        self.assertIn("limit_ns", ev)
        self.assertIn("baseline_abs_jitter_ns", ev)
        self.assertEqual(ev["baseline_source"], "fault-free-prefix")
        self.assertGreater(ev["mean_abs_jitter_ns"], ev["limit_ns"])
        self.assertIn("corroborated_by", ev)

    def test_ipc_timeout_rule(self):
        ev = {"v": 1, "seq": 1, "ts_ns": 5, "kind": "ipc", "src": "controller",
              "frm": "controller", "to": "actuator", "send_ns": 5,
              "reply_ns": 5, "timeout": True}
        self.assertEqual([i.rule for i in analysis.detect([ev])], ["ipc_timeout"])

    def test_incident_fields_and_labels(self):
        inc = analysis.detect(stream("cpu_load").events())[0].to_dict()
        for k in ("id", "ts_ns", "component", "evidence", "severity",
                  "suspected_factors", "related_seqs", "recommendation",
                  "evidence_class", "downstream"):
            self.assertIn(k, inc)
        self.assertIn(inc["evidence_class"], ("measured", "observed_downstream", "inferred"))

    def test_deterministic(self):
        a = [i.to_dict() for i in analysis.detect(stream("cpu_load", 7).events())]
        b = [i.to_dict() for i in analysis.detect(stream("cpu_load", 7).events())]
        self.assertEqual(a, b)

    def test_dependency_graph(self):
        self.assertEqual(analysis.downstream("sensor"), ["controller", "actuator"])
        self.assertEqual(analysis.downstream("actuator"), [])


@unittest.skipUnless(os.path.isdir(RUNS), "no recorded QNX captures")
class RealCaptures(unittest.TestCase):
    """The nine recorded emulation captures: what the rules do on real data."""

    def rules(self, name):
        return {i.rule for i in analysis.detect(load_capture(name).events())}

    def test_clean_baseline_run_has_no_incidents(self):
        self.assertEqual(self.rules("normal"), set())

    def test_sustained_jitter_only_where_jitter_is_real(self):
        for name in ("cpu_load", "delayed_ipc", "execution_overrun",
                     "message_loss"):
            self.assertIn("sustained_jitter", self.rules(name), name)
        for name in ("normal", "missing_heartbeat", "component_termination"):
            self.assertNotIn("sustained_jitter", self.rules(name), name)

    def test_clock_jitter_capture_reports_jitter_and_no_miss_noise(self):
        # the fault moves the release times; a job that misses its deadline
        # because of that movement is the jitter itself, not a separate
        # deadline problem, so only sustained_jitter may fire here.
        r = self.rules("clock_jitter")
        self.assertNotIn("deadline_miss", r)
        self.assertIn("sustained_jitter",
                      {i.rule for i in analysis.detect(
                          stream("clock_jitter").events())})

    def test_termination_has_an_explicit_process_gone_rule(self):
        inc = [i for i in analysis.detect(load_capture("component_termination").events())
               if i.rule == "component_gone"]
        self.assertEqual([i.component for i in inc], ["controller", "actuator"])
        controller = inc[0]
        self.assertEqual(controller.evidence["confirmed_by"], "state=down")
        self.assertFalse(controller.evidence["resumed"])
        self.assertGreater(controller.evidence["missed_cycles"], 50)
        self.assertIn("ipc_peer_gone", self.rules("component_termination"))

    def test_no_component_gone_in_the_quiet_scenarios(self):
        for name in ("normal", "cpu_load", "delayed_ipc", "execution_overrun",
                     "message_loss", "missing_heartbeat", "priority_inversion"):
            self.assertNotIn("component_gone", self.rules(name), name)

    def test_priority_inversion_is_one_unambiguous_incident(self):
        inc = [i for i in analysis.detect(load_capture("priority_inversion").events())
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        ev = inc[0].evidence
        self.assertEqual(inc[0].component, "sensor")
        self.assertGreaterEqual(ev["blocked_jobs"], 3)
        self.assertGreater(ev["sched_delay_median_ns"], ev["sched_delay_limit_ns"])
        self.assertLessEqual(ev["exec_median_ns"], ev["exec_limit_ns"])
        self.assertLess(ev["episode_ns"], 1_000_000_000)


@unittest.skipUnless(os.path.isdir(TARGET_RUNS), "no target captures")
class TargetCaptures(unittest.TestCase):
    """The nine scenarios recorded on the emulated QNX target (round 2).

    The rules are baseline-relative inside each run, so they must hold on a
    second, noisier capture set without being re-tuned for it.
    """

    def incidents(self, name):
        return analysis.detect(load_capture(name, TARGET_RUNS).events())

    def rules(self, name):
        return {i.rule for i in self.incidents(name)}

    def test_every_quiet_scenario_is_silent(self):
        # the target's own noise floor is what broke round 1
        self.assertEqual(self.rules("normal"), set())

    def test_missing_heartbeat_is_only_a_heartbeat_timeout(self):
        self.assertEqual(self.rules("missing_heartbeat"),
                         {"heartbeat_timeout"})

    def test_priority_inversion_is_one_incident_across_the_whole_episode(self):
        inc = [i for i in self.incidents("priority_inversion")
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        ev = inc[0].evidence
        # one episode from the first blocked job to the last, never split at
        # the fault window boundary
        self.assertGreaterEqual(ev["blocked_jobs"], 3)
        self.assertGreater(ev["last_job"] - ev["first_job"], 10)
        self.assertLess(ev["episode_ns"], 1_000_000_000)
        self.assertEqual(self.rules("priority_inversion"), {"priority_inversion"})

    def test_message_loss_reports_ipc_timeout_not_heartbeat_timeout_only(self):
        inc = self.incidents("message_loss")
        timeouts = [i for i in inc if i.rule == "ipc_timeout"]
        self.assertEqual(len(timeouts), 1)
        self.assertIn("ETIMEDOUT", timeouts[0].evidence["errs"])
        self.assertGreater(timeouts[0].evidence["failed_sends"], 1)

    def test_termination_reports_one_peer_gone_per_peer_with_a_count(self):
        inc = self.incidents("component_termination")
        peer = [i for i in inc if i.rule == "ipc_peer_gone"]
        self.assertEqual(len(peer), 1)
        self.assertEqual(peer[0].evidence["errs"], ["ESRCH"])
        self.assertGreater(peer[0].evidence["failed_sends"], 50)
        gone = [i.component for i in inc if i.rule == "component_gone"]
        self.assertEqual(gone, ["controller", "actuator"])

    @unittest.skipUnless(os.path.isdir(TARGET4_RUNS), "no round-4 captures")
    def test_actuator_silence_is_not_reported_as_a_confirmed_exit(self):
        """Only the controller exits; the actuator is starved of requests.

        The controller calls exit() in that scenario and the actuator keeps
        looping in MsgReceive with nothing to answer. Reporting the actuator as
        a dead process, and telling the operator to restart it, would be wrong.
        """
        inc = analysis.detect(load_capture("component_termination",
                                           TARGET4_RUNS).events())
        gone = {i.component: i for i in inc if i.rule == "component_gone"}
        self.assertEqual(sorted(gone), ["actuator", "controller"])
        ctl, act = gone["controller"], gone["actuator"]
        self.assertTrue(ctl.evidence["exit_observed"])
        self.assertEqual(ctl.evidence["confirmed_by"], "state=down")
        self.assertIn("restart", ctl.recommendation)
        self.assertFalse(act.evidence["exit_observed"])
        self.assertEqual(act.evidence["starved_by"], "controller")
        self.assertIsNone(act.evidence["confirmed_by"])
        self.assertEqual(act.evidence_class, "inferred")
        self.assertIn("Do not restart", act.recommendation)
        self.assertTrue(any("starved of requests" in f
                            for f in act.suspected_factors))

    def test_no_component_gone_where_nothing_died(self):
        for name in ("normal", "clock_jitter", "cpu_load", "delayed_ipc",
                     "execution_overrun", "message_loss", "missing_heartbeat",
                     "priority_inversion"):
            self.assertNotIn("component_gone", self.rules(name), name)

    def test_every_scenario_reports_its_own_fault(self):
        self.assertIn("sustained_jitter", self.rules("clock_jitter"))
        self.assertIn("sustained_jitter", self.rules("cpu_load"))
        self.assertIn("ipc_delay", self.rules("delayed_ipc"))
        self.assertIn("elevated_latency", self.rules("execution_overrun"))
        self.assertIn("deadline_miss", self.rules("cpu_load"))


@unittest.skipUnless(os.path.isdir(PROJECTED_RUNS), "no projected captures")
class ProjectedTiming(unittest.TestCase):
    """The rules against the revision-5 timing table.

    These streams are projections of the round-4 target captures, not
    measurements: same work and same waits, laid on a 20 ms period with a
    15 ms deadline. They exist to check that the timing change did not make a
    clean baseline noisy or cost a scenario its fault.
    """

    def rules(self, name):
        return {i.rule for i in analysis.detect(
            load_capture(name, PROJECTED_RUNS).events())}

    def test_clean_baseline_is_still_silent(self):
        self.assertEqual(self.rules("normal"), set())

    def test_no_deadline_miss_on_a_clean_baseline(self):
        stats = analysis.task_stats(
            load_capture("normal", PROJECTED_RUNS).events())
        for task, s in stats.items():
            self.assertEqual(s["deadline_misses"], 0, task)
            self.assertLess(s["latency_ns"]["p99"], 7_500_000, task)

    def test_every_scenario_still_reports_its_own_fault(self):
        self.assertIn("sustained_jitter", self.rules("clock_jitter"))
        self.assertIn("deadline_miss", self.rules("cpu_load"))
        self.assertIn("ipc_delay", self.rules("delayed_ipc"))
        self.assertIn("elevated_latency", self.rules("execution_overrun"))
        self.assertIn("ipc_timeout", self.rules("message_loss"))
        self.assertEqual(self.rules("missing_heartbeat"), {"heartbeat_timeout"})
        self.assertIn("component_gone", self.rules("component_termination"))

    def test_priority_inversion_is_one_incident(self):
        inc = [i for i in analysis.detect(
            load_capture("priority_inversion", PROJECTED_RUNS).events())
               if i.rule == "priority_inversion"]
        self.assertEqual(len(inc), 1)
        self.assertGreaterEqual(inc[0].evidence["blocked_jobs"], 3)


class Presentation(unittest.TestCase):
    """Presentation mode: same analysis, no performance figures on screen."""

    def state(self, presentation_mode):
        st = stream("cpu_load")
        srv = server.make_dashboard(st, presentation_mode=presentation_mode)
        try:
            return json.loads(urllib.request.urlopen(
                "http://127.0.0.1:%d/api/state" % srv.server_address[1]).read())
        finally:
            srv.shutdown()

    def walk_numbers(self, obj, path=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield from self.walk_numbers(v, path + "/" + str(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                yield from self.walk_numbers(v, path + "/%d" % i)
        else:
            yield path, obj

    def test_off_by_default(self):
        d = self.state(False)
        self.assertFalse(d["presentation"])
        self.assertIn("exec_ns", d["tasks"]["sensor"])
        self.assertIsInstance(d["tasks"]["sensor"]["exec_ns"]["median"], (int, float))

    def test_no_time_figures_in_presentation_mode(self):
        d = self.state(True)
        self.assertTrue(d["presentation"])
        leaks = [p for p, v in self.walk_numbers(d)
                 if p.split("/")[-1].endswith("_ns")
                 and isinstance(v, (int, float)) and not isinstance(v, bool)]
        self.assertEqual(leaks, [])
        # the story survives: names, counts, verdicts
        self.assertGreater(len(d["incidents"]), 0)
        for inc in d["incidents"]:
            self.assertTrue(inc["rule"] and inc["severity"] and inc["recommendation"])
            for k, v in inc["evidence"].items():
                if k.endswith("_ns"):
                    self.assertIsInstance(v, str)

    def test_presentation_mode_redacts_prose(self):
        """Prose must not carry figures either.

        The suspected-factors strings name silence durations and cycle lengths
        ("for N ms", "N missed M ms cycles"), so redacting only the *_ns
        evidence keys left milliseconds on screen under a banner that promises
        figures are withheld.
        """
        for name in ("cpu_load", "component_termination", "priority_inversion"):
            s = stream(name)
            inc = analysis.detect(s.events())
            self.assertTrue(inc)
            for i in inc:
                r = presentation.redact_incident(i.to_dict())
                for text in list(r["suspected_factors"]) + [r["recommendation"]]:
                    self.assertIsNone(re.search(r"\d", text),
                                      "%s: figure left in prose: %r" % (name, text))
            md = replay.report_markdown(s.events(), inc, s.origin,
                                        presentation_mode=True)
            self.assertIsNone(re.search(r"\d+\s*(?:ms|ns|us|s)\b", md),
                              "duration left in the presentation report")
            self.assertIn("suspected:", md)

    def test_presentation_export_carries_no_figures(self):
        s = stream("cpu_load")
        inc = analysis.detect(s.events())
        blob = replay.to_json(s.events(), inc, analysis.task_stats(s.events()),
                              s.origin, presentation_mode=True)
        self.assertIn("withheld in presentation mode", blob)
        self.assertIsNone(re.search(r"\d{6,}", blob))
        raw = replay.to_json(s.events(), inc, analysis.task_stats(s.events()),
                             s.origin)
        self.assertGreater(len(raw), len(blob))

    def test_presentation_refuses_raw_exports(self):
        path = os.path.join(RUNS, "qnx_emulated_cpu_load.jsonl")
        out = "/tmp/csx-presentation-refused.csv"
        if os.path.exists(out):
            os.remove(out)
        rc = chronoshield.__main__.main(["report", path, "--presentation",
                                         "--csv", out])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(out))

    def test_analysis_is_unchanged(self):
        evs = stream("cpu_load").events()
        plain = [i.to_dict() for i in analysis.detect(evs)]
        redacted = presentation.redact_state(
            {"tasks": {}, "ipc": {}, "incidents": plain, "faults": [], "recent": []})
        self.assertEqual([i["id"] for i in plain],
                         [i["id"] for i in redacted["incidents"]])
        self.assertEqual([i["rule"] for i in plain],
                         [i["rule"] for i in redacted["incidents"]])

    def test_report_hides_columns_and_evidence(self):
        s = stream("cpu_load")
        evs, inc = s.events(), analysis.detect(s.events())
        md = replay.report_markdown(evs, inc, s.origin, presentation_mode=True)
        self.assertIn("PRESENTATION MODE", md)
        self.assertNotIn("exec median ns", md)
        self.assertNotIn("median %s ns" % inc[0].evidence.get("exec_ns", ""), md)
        self.assertIn("above threshold", md)
        plain = replay.report_markdown(evs, inc, s.origin)
        self.assertIn("exec median ns", plain)


class Replay(unittest.TestCase):
    def test_filter_compare_export(self):
        s = stream("cpu_load")
        evs = s.events()
        inc = analysis.detect(evs)
        rp = replay.Replay(evs, s.origin)
        ctl = rp.filter(component="controller", kind="job")
        self.assertTrue(all(e["task"] == "controller" for e in ctl))
        cmp_ = rp.compare(inc[0])
        self.assertIn("controller", cmp_["after"])
        js = json.loads(replay.to_json(evs, inc, analysis.task_stats(evs), s.origin))
        self.assertEqual(js["origin"], "host-fixture")
        csv_text = replay.events_to_csv(evs)
        self.assertTrue(csv_text.startswith("seq,ts_ns"))
        self.assertEqual(len(csv_text.strip().split("\n")), len(evs) + 1)

    def test_report_states_origin(self):
        s = stream("normal")
        md = replay.report_markdown(s.events(), [], s.origin)
        self.assertIn("NOT a QNX measurement", md)


class Network(unittest.TestCase):
    def test_refuses_non_loopback(self):
        with self.assertRaises(ValueError):
            server.make_ingest(Store(), host="0.0.0.0")
        with self.assertRaises(ValueError):
            server.make_dashboard(Store(), host="0.0.0.0")

    def test_ingest_and_dashboard(self):
        st = Store()
        ing = server.make_ingest(st)
        port = ing.server_address[1]
        evs = fixtures.generate("normal", jobs=20)
        c = socket.create_connection(("127.0.0.1", port))
        for e in evs:
            c.sendall((protocol.dumps(e) + "\n").encode())
        c.sendall(b"garbage\n")
        c.close()
        for _ in range(50):
            if len(st) >= len(evs):
                break
            time.sleep(0.05)
        self.assertEqual(len(st), len(evs))
        self.assertEqual(st.stats["invalid"], 1)
        dash = server.make_dashboard(st)
        url = "http://127.0.0.1:%d" % dash.server_address[1]
        state = json.loads(urllib.request.urlopen(url + "/api/state").read())
        self.assertEqual(state["origin"], "host-fixture")
        html = urllib.request.urlopen(url + "/").read().decode()
        self.assertIn("ChronoShield", html)
        ing.shutdown()
        dash.shutdown()

    def test_oversize_line_dropped(self):
        st = Store()
        ing = server.make_ingest(st)
        c = socket.create_connection(("127.0.0.1", ing.server_address[1]))
        c.sendall(b"x" * 10000 + b"\n")
        c.close()
        time.sleep(0.3)
        self.assertEqual(len(st), 0)
        ing.shutdown()


if __name__ == "__main__":
    unittest.main()
