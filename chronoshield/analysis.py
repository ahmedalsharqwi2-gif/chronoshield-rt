"""Timing metrics, rule-based incident detection and dependency analysis.

Evidence classes used in every incident:
  measured             taken directly from a telemetry event
  observed_downstream  a downstream component also shows a measured effect
  inferred             follows only from the configured dependency graph
Suspected causes are hypotheses, never stated as proven facts.

Every rule that judges a run is relative to that same run:

  * each component gets a warm-up window, sized from its own observed startup
    offset (the delay between its first event and its first job), and nothing
    inside that window is judged;
  * each component's baseline is measured from its own fault-free prefix,
    after the warm-up: median and p99 of execution, latency and scheduling
    delay;
  * each ipc peer pair gets its own round-trip baseline from the same prefix;
  * each component's heartbeat cadence is its own measured median gap.

A limit is a multiple of that baseline, with the multiple taken from the
spread measured across the QEMU and target captures (see docs/design.md).
Absolute levels only ever appear as a floor, so a limit can never fall below
the resolution of the measurement itself.

Repeated evidence of one rule on one component is grouped into one episode and
reported as one incident: an episode ends when the rule has been quiet for a
cooldown, and the cooldown is never shorter than one fault cycle of the run.
"""
import hashlib
import math
from dataclasses import dataclass, field

# Configured dependency graph: edges point downstream.
DEPENDENCIES = {"sensor": ["controller"], "controller": ["actuator"],
                "actuator": [], "health": [], "logger": []}

# Thread priorities of the shipped workload, taken from target/csevents.h
# (CS_PRIO_*). On QNX a larger number is a higher priority, so the logger at 40
# outranks the sensor at 30, and the inversion holder at 10 is the lowest
# thread in the run. Used for evidence text only; no rule fires on it.
# test_all.py checks this map against the header.
PRIORITIES = {"logger": 40, "sensor": 30, "controller": 25, "actuator": 20}

# errno names on an ipc event that mean the peer process is not there.
PEER_GONE_ERRS = ("ESRCH", "ENOSYS", "ECONNREFUSED", "EHOSTDOWN")
# errno names that are consistent with a dead peer but are ambiguous on their
# own (QNX returns EIO on a connection whose server has exited). They only
# corroborate a component_gone that the silence already established.
PEER_SUSPECT_ERRS = ("EIO", "EPERM")
# errno names that mean the receiver did not answer in time. A dropped message
# on the target surfaces here, not as a missing heartbeat.
IPC_TIMEOUT_ERRS = ("ETIMEDOUT", "ETIME")


def downstream(component, graph=None):
    graph = graph or DEPENDENCIES
    out, stack = [], list(graph.get(component, []))
    while stack:
        c = stack.pop(0)
        if c not in out:
            out.append(c)
            stack.extend(graph.get(c, []))
    return out


@dataclass
class Thresholds:
    # --- warm-up ---------------------------------------------------------
    # Skipped jobs/seconds at the start of each component. The window is sized
    # from the component's own startup offset, expressed in its own periods.
    warmup_min_periods: int = 1
    warmup_max_periods: int = 20
    # --- baseline sample -------------------------------------------------
    # The baseline samples the whole fault-free prefix: capping the sample
    # would hide the tail that a later window is compared against.
    baseline_min_jobs: int = 10       # below this the prefix is not usable
    # --- deadline_miss ---------------------------------------------------
    # A miss only counts when its latency is this multiple of the run's own
    # baseline p99 latency. Chosen so that a quiet run stays silent and the
    # injected faults are still caught; no measured values are published here
    # (QNX licence 4.6(i)).
    miss_latency_ratio: float = 2.0
    consecutive_misses: int = 3
    # --- elevated_latency ------------------------------------------------
    # Chosen so that a clean run stays silent and every scenario whose own
    # work is stretched is still caught. The ratio is a constant we set, not a
    # measured bound, and no measured values are published here
    # (QNX licence 4.6(i)).
    exec_p99_ratio: float = 2.5       # exec > ratio * baseline p99 exec
    exec_min_ns: int = 200_000        # ... and above this floor
    exec_factor: float = 3.0          # contention test vs baseline median
    # --- sustained_jitter ------------------------------------------------
    jitter_window: int = 10
    jitter_floor_ns: int = 250_000
    jitter_ratio: float = 4.0
    jitter_corroborate: bool = True
    # --- heartbeat_timeout -----------------------------------------------
    hb_ratio: float = 3.0             # gap > ratio * measured median gap
    hb_min_ns: int = 100_000_000      # ... and above this floor
    # --- component_gone --------------------------------------------------
    gone_periods: int = 20
    gone_min_ns: int = 250_000_000
    gone_min_events: int = 5
    # --- priority_inversion ----------------------------------------------
    inv_sched_ratio: float = 4.0      # sched > ratio * baseline p99 sched
    inv_sched_floor_ns: int = 1_000_000
    inv_exec_ratio: float = 2.0       # ... while own exec <= ratio * baseline
    inv_min_blocked: int = 3
    # One episode, one incident. The cooldown merges blocks that are closer
    # together than a fault cycle, and never splits at a fault-window edge.
    inv_min_cooldown_ns: int = 150_000_000
    cooldown_cap_ns: int = 1_000_000_000
    # --- ipc -------------------------------------------------------------
    # Set above the quiet-run tail so that a clean run stays silent, and low
    # enough to catch the scenarios whose fault delays ipc. The ratio is a
    # constant we set, not a measured bound, and no measured values are
    # published here (QNX licence 4.6(i)).
    ipc_ratio: float = 2.5            # round trip > ratio * baseline p99
    ipc_min_ns: int = 1_000_000       # ... and above this floor
    ipc_group_ns: int = 1_000_000_000  # one incident per peer episode


