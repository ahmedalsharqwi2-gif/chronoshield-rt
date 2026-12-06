"""Presentation mode: the same analysis, shown with no performance figures.

Why this exists: the QNX licence (QDL 4.6(i)) forbids publishing the results of
a performance or functional evaluation of the licensed software without prior
written consent from BlackBerry. ChronoShield's screens are full of
nanosecond figures, so a screenshot or a video of the default dashboard would
publish exactly what the licence protects.

Presentation mode is a display transform only. analysis.detect() and every
metric are computed exactly as before; nothing is filtered, re-ordered or
re-thresholded. Time-valued measurements (any key ending in "_ns") are
replaced with a qualitative label, and the per-task and IPC tables drop their
nanosecond columns. Names, counts, severities, evidence classes and verdicts
stay, so the story of an incident is still readable on screen.

It is opt-in: `serve --presentation` (or `--no-numbers`) and
`report --presentation`. The default output is unchanged.
"""

import re

MEASUREMENT_SUFFIX = "_ns"

# Any figure inside prose: a number, optionally with a time unit. Redacted from
# the incident prose (suspected_factors, recommendation) as well as from the
# evidence, because "no job or heartbeat for N ms" publishes exactly what the
# nanosecond columns were hiding. A leading '#' or a letter/digit keeps event
# references and identifiers like PTHREAD_PRIO_NONE intact.
_PROSE_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_#.])\d+(?:\.\d+)?(?:\s?(?:ms|ns|us|\u00b5s|s)\b)?")

# evidence key -> the limit it is compared with, for the qualitative verdict
LIMIT_PAIRS = {
    "exec_ns": ("baseline_median_ns",),
    "worst_exec_ns": ("baseline_p99_ns", "baseline_median_ns"),
    "mean_abs_jitter_ns": ("limit_ns",),
    "sched_delay_median_ns": ("sched_delay_limit_ns",),
    "exec_median_ns": ("exec_limit_ns",),
    "gap_ns": ("silence_limit_ns", "limit_ns"),
    "worst_latency_ns": ("latency_limit_ns",),
    "worst_lateness_ns": ("latency_limit_ns",),
    "round_trip_ns": ("round_trip_limit_ns",),
}

# keys that are counts, indices or labels, never a measurement
COUNT_KEYS = ("jobs", "window_jobs", "blocked_jobs", "deadline_misses",
              "missed_cycles", "ipc_errors_to_component", "first_job",
              "last_job", "job", "count", "n", "timeouts", "seq",
              "last_activity_seq", "task_priority", "resumed", "misses",
              "longest_run", "slow_replies", "failed_sends", "window_ns")


def _is_time_value(key, value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and (key.endswith(MEASUREMENT_SUFFIX) or key.endswith("_ns")))


def verdict(key, evidence):
    """Qualitative label for a redacted time value."""
    value = evidence.get(key)
    for limit_key in LIMIT_PAIRS.get(key, ()):
        limit = evidence.get(limit_key)
        if isinstance(limit, (int, float)) and isinstance(value, (int, float)):
            return "above threshold" if value > limit else "within threshold"
    if key.startswith("baseline_") or key.endswith("_limit_ns") \
            or key in ("limit_ns", "period_ns", "timeout_ns"):
        return "withheld"
    return "value withheld"


def redact_prose(text):
    """Replace every figure in a sentence with a placeholder."""
    if not isinstance(text, str):
        return text
    return _PROSE_NUMBER.sub("N", text)


def redact_evidence(evidence):
    return {k: (verdict(k, evidence) if _is_time_value(k, v) else v)
            for k, v in evidence.items()}


def redact_incident(inc):
    out = dict(inc)
    out["evidence"] = redact_evidence(inc.get("evidence") or {})
    # prose carries figures too ("for N ms", "N missed M ms cycles")
    out["suspected_factors"] = [redact_prose(f) for f in
                                inc.get("suspected_factors") or []]
    if inc.get("recommendation"):
        out["recommendation"] = redact_prose(inc["recommendation"])
    # the monotonic timestamp is a clock reading, not a performance figure, but
    # it is still a raw nanosecond value: replace it with its event position so
    # the timeline survives without publishing the number.
    seqs = inc.get("related_seqs") or []
    out.pop("ts_ns", None)
    out["at"] = ("event #%s" % seqs[0]) if seqs else "unknown"
    return out


def redact_summary(summary):
    """Drop the time columns from a summarize() dict, keep n."""
    if not isinstance(summary, dict):
        return summary
    return {k: v for k, v in summary.items()
            if k in COUNT_KEYS and not _is_time_value(k, v)}


def redact_state(payload):
    """Dashboard /api/state payload with every nanosecond figure removed."""
    out = dict(payload)
    out["presentation"] = True
    out["tasks"] = {
        t: {"jobs": s.get("jobs", 0),
            "deadline_misses": s.get("deadline_misses", 0),
            "deadline_miss_ratio": s.get("deadline_miss_ratio", 0),
            "exec_ns": redact_summary(s.get("exec_ns")),
            "sched_delay_ns": redact_summary(s.get("sched_delay_ns"))}
        for t, s in (payload.get("tasks") or {}).items()}
    rt = (payload.get("ipc") or {}).get("round_trip_ns") or {}
    # keep the payload shape stable for the dashboard: only the figures go
    out["ipc"] = {"round_trip_ns": {"n": rt.get("n", 0)},
                  "timeouts": (payload.get("ipc") or {}).get("timeouts", 0),
                  "figures": "withheld"}
    out["incidents"] = [redact_incident(i) for i in payload.get("incidents") or []]
    out["faults"] = [{"seq": f.get("seq"), "name": f.get("name"),
                      "state": f.get("state")}
                     for f in payload.get("faults") or []]
    out["recent"] = [{"task": j.get("task"), "job": j.get("job"),
                      "miss": j.get("end_ns", 0) > j.get("deadline_ns", 0)}
                     for j in payload.get("recent") or []]
    return out
