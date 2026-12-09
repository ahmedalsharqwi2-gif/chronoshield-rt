# Judge-verifiable evidence for the round 7 capture set

This folder publishes the parts of the 2026-12-06 capture set that can be checked without a QNX licence, and nothing else.
QNX licence 4.6(i) forbids publishing measured timing or performance results from QNX tooling, so this folder contains
counts, names, a checksum list and a boot log only. There is no latency, jitter, overhead or ratio figure anywhere in it.

## What is here

| file | what it is |
|---|---|
| `r7-counts.md` | Per-scenario job counts, miss counts and incident counts, including how many incidents fired before the injected fault window |
| `SHA256SUMS.txt` | The checksum list written by the capture run, exactly as recorded |
| `boot-log-masked.txt` | The QEMU serial boot log with every telemetry line removed, so only the boot text and the run markers remain |

## How the counts were produced

Each scenario was captured as an event stream from the target (`qnx_emulated_<scenario>.jsonl`) and the host rule engine
(`python3 -m chronoshield report <file>`) produced the report. The counts in `r7-counts.md` come from running the same
engine, `chronoshield.analysis.detect`, over the same nine streams. Reproduce with:

```
python3 -m chronoshield report qnx_emulated_message_loss.jsonl --presentation
```

`--presentation` withholds every timing figure; the JSON and CSV exports do not, so do not publish those.

## Provenance check: the streams are the target's own output, not a projection

`tools/project_timing.py` can lay a recorded stream on a different period and deadline. A projected stream would not be
target output, so the streams were checked against the raw serial capture of the same run: every event's timestamp must
appear verbatim in that run's serial log. All nine scenarios pass, with every event matched:

| scenario | events | timestamps found verbatim in the serial log |
|---|---|---|
| normal | 1065 | 1065 |
| clock_jitter | 1068 | 1068 |
| cpu_load | 1068 | 1068 |
| delayed_ipc | 1068 | 1068 |
| execution_overrun | 1068 | 1068 |
| message_loss | 972 | 972 |
| missing_heartbeat | 1062 | 1062 |
| component_termination | 749 | 749 |
| priority_inversion | 1324 | 1324 |

## What the checksum list covers

`SHA256SUMS.txt` was written by the capture run itself. Its `../target/*` entries are hashes of the four built QNX
binaries (`cslog`, `sensor`, `controller`, `actuator`). Those binaries are not published here: they are built from this
repository's `target/` sources with the entrant's own QNX SDP, and the checksums are recorded so a rebuild can be compared
against them by anyone who has the same toolchain. The `qnx_emulated_*.jsonl` entries can be checked against the streams
the run produced.

## Limits, stated plainly

- The platform is QEMU software emulation on one vCPU. These are observations of an emulated target, not hard real-time
  measurements, and nothing here is a safety or certification claim.
- The workload is synthetic.
- A held-out scenario set and a separate telemetry-overhead measurement were not run. They are listed as not built in the
  README rather than estimated.