def percentile(sorted_vals, p):
    """Nearest-rank percentile on an already sorted list."""
    if not sorted_vals:
        return None
    k = max(1, math.ceil(p / 100.0 * len(sorted_vals)))
    return sorted_vals[k - 1]


def _median(values):
    vals = sorted(values)
    if not vals:
        return 0
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2


def summarize(values):
    vals = sorted(values)
    if not vals:
        return {"n": 0}
    n = len(vals)
    mid = n // 2
    median = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2
    return {"n": n, "mean": sum(vals) / n, "median": median,
            "p95": percentile(vals, 95), "p99": percentile(vals, 99),
            "max": vals[-1], "min": vals[0]}


def job_metrics(ev):
    return {
        "release_jitter_ns": ev["actual_release_ns"] - ev["expected_release_ns"],
        "sched_delay_ns": ev["start_ns"] - ev["actual_release_ns"],
        "exec_ns": ev["end_ns"] - ev["start_ns"],
        "latency_ns": ev["end_ns"] - ev["actual_release_ns"],
        "lateness_ns": ev["end_ns"] - ev["deadline_ns"],
        "miss": ev["end_ns"] > ev["deadline_ns"],
    }


def task_stats(events):
    """Per-task statistics from job events."""
    per = {}
    for ev in events:
        if ev["kind"] != "job":
            continue
        per.setdefault(ev["task"], []).append(job_metrics(ev))
    out = {}
    for task, ms in per.items():
        out[task] = {
            "jobs": len(ms),
            "deadline_misses": sum(1 for m in ms if m["miss"]),
            "deadline_miss_ratio": sum(1 for m in ms if m["miss"]) / len(ms),
            "exec_ns": summarize([m["exec_ns"] for m in ms]),
            "latency_ns": summarize([m["latency_ns"] for m in ms]),
            "sched_delay_ns": summarize([m["sched_delay_ns"] for m in ms]),
            "release_jitter_abs_ns": summarize(
                [abs(m["release_jitter_ns"]) for m in ms]),
        }
    return out


def ipc_stats(events):
    lat, timeouts = [], 0
    for ev in events:
        if ev["kind"] == "ipc":
            if ev["timeout"] or ev.get("err") in IPC_TIMEOUT_ERRS:
                timeouts += 1
            elif not ev.get("err"):
                lat.append(ev["reply_ns"] - ev["send_ns"])
    return {"round_trip_ns": summarize(lat), "timeouts": timeouts}


def _period_ns(component_events):
    """Median spacing of a component's job events (falls back to heartbeats)."""
    for kind in ("job", "heartbeat"):
        ts = sorted(e["ts_ns"] for e in component_events if e["kind"] == kind)
        gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
        if len(gaps) >= 2:
            return _median(gaps)
    return None


def warmup_end_ns(jobs, first_event_ts, period, th=None):
    """End of a component's warm-up window, sized from its own startup offset.

    The offset is how long the component took between its first event and its
    first job. Expressed in the component's own periods it gives the number of
    periods that startup cost; that many jobs are then skipped, clipped to
    [warmup_min_periods, warmup_max_periods] so the window can neither vanish
    nor swallow the run.
    """
    th = th or Thresholds()
    if not jobs:
        return None, {"offset_ns": 0, "periods": 0}
    first_job = min(j["ts_ns"] for j in jobs)
    offset = max(0, first_job - (first_event_ts if first_event_ts is not None
                                 else first_job))
    if not period:
        periods = th.warmup_min_periods
    else:
        periods = int(round(offset / float(period)))
        periods = max(th.warmup_min_periods,
                      min(th.warmup_max_periods, periods))
    return first_job + periods * (period or 0), {"offset_ns": offset,
                                                 "periods": periods,
                                                 "period_ns": period}


def task_baseline(jobs, faults, th=None, first_event_ts=None):
    """Baseline for one task, measured inside the same run.

    Sample = the task's jobs after its warm-up window and before any fault
    started. Falls back to the whole post-warm-up run when that prefix is too
    short or the run starts inside a fault; the source is recorded so evidence
    can say which one was used.
    """
    th = th or Thresholds()
    jobs = sorted(jobs, key=lambda e: e["ts_ns"])
    if not jobs:
        return {"source": "none", "jobs": 0, "warmup": {}, "warmup_end_ns": None}
    period = _period_ns(jobs)
    warm_end, warm = warmup_end_ns(jobs, first_event_ts, period, th)
    first_fault = min((f["ts_ns"] for f in faults if f["state"] == "start"),
                      default=None)
    after_warm = [j for j in jobs if j["ts_ns"] >= warm_end]
    prefix = [j for j in after_warm
              if first_fault is None or j["ts_ns"] < first_fault]
    if len(prefix) >= th.baseline_min_jobs:
        sample, source = prefix, "fault-free-prefix"
    else:
        sample = after_warm or jobs
        source = "whole-run"
    ms = [job_metrics(j) for j in sample]
    exec_ns = sorted(m["exec_ns"] for m in ms)
    lat_ns = sorted(m["latency_ns"] for m in ms)
    sched_ns = sorted(m["sched_delay_ns"] for m in ms)
    jit_ns = sorted(abs(m["release_jitter_ns"]) for m in ms)
    return {
        "source": source,
        "jobs": len(sample),
        "warmup": warm,
        "warmup_end_ns": warm_end,
        "period_ns": period,
        "median_exec_ns": _median(exec_ns),
        "p99_exec_ns": percentile(exec_ns, 99) if exec_ns else 0,
        "median_latency_ns": _median(lat_ns),
        "p99_latency_ns": percentile(lat_ns, 99) if lat_ns else 0,
        "median_sched_ns": _median(sched_ns),
        "p99_sched_ns": percentile(sched_ns, 99) if sched_ns else 0,
        "median_abs_jitter_ns": _median(jit_ns),
        "p99_abs_jitter_ns": percentile(jit_ns, 99) if jit_ns else 0,
    }


