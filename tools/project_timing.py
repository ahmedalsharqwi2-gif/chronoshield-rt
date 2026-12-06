"""Project a recorded capture onto a different timing table.

This is NOT a measurement and the output is not a capture. It takes a recorded
event stream and lays the same measured work on a new period and a new
deadline, so the rules can be exercised against the timing table the target is
about to be built with:

  * every event's position on the timeline is scaled by new_period/old_period,
    anchored at the first sensor release;
  * every duration is preserved exactly: scheduling delay, execution time,
    round trip, heartbeat gap, silence;
  * each job's deadline becomes its (scaled) expected release plus the new
    deadline.

Because the work and the waits are kept as measured, the projection is
conservative: on the real target the longer period leaves more idle time, so
real waits and latencies should come out at or below these.

usage: python3 tools/project_timing.py SRC_DIR DST_DIR [--period-ns N] [--deadline-ns N]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chronoshield import protocol  # noqa: E402

DEFAULT_PERIOD = 20_000_000
DEFAULT_DEADLINE = 15_000_000


def project(events, period_ns, deadline_ns):
    sensor_jobs = [e for e in events
                   if e["kind"] == "job" and e["task"] == "sensor"]
    if len(sensor_jobs) < 2:
        raise SystemExit("need at least two sensor jobs to find the period")
    exp = sorted(j["expected_release_ns"] for j in sensor_jobs)
    old_period = exp[1] - exp[0]
    scale = period_ns / float(old_period)
    t0 = exp[0]

    def warp(ts):
        return t0 + int(round((ts - t0) * scale))

    out = []
    for e in events:
        ev = dict(e)
        if ev["kind"] == "job":
            expected = warp(ev["expected_release_ns"])
            actual = warp(ev["actual_release_ns"])
            sched = ev["start_ns"] - ev["actual_release_ns"]
            exe = ev["end_ns"] - ev["start_ns"]
            ev["expected_release_ns"] = expected
            ev["actual_release_ns"] = actual
            ev["start_ns"] = actual + sched
            ev["end_ns"] = actual + sched + exe
            ev["deadline_ns"] = expected + deadline_ns
            ev["ts_ns"] = ev["end_ns"]
        elif ev["kind"] == "ipc":
            send = warp(ev["send_ns"])
            rt = ev["reply_ns"] - ev["send_ns"]
            ev["send_ns"] = send
            ev["reply_ns"] = send + rt
            ev["ts_ns"] = ev["reply_ns"]
        else:
            ev["ts_ns"] = warp(ev["ts_ns"])
        out.append(ev)
    out.sort(key=lambda e: (e["ts_ns"], e["src"], e["seq"]))
    return out, old_period


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--period-ns", type=int, default=DEFAULT_PERIOD)
    ap.add_argument("--deadline-ns", type=int, default=DEFAULT_DEADLINE)
    args = ap.parse_args()
    os.makedirs(args.dst, exist_ok=True)
    for name in sorted(os.listdir(args.src)):
        if not name.endswith(".jsonl"):
            continue
        events = []
        with open(os.path.join(args.src, name), "rb") as f:
            for line in f:
                if line.strip():
                    events.append(protocol.validate(json.loads(line)))
        events.sort(key=lambda e: (e["ts_ns"], e["src"], e["seq"]))
        projected, old = project(events, args.period_ns, args.deadline_ns)
        with open(os.path.join(args.dst, name), "w") as f:
            for ev in projected:
                f.write(json.dumps(ev, sort_keys=True) + "\n")
        print("%-40s period %d -> %d ns, deadline %d ns"
              % (name, old, args.period_ns, args.deadline_ns))


if __name__ == "__main__":
    main()
