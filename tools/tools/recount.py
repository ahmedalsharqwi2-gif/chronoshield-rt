#!/usr/bin/env python3
"""Print the count table for one or more ChronoShield streams.

Reads any ChronoShield JSONL stream: a recorded QNX capture, or a synthetic stream from
`python3 -m chronoshield fixture <scenario>`. Prints the same shape of counts that
docs/evidence/r7-counts.md publishes - per task: jobs, misses, incidents, and how many
incidents fired before the injected fault window. Nothing here is a measurement; it is a
count of what the rules detected in the stream you gave it.

Usage:
    python3 tools/recount.py STREAM [STREAM ...]
    python3 -m chronoshield fixture message_loss -o /tmp/ml.jsonl
    python3 tools/recount.py /tmp/ml.jsonl
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chronoshield import analysis
from chronoshield.store import Store


def load(path):
    st = Store()
    with open(path, "rb") as f:
        for line in f:
            if line.strip():
                st.add_line(line.strip())
    return st


def fault_window(events):
    """Start/stop of the injected fault, if the stream has one."""
    start = stop = None
    for ev in events:
        if ev.get("kind") != "fault":
            continue
        if ev.get("state") == "start":
            start = ev["ts_ns"]
        elif ev.get("state") == "stop":
            stop = ev["ts_ns"]
    return start, stop


def counts(path):
    events = load(path).events()
    incidents = analysis.detect(events)
    tasks = analysis.task_stats(events)
    start, stop = fault_window(events)
    if start is None:
        before = 0
    else:
        before = sum(1 for i in incidents if i.ts_ns < start)
    rows = []
    for name in sorted(tasks):
        t = tasks[name]
        rows.append((name, t.get("jobs", 0), t.get("misses", 0)))
    return rows, incidents, before


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[0])
        print("usage: python3 tools/recount.py STREAM [STREAM ...]")
        return 2
    worst = 0
    for path in argv[1:]:
        rows, incidents, before = counts(path)
        print("stream: %s" % os.path.basename(path))
        print("  %-12s %6s %8s" % ("task", "jobs", "misses"))
        for name, jobs, misses in rows:
            print("  %-12s %6d %8d" % (name, jobs, misses))
        print("  incidents: %d (before the fault window: %d)" % (len(incidents), before))
        by_rule = {}
        for i in incidents:
            by_rule[i.rule] = by_rule.get(i.rule, 0) + 1
        print("  incidents by rule: %s" % (", ".join(
            "%s=%d" % (k, by_rule[k]) for k in sorted(by_rule)) or "none"))
        print()
        worst = max(worst, len(incidents))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