def ipc_baseline(ipc_events, warmup_by_task, faults, th=None):
    """Round-trip baseline per (from, to) pair, from the same fault-free prefix."""
    th = th or Thresholds()
    first_fault = min((f["ts_ns"] for f in faults if f["state"] == "start"),
                      default=None)
    out = {}
    for e in ipc_events:
        if e["timeout"] or e.get("err"):
            continue
        warm = max(warmup_by_task.get(e["frm"]) or 0,
                   warmup_by_task.get(e["to"]) or 0)
        if e["send_ns"] < warm:
            continue
        if first_fault is not None and e["send_ns"] >= first_fault:
            continue
        out.setdefault((e["frm"], e["to"]), []).append(
            e["reply_ns"] - e["send_ns"])
    base = {}
    for key, vals in out.items():
        vals = sorted(vals)
        base[key] = {"source": "fault-free-prefix", "n": len(vals),
                     "median_ns": _median(vals),
                     "p99_ns": percentile(vals, 99) if vals else 0}
    return base


def heartbeat_baseline(beats, warmup_by_task):
    """Median heartbeat gap per task, measured after its warm-up."""
    out = {}
    for task, bs in beats.items():
        ts = sorted(b["ts_ns"] for b in bs
                    if b["ts_ns"] >= (warmup_by_task.get(task) or 0))
        gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
        if gaps:
            out[task] = {"median_gap_ns": _median(gaps), "n": len(gaps),
                         "max_gap_ns": max(gaps)}
    return out


@dataclass
class Incident:
    id: str
    ts_ns: int
    rule: str
    component: str
    severity: str
    evidence: dict
    evidence_class: str
    suspected_factors: list
    related_seqs: list
    recommendation: str
    downstream: dict = field(default_factory=dict)

    def to_dict(self):
        return self.__dict__.copy()


def _iid(rule, component, ts_ns):
    h = hashlib.sha1(("%s|%s|%d" % (rule, component, ts_ns)).encode()).hexdigest()
    return "INC-" + h[:8].upper()


def _overlaps(spans, a, b):
    """True when any (start, stop) span shares time with [a, b)."""
    return any(s < b and a < e for s, e in spans)


def _episodes(hits, cooldown_ns, ts_of=lambda h: h["ts_ns"]):
    """Group hits of one rule on one component into episodes.

    A new episode starts only when the rule has been quiet for longer than the
    cooldown, so a fault that pauses for a few jobs is still one incident and a
    block is never split at a fault-window boundary.
    """
    out = []
    for h in sorted(hits, key=ts_of):
        if out and ts_of(h) - ts_of(out[-1][-1]) <= cooldown_ns:
            out[-1].append(h)
        else:
            out.append([h])
    return out


def _fault_window_ns(faults, cap_ns):
    """Longest start..stop span of a fault in this run, capped."""
    open_at, longest = {}, 0
    for f in sorted(faults, key=lambda e: e["ts_ns"]):
        if f["state"] == "start":
            open_at.setdefault(f["name"], f["ts_ns"])
        elif f["name"] in open_at:
            longest = max(longest, f["ts_ns"] - open_at.pop(f["name"]))
    return min(longest, cap_ns)


