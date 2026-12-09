# ChronoShield RT

Real-time observability and fault analysis for QNX 8.0. Understand timing. Detect failures. Trace the cause.

**Who it is for:** an engineer checking an intermittent miss in the field. The question is not what the CPU is doing, but which job missed, over which IPC path, and what most likely caused it.

> QEMU is emulation, not a real target. All results are observations from QNX 8.0 running under QEMU software emulation (1 vCPU). They are not hard real-time measurements, and nothing here is certified or a safety claim. The workload is synthetic.
> QNX licence 4.6(i): this repository publishes no measured timing or performance results.
> There is no AI or model component: every incident comes from deterministic rules over the recorded events.

## How this differs from slogger2 and the system profiler
`slogger2` gives you a system-wide log stream, and the QNX system profiler gives you CPU, thread and scheduling traces. Both are general-purpose and neither knows your control chain. ChronoShield RT logs its own events from the four programs and judges them against one known chain: which job should have produced which reply, which task should have sent it, and which downstream tasks starved when it did not arrive. Each incident carries an evidence class (measured, observed downstream, or inferred from the dependency graph) and a suspected cause, and most rules compare a run with that run's own fault-free baseline. It does not sample the kernel and it does not replace either tool: it reads the event stream its own logger writes.

## Layout
- `target/`: C sources for the four QNX programs (`cslog`, `sensor`, `controller`, `actuator`) and `cs_run.sh`
- `chronoshield/`: Python host tools (protocol, store, analysis, replay, fixtures, server, presentation mode)
- `dashboard/index.html`: local dashboard
- `tests/test_all.py`: unit tests. On a clean clone the suite reports 51 passed and 19 skipped (measured Dec 9, 2026 on a clean clone). The 19 skipped tests are not failures: each one needs a recorded capture directory that is not in this repository, and each prints its reason in the skip message (`no recorded QNX captures`, `no target captures`, `no round-4 captures`, `no projected captures`). To run them, boot the QNX 8.0 target under QEMU as `docs/design.md` describes so the programs write their JSONL captures into `runs/`, or copy an existing capture set there.

## Build the target (needs your own QNX SDP 8.0 and your own licence)
```
source ~/qnx800/qnxsdp-env.sh      # or: make QNX_SDP=/path/to/qnx800
cd target && make
```
The Makefile reads `QNX_SDP` (default `$(HOME)/qnx800`; override it on the command line). Toolchain: qcc `-Vgcc_ntox86_64`, target x86_64, QNX SDP 8.0, QEMU.
This repository contains no QNX SDK files, images or licence material.

## Run a scenario on a QNX 8.0 image
Build a QNX 8.0 image with `mkqnximage`, copy the four binaries and `cs_run.sh` in, and call `/bin/cs_run.sh SCENARIO` at start. Scenarios: normal, clock_jitter, cpu_load, delayed_ipc, execution_overrun, message_loss, missing_heartbeat, component_termination, priority_inversion. Boot under QEMU with the serial port to a file, keep the lines between `CS_BEGIN` and `CS_END` as a `.jsonl` capture.

## Quickstart without QNX (host only, synthetic fixtures)
This runs the Python rule engine on a synthetic stream. It is not QNX evidence.
```
python3 -m chronoshield fixture priority_inversion -o /tmp/pi.jsonl
python3 -m chronoshield report /tmp/pi.jsonl
python3 -m chronoshield serve /tmp/pi.jsonl --presentation
```

## Analyse and view (host, Python 3 only)
```
python3 -m unittest discover tests
# expected on a clean clone: 51 passed, 19 skipped. The skipped ones need the recorded QNX
# captures in runs/ (see the Layout section); they are skipped, not failing.
python3 -m chronoshield report capture.jsonl
python3 -m chronoshield serve capture.jsonl --presentation
```
`--presentation` hides all timing figures. JSON and CSV exports still contain raw figures: do not publish them.

## Design notes
Rules judge each run against its own fault-free baseline. The priority-inversion scenario reports resource blocking by a holder that sleeps while holding the lock (mutex protocol PTHREAD_PRIO_NONE); it does not claim proved preemption. Incidents carry an evidence class (measured, observed downstream, inferred) and a suspected cause, never stated as proven. Honest history: the first timing table (7 ms deadline) did not fit a single emulated CPU and became 20 ms period, 15 ms deadline; the detection rules did not change in that step.

## Not built
- Secure target-to-host link. The transport is plain serial, with no authentication, no encryption and no network path; everything runs locally on one machine.
- A separate telemetry-overhead measurement.
- A held-out scenario set.

## Licence
Apache License 2.0. See `LICENSE` and `NOTICE`. Copyright 2026 Ahmed Alsharqwi. Original code only; no QNX files.
