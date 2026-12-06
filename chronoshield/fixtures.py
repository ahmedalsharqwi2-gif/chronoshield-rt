"""HOST-SIDE synthetic telemetry generator.

Produces streams with origin "host-fixture". These exist to test and demo the
host tools. They are NOT measurements of QNX or of any real system.
Deterministic: the same (scenario, seed) always yields the same stream.
"""
import random

from .protocol import PROTOCOL_VERSION

MS = 1_000_000
# The same timing table the target carries: 20 ms period, 15 ms deadline.
PERIOD = {"sensor": 20 * MS, "controller": 20 * MS, "actuator": 20 * MS}
DEADLINE = {"sensor": 15 * MS, "controller": 15 * MS, "actuator": 15 * MS}
# Per-job costs shaped like the measured target: the sensor's job is its own
# sample and the hand-off, so it costs a quarter of the deadline.
BASE_EXEC = {"sensor": 3_500_000, "controller": 3_800_000, "actuator": 800_000}
SCENARIOS = ("normal", "cpu_load", "delayed_ipc", "missing_heartbeat",
             "component_termination", "clock_jitter", "execution_overrun",
             "message_loss", "priority_inversion")


def generate(scenario="normal", seed=1, jobs=300, fault_start=100, fault_end=160):
    if scenario not in SCENARIOS:
        raise ValueError("unknown scenario")
    rng = random.Random(seed)
    seqs = {}
    out = []

    def emit(src, ts, kind, **kw):
        seqs[src] = seqs.get(src, 0) + 1
        ev = {"v": PROTOCOL_VERSION, "seq": seqs[src], "ts_ns": ts, "kind": kind,
              "src": src}
        ev.update(kw)
        out.append(ev)

    emit("logger", 0, "hello", origin="host-fixture")
    # workload parameters, the same way the target records them: the mutex the
    # inversion scenario waits on is set to PTHREAD_PRIO_NONE on the target, so
    # the fixture declares the same protocol and the detector's class is the
    # same for fixture and target captures.
    emit("sensor", 0, "config", mutex_protocol="PTHREAD_PRIO_NONE",
         period_ns=PERIOD["sensor"], deadline_ns=DEADLINE["sensor"])
    if scenario != "normal":
        grid = PERIOD["sensor"]
        emit("logger", fault_start * grid, "fault", name=scenario, state="start")
        emit("logger", fault_end * grid, "fault", name=scenario, state="stop")
    for task in PERIOD:
        emit(task, 0, "state", task=task, state="up")
    for n in range(jobs):
        faulty = fault_start <= n < fault_end
        for task in PERIOD:
            if scenario == "component_termination" and task == "controller" \
                    and faulty:
                continue  # controller is down: no jobs, no heartbeats
            exp = n * PERIOD[task] + {"sensor": 0, "controller": 2 * MS,
                                      "actuator": 4 * MS}[task]
            jitter = rng.randint(0, 60_000)
            rel = exp + jitter
            delay = rng.randint(5_000, 40_000)
            ex = BASE_EXEC[task] + rng.randint(0, 80_000)
            if scenario == "cpu_load" and faulty and task == "controller":
                # extra CPU burned inside the job, the way the target does it:
                # the wait before start stays at baseline, the work does not
                ex += 14 * MS
            if scenario == "clock_jitter" and faulty and task == "sensor":
                rel = max(0, exp + rng.randint(-8 * MS, 8 * MS))
            if scenario == "execution_overrun" and faulty and task == "actuator":
                ex += 18 * MS
            if scenario == "message_loss" and faulty and task == "sensor":
                ex += 45 * MS          # waits out the ipc timeout
            if scenario == "priority_inversion" and faulty and task == "sensor" \
                    and n % 4 != 3:
                # blocked before it can start: the wait lands in scheduling
                # delay, the job's own execution stays at baseline. The
                # blocking is periodic (one job in four gets through), like a
                # resource held on its own cycle, not a constant stall. The
                # wait is longer than the deadline margin the sensor's own job
                # leaves, so the job really does miss while it waits.
                delay += 14 * MS
                # instrumentation, the way the target emits it: the holder is
                # inside its critical section, inside its work, and the
                # interference thread burns CPU while the job waits
                emit("sensor", rel, "span", name="critical_section", state="start")
                emit("sensor", rel + 14 * MS, "span", name="critical_section",
                     state="stop")
                emit("sensor", rel + 1 * MS, "span", name="critical_work",
                     state="start")
                emit("sensor", rel + 2 * MS, "span", name="critical_work",
                     state="stop")
                emit("sensor", rel, "span", name="interference", state="start")
                emit("sensor", rel + 3 * MS, "span", name="interference",
                     state="stop")
            start = rel + delay
            end = start + ex
            emit(task, end, "job", task=task, job=n, expected_release_ns=exp,
                 actual_release_ns=rel, start_ns=start, end_ns=end,
                 deadline_ns=exp + DEADLINE[task])
            if task == "controller":
                lat = rng.randint(30_000, 90_000)
                timeout = False
                if scenario == "delayed_ipc" and faulty:
                    lat = rng.randint(14 * MS, 16 * MS)
                if scenario == "component_termination" and faulty:
                    timeout = True
                if scenario == "message_loss" and faulty:
                    timeout = True
                emit("controller", end, "ipc", frm="controller", to="actuator",
                     send_ns=end, reply_ns=end + lat, timeout=timeout)
            if n % 10 == 0 and not (scenario == "missing_heartbeat" and faulty
                                    and task == "sensor"):
                emit(task, end, "heartbeat", task=task)
    if scenario == "component_termination":
        grid = PERIOD["sensor"]
        emit("controller", fault_start * grid + 1, "state", task="controller",
             state="down")
        emit("controller", fault_end * grid + 1, "state", task="controller",
             state="up")
    return out