def detect(events, th=None, graph=None):
    """Return a list of Incident, deterministic for a given event list."""
    th = th or Thresholds()
    graph = graph or DEPENDENCIES
    events = sorted(events, key=lambda e: (e["ts_ns"], e["src"], e["seq"]))
    incidents = []
    faults = [e for e in events if e["kind"] == "fault"]
    end_ts = events[-1]["ts_ns"] if events else 0

    def active_fault(ts):
        active = {}
        for f in faults:
            if f["ts_ns"] > ts:
                break
            active[f["name"]] = f["state"] == "start"
        return sorted(n for n, on in active.items() if on)

    def add(rule, comp, ts, sev, evid, ecls, factors, seqs, rec):
        incidents.append(Incident(_iid(rule, comp, ts), ts, rule, comp, sev,
                                  evid, ecls, factors, seqs, rec))

    # Workload parameters recorded in the stream (a "config" event). Older
    # captures carry none: a finding then says the protocol was not recorded
    # instead of assuming the QNX default.
    cfg = {}
    for e in events:
        if e["kind"] == "config":
            cfg = e
            break

    # Instrumentation spans: what the holder and the interference thread were
    # doing while a job waited. A capture without them cannot attribute the
    # wait, and the finding says so instead of guessing.
    span_pairs = {name: [] for name in ("critical_section", "critical_work",
                                        "holder_sleep", "interference")}
    open_span = {}
    for e in events:
        if e["kind"] != "span" or e["name"] not in span_pairs:
            continue
        if e["state"] == "start":
            open_span[e["name"]] = e["ts_ns"]
        elif e["name"] in open_span:
            span_pairs[e["name"]].append((open_span.pop(e["name"]), e["ts_ns"]))
    have_spans = any(span_pairs.values())

    jobs = {}
    for e in events:
        if e["kind"] == "job":
            jobs.setdefault(e["task"], []).append(e)
    first_event = {}
    for e in events:
        comp = e.get("task") or e.get("src")
        if comp and (comp not in first_event or e["ts_ns"] < first_event[comp]):
            first_event[comp] = e["ts_ns"]

    # per-task baselines, measured inside this run, after its own warm-up
    baselines = {t: task_baseline(js, faults, th, first_event.get(t))
                 for t, js in jobs.items()}
    warmup_by_task = {t: b.get("warmup_end_ns") for t, b in baselines.items()}
    fault_cycle = _fault_window_ns(faults, th.cooldown_cap_ns)
    cooldown = max(th.inv_min_cooldown_ns, fault_cycle)

    def warmed(task, ts):
        w = warmup_by_task.get(task)
        return w is None or ts >= w

    for task, js in jobs.items():
        base = baselines[task]
        if base["source"] == "none":
            continue
        base_exec = max(base["median_exec_ns"], 1)
        base_exec_p99 = max(base["p99_exec_ns"] or 0, base_exec)
        base_jitter = base["median_abs_jitter_ns"]
        jitter_limit = max(th.jitter_floor_ns, th.jitter_ratio * base_jitter)
        # the inversion limit uses the baseline median, not its p99: a
        # sustained inversion is itself a large share of the run whenever the
        # capture carries no fault marker, and the median stays clean.
        sched_limit = max(th.inv_sched_floor_ns,
                          th.inv_sched_ratio * base["median_sched_ns"])
        exec_limit = th.inv_exec_ratio * base_exec
        lat_limit = max(th.miss_latency_ratio * (base["p99_latency_ns"] or 0),
                        base["median_latency_ns"])

        def emit_inversion(block):
            """One priority_inversion incident per episode of blocked jobs."""
            if len(block) < th.inv_min_blocked:
                return
            first, last = block[0], block[-1]
            lo, hi = first["job_ev"]["ts_ns"], last["job_ev"]["end_ns"]
            # contention explains the wait: some other task's own work was
            # stretched at the same time, so this is load, not a blocked
            # resource.
            contention = sorted({o["task"] for o in events
                                 if o["kind"] == "job" and o["task"] != task
                                 and lo <= o["ts_ns"] <= hi
                                 and job_metrics(o)["exec_ns"]
                                 > th.exec_factor
                                 * max(baselines.get(o["task"], {})
                                       .get("median_exec_ns", 1), 1)})
            if contention:
                return
            inv_windows.append((lo, hi))
            misses = sum(1 for b in block if b["m"]["miss"])
            # What the capture can actually prove. The job waited on a
            # resource held by a lower-priority thread while its own work
            # stayed at baseline: that is resource blocking, measured. Whether
            # a middle-priority thread is what kept the holder off the CPU is
            # a separate claim, and nothing in the stream shows what the
            # holder was doing, so it stays suspected unless the workload
            # rules it out. The mutex protocol is the one fact the stream can
            # settle, and it is recorded in a config event.
            # Attribute each wait to what the instrumentation recorded: the
            # holder inside its own slow operation, or the holder inside its
            # work while the interference thread was burning CPU (on one vCPU
            # those are mutually exclusive, so the second is preemption).
            sleep_n = preempt_n = unexplained = 0
            if have_spans:
                for b in block:
                    w0 = b["job_ev"]["actual_release_ns"]
                    w1 = b["job_ev"]["start_ns"]
                    if _overlaps(span_pairs["holder_sleep"], w0, w1):
                        sleep_n += 1
                    elif (_overlaps(span_pairs["critical_work"], w0, w1)
                          and _overlaps(span_pairs["interference"], w0, w1)):
                        preempt_n += 1
                    else:
                        unexplained += 1
            proto = cfg.get("mutex_protocol")
            preemption_proved = preempt_n >= th.inv_min_blocked
            if preemption_proved:
                inv_class = "priority-inversion-preempted"
                class_note = ("the holder was inside its critical section and "
                              "the interference thread was burning CPU while "
                              "%d of %d jobs waited, so the holder was off the "
                              "CPU inside its section: medium-priority "
                              "preemption (measured)" % (preempt_n, len(block)))
            elif sleep_n >= th.inv_min_blocked:
                inv_class = "resource-blocking-holder-sleep"
                class_note = ("the holder was inside its own slow operation "
                              "while %d of %d jobs waited: the wait is "
                              "resource blocking, not preemption (measured)"
                              % (sleep_n, len(block)))
            elif proto == "PTHREAD_PRIO_NONE":
                inv_class = "resource-blocking-no-inheritance"
                class_note = ("the holder's mutex is PTHREAD_PRIO_NONE, no "
                              "priority inheritance (recorded in the stream), "
                              "so a medium-priority thread could have preempted "
                              "it; the wait itself is resource blocking "
                              "(measured), preemption is suspected")
            elif proto in ("PTHREAD_PRIO_INHERIT", "PTHREAD_PRIO_PROTECT"):
                inv_class = "resource-blocking-inheritance"
                class_note = ("the holder's mutex uses %s (recorded in the "
                              "stream): with inheritance a waiter lends its "
                              "priority to the holder, so medium-priority "
                              "preemption cannot explain the wait (measured); "
                              "this is resource blocking, not an inversion"
                              % proto)
            else:
                inv_class = "unclassified"
                class_note = ("this capture records no mutex protocol, so the "
                              "wait is resource blocking by a lower-priority "
                              "holder; it would be a priority inversion only if "
                              "the holder ran without inheritance (suspected)")
            add("priority_inversion", task, last["job_ev"]["end_ns"],
                "critical" if misses else "high",
                {"first_job": first["job_ev"]["job"],
                 "last_job": last["job_ev"]["job"],
                 "blocked_jobs": len(block),
                 "episode_ns": max(1, hi - lo),
                 "sched_delay_median_ns":
                     _median([b["m"]["sched_delay_ns"] for b in block]),
                 "sched_delay_limit_ns": sched_limit,
                 "baseline_sched_p99_ns": base["p99_sched_ns"],
                 "baseline_sched_ns": base["median_sched_ns"],
                 "exec_median_ns": _median([b["m"]["exec_ns"] for b in block]),
                 "baseline_exec_ns": base_exec,
                 "exec_limit_ns": exec_limit,
                 "deadline_misses": misses,
                 "task_priority": PRIORITIES.get(task),
                 "mutex_protocol": proto or "not recorded",
                 "inversion_class": inv_class,
                 "preemption_proved": preemption_proved,
                 "waits_explained_by_holder_sleep": sleep_n if have_spans else None,
                 "waits_explained_by_preemption": preempt_n if have_spans else None,
                 "waits_unexplained": unexplained if have_spans else None,
                 "baseline_source": base["source"],
                 "warmup_end_ns": base["warmup_end_ns"],
                 "episode_cooldown_ns": cooldown},
                "measured",
                [class_note,
                 "job waited to start while its own execution time stayed at "
                 "baseline (measured)",
                 ("%d of %d waits overlapped the holder's own slow operation, "
                  "%d overlapped its work while the interference thread was "
                  "burning CPU, %d unexplained (measured)"
                  % (sleep_n, len(block), preempt_n, unexplained))
                 if have_spans else
                 ("shared resource held by a lower-priority thread; this "
                  "capture carries no span events, so it does not show what "
                  "kept the holder off the CPU (suspected)")]
                + ["active fault: " + f for f in active_fault(hi)],
                [b["job_ev"]["seq"] for b in block],
                "Look at the critical section first: a blocking call inside "
                "it (a sleep, a slow operation) explains the wait without any "
                "priority inversion. If the section is pure work, check the "
                "priority of every thread that holds the resource and of the "
                "threads between it and the waiter; a holder below the "
                "waiter's priority, preempted by a middle priority, is a "
                "priority inversion.")

        inv_windows = []  # [lo, hi] of every reported inversion episode
        miss_hits = []    # misses that cleared the latency limit
        exec_hits = []    # jobs whose own work cleared the p99 limit
        win = []          # rolling window of (job, metrics)
        jitter_reported = False
        blocked = []      # blocked-before-start jobs in the current episode

        for j in js:
            m = job_metrics(j)
            if not warmed(task, j["ts_ns"]):
                continue
            # --- deadline_miss: over the deadline AND a clear multiple of
            # this run's own baseline latency ------------------------------
            if m["miss"] and m["latency_ns"] > lat_limit:
                miss_hits.append({"job_ev": j, "m": m})
            # --- elevated_latency: own work well above this run's p99 ------
            if (m["exec_ns"] > th.exec_min_ns
                    and m["exec_ns"] > th.exec_p99_ratio * base_exec_p99):
                exec_hits.append({"job_ev": j, "m": m})

            # --- priority_inversion: blocked before start, normal own work --
            if m["sched_delay_ns"] > sched_limit and m["exec_ns"] <= exec_limit:
                blocked.append({"job_ev": j, "m": m})
            else:
                if blocked:
                    # an unblocked job only ends the episode once the cooldown
                    # has passed; a short pause inside a fault cycle does not
                    last = blocked[-1]["job_ev"]["ts_ns"]
                    if j["ts_ns"] - last > cooldown:
                        emit_inversion(blocked)
                        blocked = []

            # --- sustained_jitter: window mean vs this task's own baseline --
            win.append((j, m))
            if len(win) > th.jitter_window:
                win.pop(0)
            if len(win) == th.jitter_window:
                mean = sum(abs(bm["release_jitter_ns"]) for _, bm in win) / len(win)
                if mean <= jitter_limit:
                    jitter_reported = False   # episode over: re-arm the rule
                if mean > jitter_limit and not jitter_reported:
                    window_start = win[0][0]["ts_ns"]
                    window_end = win[-1][0]["ts_ns"]
                    # corroboration counts misses this run's own baseline
                    # already called abnormal, not raw misses: on a clean run
                    # the raw misses are exactly the noise being filtered.
                    window_misses = sum(
                        1 for _, bm in win
                        if bm["miss"] and bm["latency_ns"] > lat_limit)
                    faults_here = active_fault(window_end)
                    corroborated = bool(window_misses or faults_here)
                    if corroborated or not th.jitter_corroborate:
                        add("sustained_jitter", task, window_end, "medium",
                            {"window_jobs": th.jitter_window,
                             "first_job": win[0][0]["job"],
                             "last_job": win[-1][0]["job"],
                             "window_ns": window_end - window_start,
                             "mean_abs_jitter_ns": mean,
                             "limit_ns": jitter_limit,
                             "baseline_abs_jitter_ns": base_jitter,
                             "baseline_source": base["source"],
                             "corroborated_by": (
                                 ("active fault: " + ", ".join(faults_here))
                                 if faults_here else
                                 "%d deadline miss(es) in the same window"
                                 % window_misses)},
                            "measured",
                            ["timer or scheduling disturbance (suspected)"]
                            + ["active fault: " + f for f in faults_here],
                            [b[0]["seq"] for b in win],
                            "Check the timer source and competing "
                            "higher-priority work; compare with the baseline run.")
                        jitter_reported = True  # one incident per episode
                        win = []
        if blocked:
            emit_inversion(blocked)

        # --- one episode, one incident, for the job-level rules ----------
        for ep in _episodes(miss_hits, cooldown,
                            lambda h: h["job_ev"]["ts_ns"]):
            # a job that missed while it was blocked by the inversion is
            # already accounted for there; reporting it again as a deadline
            # problem would describe one episode twice.
            if any(w[0] <= ep[0]["job_ev"]["ts_ns"]
                   and ep[-1]["job_ev"]["ts_ns"] <= w[1] for w in inv_windows):
                continue
            worst = max(ep, key=lambda h: h["m"]["lateness_ns"])
            jobs_in = [h["job_ev"]["job"] for h in ep]
            longest, run_len, prev = 1, 1, None
            for n in jobs_in:
                if prev is not None and n == prev + 1:
                    run_len += 1
                    longest = max(longest, run_len)
                else:
                    run_len = 1
                prev = n
            add("deadline_miss", task, ep[-1]["job_ev"]["end_ns"],
                "high" if longest >= th.consecutive_misses else "low",
                {"misses": len(ep), "first_job": jobs_in[0],
                 "last_job": jobs_in[-1],
                 "worst_lateness_ns": worst["m"]["lateness_ns"],
                 "worst_latency_ns": worst["m"]["latency_ns"],
                 "latency_limit_ns": lat_limit,
                 "baseline_p99_latency_ns": base["p99_latency_ns"],
                 "baseline_source": base["source"],
                 "episode_cooldown_ns": cooldown},
                "measured",
                _factors(worst["m"], active_fault(ep[-1]["job_ev"]["end_ns"])),
                [h["job_ev"]["seq"] for h in ep],
                "Inspect the job's execution time and scheduling delay.")
            if longest >= th.consecutive_misses:
                add("consecutive_deadline_misses", task,
                    ep[-1]["job_ev"]["end_ns"], "high",
                    {"count": len(ep), "longest_run": longest,
                     "first_job": jobs_in[0], "last_job": jobs_in[-1],
                     "latency_limit_ns": lat_limit,
                     "baseline_source": base["source"]}, "measured",
                    _factors(worst["m"], active_fault(ep[-1]["job_ev"]["end_ns"])),
                    [h["job_ev"]["seq"] for h in ep],
                    "Check priorities and CPU load; see the fault timeline.")

        for ep in _episodes(exec_hits, cooldown,
                            lambda h: h["job_ev"]["ts_ns"]):
            worst = max(ep, key=lambda h: h["m"]["exec_ns"])
            add("elevated_latency", task, ep[-1]["job_ev"]["end_ns"], "medium",
                {"jobs": len(ep), "first_job": ep[0]["job_ev"]["job"],
                 "last_job": ep[-1]["job_ev"]["job"],
                 "worst_exec_ns": worst["m"]["exec_ns"],
                 "baseline_p99_ns": base_exec_p99,
                 "baseline_median_ns": base_exec,
                 "baseline_source": base["source"]},
                "measured",
                _factors(worst["m"], active_fault(ep[-1]["job_ev"]["end_ns"])),
                [h["job_ev"]["seq"] for h in ep],
                "Compare with baseline run; look for contention or extra work.")

    # --- heartbeat_timeout: gap against this component's own cadence ------
    beats = {}
    for e in events:
        if e["kind"] == "heartbeat":
            beats.setdefault(e["task"], []).append(e)
    hb_base = heartbeat_baseline(beats, warmup_by_task)
    hb_incidents = []
    for task, bs in beats.items():
        if task not in hb_base:
            continue
        hb_limit = max(th.hb_min_ns, th.hb_ratio * hb_base[task]["median_gap_ns"])
        hits = []
        for prev, nxt in zip(bs, bs[1:] + [None]):
            gap = (nxt["ts_ns"] if nxt else end_ts) - prev["ts_ns"]
            if gap <= hb_limit or not warmed(task, prev["ts_ns"]):
                continue
            hits.append({"ts_ns": prev["ts_ns"] + hb_limit, "gap": gap,
                         "prev": prev, "next": nxt})
        for ep in _episodes(hits, cooldown):
            first = ep[0]
            gap = max(h["gap"] for h in ep)
            hb_incidents.append(
                (task, first["ts_ns"],
                 {"gap_ns": gap, "limit_ns": hb_limit,
                  "baseline_median_gap_ns": hb_base[task]["median_gap_ns"],
                  "missing_cycles": len(ep),
                  "last_heartbeat_ns": first["prev"]["ts_ns"],
                  "baseline_source": "fault-free-prefix"},
                 first["prev"]["seq"],
                 [h["next"]["seq"] for h in ep if h["next"]]))

    # --- component_gone: explicit process-gone rule -----------------------
    # Only periodic evidence counts as activity. A state event is a marker,
    # not a sign of life: counting it turned the startup gap (components up,
    # sensor not started yet) into a false "process gone" in every scenario.
    # A gap is silence between two periodic events, or silence from the last
    # periodic event to the end of the stream.
    periodic = {}
    for e in events:
        if e["kind"] in ("job", "heartbeat"):
            periodic.setdefault(e["src"], []).append(e)
    state_events = [e for e in events if e["kind"] == "state"]
    ipc_events = [e for e in events if e["kind"] == "ipc"]

    def upstream_silent(comp, lo, hi):
        for up, downs in DEPENDENCIES.items():
            if comp in downs:
                if any(s["kind"] == "state" and s.get("task") == up
                       and s["state"] == "down" and lo <= s["ts_ns"] <= hi
                       for s in state_events):
                    return up
        return None

    # A silence is only "the process is gone" when something was seen to
    # happen to the process: a state=down event, or a send that names the dead
    # peer. A component that goes quiet because the process upstream of it
    # stopped sending has not been observed to exit, and reporting it as a
    # death would be an overcall. So the episodes are collected first, and the
    # ones with no exit observed are labelled as downstream inactivity.
    gone_until = {}
    found = []
    confirmed_gone = {}
    for comp, comp_events in periodic.items():
        if len(comp_events) < th.gone_min_events:
            continue
        comp_events = sorted(comp_events, key=lambda e: (e["ts_ns"], e["seq"]))
        period = _period_ns(comp_events)
        limit = max(th.gone_min_ns, th.gone_periods * period) if period \
            else th.gone_min_ns
        for prev, nxt in zip(comp_events, comp_events[1:] + [None]):
            gap = (nxt["ts_ns"] if nxt else end_ts) - prev["ts_ns"]
            if gap <= limit or not warmed(comp, prev["ts_ns"]):
                continue
            lo, hi = prev["ts_ns"], prev["ts_ns"] + gap
            if gone_until.get(comp, 0) >= lo:
                continue          # same silence episode, already reported
            gone_until[comp] = hi + cooldown
            down = [s for s in state_events
                    if s.get("task") == comp and s["state"] == "down"
                    and lo <= s["ts_ns"] <= hi]
            errs = [e for e in ipc_events
                    if e["to"] == comp and e.get("err") in PEER_GONE_ERRS
                    and lo <= e["ts_ns"] <= hi]
            weak = [e for e in ipc_events
                    if e["to"] == comp and e.get("err") in PEER_SUSPECT_ERRS
                    and lo <= e["ts_ns"] <= hi]
            confirmed = "state=down" if down else (
                "ipc %s to %s" % (errs[0]["err"], comp) if errs else None)
            corroborated = None if confirmed else (
                "%d failed sends to %s (%s, ambiguous alone)"
                % (len(weak), comp, weak[0]["err"]) if weak else None)
            if confirmed:
                confirmed_gone[comp] = confirmed
            found.append({"comp": comp, "prev": prev, "nxt": nxt, "gap": gap,
                          "limit": limit, "period": period, "lo": lo, "hi": hi,
                          "confirmed": confirmed, "corroborated": corroborated,
                          "weak": weak, "errs": errs,
                          "cycles": int(gap / period) if period else None})

    for f in found:
        comp, prev, nxt = f["comp"], f["prev"], f["nxt"]
        gap, limit, period, lo, hi = f["gap"], f["limit"], f["period"], f["lo"], f["hi"]
        confirmed, corroborated = f["confirmed"], f["corroborated"]
        up = upstream_silent(comp, lo, hi)
        # the upstream process was itself seen to exit in the same interval:
        # this component is starved of requests, not observed to be dead
        starved_by = up if (up and up in confirmed_gone and not confirmed) else None
        factors = ["no job or heartbeat from %s for %.0f ms (measured)"
                   % (comp, gap / 1e6)]
        if f["cycles"]:
            factors.append("%d missed %d ms cycles (measured)"
                           % (f["cycles"], round((period or 0) / 1e6)))
        if confirmed:
            factors.append("confirmed by " + confirmed)
        elif corroborated:
            factors.append("corroborated by " + corroborated)
        elif starved_by:
            factors.append("no exit observed for %s: no state=down and no failed "
                           "send naming it (measured)" % comp)
            factors.append("upstream %s exited in the same interval, so %s is "
                           "starved of requests rather than seen to stop "
                           "(inferred)" % (starved_by, comp))
        else:
            factors.append("process exited, crashed or was killed (suspected)")
        if up and not starved_by:
            factors.append("upstream %s also silent in the same interval "
                           "(suspected dependency)" % up)
        if confirmed:
            rec = ("%s exited (%s): find out why, restart it and re-check the "
                   "chain." % (comp, confirmed))
        elif starved_by:
            rec = ("Do not restart %s on this evidence: nothing shows it "
                   "exited. It went quiet because %s stopped sending. Restart "
                   "the chain at %s and confirm %s resumes."
                   % (comp, starved_by, starved_by, comp))
        elif corroborated:
            rec = ("%s is probably gone: %s. Establish whether the process "
                   "exited or is refusing connections, then re-check the chain "
                   "from the component that sends to it."
                   % (comp, corroborated))
        else:
            rec = ("%s went silent with no observed exit: check the process and "
                   "its logs before restarting it. Silence alone is not proof "
                   "that it is gone." % comp)
        add("component_gone", comp, prev["ts_ns"] + (limit if not confirmed else 0),
            "critical" if (confirmed or corroborated) else "high",
            {"last_activity_ns": prev["ts_ns"], "last_activity_kind": prev["kind"],
             "last_activity_seq": prev["seq"],
             "gap_ns": gap, "silence_limit_ns": limit,
             "period_ns": period, "missed_cycles": f["cycles"],
             "confirmed_by": confirmed, "corroborated_by": corroborated,
             "exit_observed": bool(confirmed or corroborated),
             "starved_by": starved_by,
             "ipc_errors_to_component": len(f["errs"]) + len(f["weak"]),
             "resumed": bool(nxt)},
            "inferred" if (starved_by and not confirmed) else "measured",
            factors,
            [prev["seq"]] + ([nxt["seq"]] if nxt else []),
            rec)

    # --- ipc rules --------------------------------------------------------
    # One incident per peer episode: a fault that drops 30 messages is one
    # message_loss incident on that peer, not 30 incidents.
    gone_hits, timeout_hits, delay_hits = {}, {}, {}
    ipc_base = ipc_baseline(ipc_events, warmup_by_task, faults, th)
    for e in ipc_events:
        if not warmed(e["frm"], e["send_ns"]):
            continue
        pair = (e["frm"], e["to"])
        err = e.get("err")
        if err in PEER_GONE_ERRS:
            gone_hits.setdefault(pair, []).append(e)
            continue
        if e["timeout"] or err in IPC_TIMEOUT_ERRS:
            timeout_hits.setdefault(pair, []).append(e)
            continue
        if err:
            continue          # ambiguous errno, not a latency sample
        lat = e["reply_ns"] - e["send_ns"]
        b = ipc_base.get(pair)
        limit = max(th.ipc_min_ns, th.ipc_ratio * (b["p99_ns"] if b else 0))
        if lat > limit:
            delay_hits.setdefault(pair, []).append((e, lat, limit, b))

    for (frm, to), hits in gone_hits.items():
        for ep in _episodes(hits, th.ipc_group_ns, lambda h: h["send_ns"]):
            errs = sorted({h.get("err") for h in ep})
            add("ipc_peer_gone", to, ep[0]["send_ns"], "critical",
                {"from": frm, "to": to, "errs": errs,
                 "failed_sends": len(ep),
                 "first_send_ns": ep[0]["send_ns"],
                 "last_send_ns": ep[-1]["send_ns"]},
                "measured",
                ["peer process is not attached or has exited (measured: %s)"
                 % ", ".join(errs),
                 "%d failed send(s) to this peer in one episode (measured)"
                 % len(ep)],
                [h["seq"] for h in ep],
                "Check that the receiving component is running and has "
                "re-attached its name.")

    for (frm, to), hits in timeout_hits.items():
        for ep in _episodes(hits, th.ipc_group_ns, lambda h: h["send_ns"]):
            errs = sorted({h.get("err") or "timeout" for h in ep})
            add("ipc_timeout", to, ep[0]["send_ns"], "high",
                {"from": frm, "to": to, "errs": errs,
                 "failed_sends": len(ep),
                 "first_send_ns": ep[0]["send_ns"],
                 "last_send_ns": ep[-1]["send_ns"]},
                "measured",
                ["receiver did not answer within the send timeout "
                 "(measured: %s)" % ", ".join(errs)]
                + ["active fault: " + f
                   for f in active_fault(ep[0]["send_ns"])],
                [h["seq"] for h in ep],
                "Check the receiving component and its channel: a dropped "
                "message and a stalled receiver both surface here.")

    for (frm, to), hits in delay_hits.items():
        for ep in _episodes(hits, th.ipc_group_ns, lambda h: h[0]["send_ns"]):
            lat = max(h[1] for h in ep)
            b = ep[0][3]
            add("ipc_delay", to, ep[0][0]["send_ns"], "medium",
                {"from": frm, "to": to, "round_trip_ns": lat,
                 "round_trip_limit_ns": ep[0][2],
                 "baseline_p99_ns": (b or {}).get("p99_ns"),
                 "baseline_median_ns": (b or {}).get("median_ns"),
                 "baseline_source": (b or {}).get("source", "none"),
                 "slow_replies": len(ep)},
                "measured", ["receiver slow to reply (suspected)"] +
                ["active fault: " + f for f in active_fault(ep[0][0]["send_ns"])],
                [h[0]["seq"] for h in ep],
                "Check receiver load and message handling time.")

    # --- heartbeat_timeout is not reported when an ipc fault on the same
    # component already explains the silence: the component was alive, its
    # channel was not. -----------------------------------------------------
    ipc_fault_windows = {}
    for inc in incidents:
        if inc.rule in ("ipc_timeout", "ipc_delay", "ipc_peer_gone"):
            lo = inc.evidence.get("first_send_ns", inc.ts_ns)
            hi = inc.evidence.get("last_send_ns", inc.ts_ns)
            ipc_fault_windows.setdefault(inc.component, []).append((lo, hi))

    gone_windows = {}
    for inc in incidents:
        if inc.rule == "component_gone":
            lo = inc.evidence["last_activity_ns"]
            gone_windows.setdefault(inc.component, []).append(
                (lo, lo + inc.evidence["gap_ns"]))

    for task, ts, evid, seq, next_seqs in hb_incidents:
        lo = evid["last_heartbeat_ns"]
        hi = lo + evid["gap_ns"]
        explained = [w for w in ipc_fault_windows.get(task, [])
                     if w[0] <= hi and w[1] >= lo]
        if explained:
            continue
        # a component that is gone already says everything the missing
        # heartbeat would say
        if any(w[0] <= hi and w[1] >= lo for w in gone_windows.get(task, [])):
            continue
        add("heartbeat_timeout", task, ts, "high", evid, "measured",
            ["component stopped, blocked or was terminated (suspected)"]
            + ["active fault: " + f for f in active_fault(hi)],
            [seq] + next_seqs,
            ("No heartbeat from %s for %.0f ms. Establish whether the thread "
             "exited, is blocked in a call, or is being starved of CPU before "
             "acting on it: a missing heartbeat says the thread is not "
             "running, not why." % (task, evid["gap_ns"] / 1e6)))

    # dependency degradation: attach downstream view to each incident
    by_comp = {}
    for inc in incidents:
        by_comp.setdefault(inc.component, []).append(inc)
    for inc in incidents:
        eff = {}
        for d in downstream(inc.component, graph):
            near = [o for o in by_comp.get(d, [])
                    if o.ts_ns >= inc.ts_ns and o.ts_ns - inc.ts_ns < 1_000_000_000]
            eff[d] = ("observed_downstream: %d incident(s) on %s within 1 s after"
                      % (len(near), d)) if near else \
                     "inferred: depends on %s, no measured effect found" % inc.component
        inc.downstream = eff
    return sorted(incidents, key=lambda i: (i.ts_ns, i.id))


def _factors(m, faults):
    out = []
    if m["sched_delay_ns"] > m["exec_ns"]:
        out.append("scheduling delay dominates (suspected: higher-priority work)")
    elif m["exec_ns"] > 0:
        out.append("execution time dominates (suspected: extra work or contention)")
    out += ["active fault: " + f for f in faults]
    return out
