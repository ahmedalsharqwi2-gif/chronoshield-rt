"""Replay, filtering, before/after comparison and exports (JSON, CSV, report)."""
import csv
import io
import json

from . import analysis, presentation


class Replay:
    """Offline view over recorded events. Always labelled as REPLAY."""
    mode = "replay"

    def __init__(self, events, origin):
        self.events = sorted(events, key=lambda e: (e["ts_ns"], e["src"], e["seq"]))
        self.origin = origin

    def window(self, t0=None, t1=None):
        return [e for e in self.events
                if (t0 is None or e["ts_ns"] >= t0) and (t1 is None or e["ts_ns"] <= t1)]

    def filter(self, component=None, kind=None, t0=None, t1=None):
        return [e for e in self.window(t0, t1)
                if (component is None or e["src"] == component or e.get("task") == component)
                and (kind is None or e["kind"] == kind)]

    def around_incident(self, incident, before_ns=500_000_000, after_ns=500_000_000):
        t = incident["ts_ns"] if isinstance(incident, dict) else incident.ts_ns
        return self.window(t - before_ns, t + after_ns)

    def compare(self, incident, span_ns=1_000_000_000):
        """Before/after task statistics around an incident time."""
        t = incident["ts_ns"] if isinstance(incident, dict) else incident.ts_ns
        before = self.window(t - span_ns, t - 1)
        after = self.window(t, t + span_ns)
        return {"before": analysis.task_stats(before),
                "after": analysis.task_stats(after)}


def to_json(events, incidents, stats, origin, presentation_mode=False):
    if presentation_mode:
        # a presentation-mode export must not carry figures either: incidents
        # are redacted (evidence and prose) and the raw event list is withheld,
        # because every event row is full of nanosecond values.
        return json.dumps({"origin": origin, "mode": "replay",
                           "presentation": True,
                           "stats": "withheld",
                           "incidents": [presentation.redact_incident(i.to_dict())
                                         for i in incidents],
                           "events": "withheld in presentation mode"},
                          indent=1, sort_keys=True)
    return json.dumps({"origin": origin, "mode": "replay",
                       "stats": stats,
                       "incidents": [i.to_dict() for i in incidents],
                       "events": events}, indent=1, sort_keys=True)


CSV_COLS = ["seq", "ts_ns", "src", "kind", "task", "job", "exec_ns",
            "release_jitter_ns", "latency_ns", "lateness_ns", "miss"]


def events_to_csv(events):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLS)
    for e in events:
        row = {"seq": e["seq"], "ts_ns": e["ts_ns"], "src": e["src"],
               "kind": e["kind"], "task": e.get("task", "")}
        if e["kind"] == "job":
            m = analysis.job_metrics(e)
            row.update(job=e["job"], exec_ns=m["exec_ns"],
                       release_jitter_ns=m["release_jitter_ns"],
                       latency_ns=m["latency_ns"], lateness_ns=m["lateness_ns"],
                       miss=int(m["miss"]))
        w.writerow([row.get(c, "") for c in CSV_COLS])
    return buf.getvalue()


def report_markdown(events, incidents, origin, scenario="", presentation_mode=False):
    ts = analysis.task_stats(events)
    ip = analysis.ipc_stats(events)
    lines = ["# ChronoShield RT report", ""]
    if origin == "host-fixture":
        lines += ["**ORIGIN: host-fixture. Synthetic telemetry generated on the host "
                  "to test the host tools. This is NOT a QNX measurement.**", ""]
    else:
        lines += ["Origin: %s. Measured under whatever environment produced this "
                  "stream (for QEMU emulation, results are observations, not "
                  "hard real-time guarantees)." % origin, ""]
    if scenario:
        lines += ["Scenario: %s" % scenario, ""]
    if presentation_mode:
        lines += ["**PRESENTATION MODE: performance figures withheld.** Counts, "
                  "names and verdicts only; see the QNX licence note.", ""]
    lines += ["All workloads are synthetic. Maximum values are observed maxima, "
              "not worst-case bounds.", ""]
    if presentation_mode:
        lines += ["| task | jobs | misses | miss ratio |",
                  "|---|---|---|---|"]
        for t, s in sorted(ts.items()):
            lines.append("| %s | %d | %d | %.3f |" % (
                t, s["jobs"], s["deadline_misses"], s["deadline_miss_ratio"]))
        r = ip["round_trip_ns"]
        lines += ["", "IPC round trips: n=%s, timeouts=%d; median, p95, p99 and "
                  "max withheld" % (r.get("n", 0), ip["timeouts"])]
    else:
        lines += ["| task | jobs | misses | miss ratio | exec median ns | exec p95 ns | exec p99 ns | exec max ns |",
                  "|---|---|---|---|---|---|---|---|"]
        for t, s in sorted(ts.items()):
            e = s["exec_ns"]
            lines.append("| %s | %d | %d | %.3f | %s | %s | %s | %s |" % (
                t, s["jobs"], s["deadline_misses"], s["deadline_miss_ratio"],
                e["median"], e["p95"], e["p99"], e["max"]))
        r = ip["round_trip_ns"]
        lines += ["", "IPC round trips: n=%s, timeouts=%d" % (r.get("n", 0), ip["timeouts"])]
        if r.get("n"):
            lines.append("median %s ns, p95 %s ns, p99 %s ns, max %s ns" % (
                r["median"], r["p95"], r["p99"], r["max"]))
    lines += ["", "## Incidents (%d)" % len(incidents), ""]
    for i in incidents[:50]:
        ev = presentation.redact_evidence(i.evidence) if presentation_mode \
            else i.evidence
        factors = i.suspected_factors
        if presentation_mode:
            factors = [presentation.redact_prose(f) for f in factors]
        lines.append("- %s %s on %s [%s, %s]: %s | suspected: %s" % (
            i.id, i.rule, i.component, i.severity, i.evidence_class,
            json.dumps(ev, sort_keys=True), "; ".join(factors)))
    if len(incidents) > 50:
        lines.append("- ... %d more in the JSON export" % (len(incidents) - 50))
    return "\n".join(lines) + "\n"
