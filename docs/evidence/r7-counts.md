# Round 7 capture counts (presentation mode: counts only, no timing values)

Source: the nine emulated capture runs of 2026-12-06 (QEMU, qcc build, QNX 8.0 image, 1 vCPU).
Every figure below is a count. No timing figure, latency, ratio or percentage of a measured quantity appears here,
by design: QNX licence 4.6(i) forbids publishing measured timing or performance results from QNX tooling.
The workload is synthetic and the platform is emulation, so none of this is a hard real-time result.

| scenario | task | jobs | misses | incidents | incidents before the fault window |
|---|---|---|---|---|---|
| normal | actuator | 200 | 0 | 0 | 0 |
| | controller | 200 | 0 | | |
| | sensor | 200 | 0 | | |
| clock_jitter | actuator | 200 | 0 | 1 | 0 |
| | controller | 200 | 0 | | |
| | sensor | 200 | 0 | | |
| cpu_load | actuator | 200 | 60 | 8 | 0 |
| | controller | 200 | 60 | | |
| | sensor | 200 | 5 | | |
| delayed_ipc | actuator | 200 | 60 | 7 | 0 |
| | controller | 200 | 60 | | |
| | sensor | 200 | 0 | | |
| execution_overrun | actuator | 200 | 60 | 12 | 0 |
| | controller | 200 | 60 | | |
| | sensor | 200 | 64 | | |
| message_loss | actuator | 170 | 30 | 9 | 0 |
| | controller | 170 | 30 | | |
| | sensor | 200 | 99 | | |
| missing_heartbeat | actuator | 200 | 0 | 1 | 0 |
| | controller | 200 | 0 | | |
| | sensor | 200 | 0 | | |
| component_termination | actuator | 100 | 0 | 3 | 0 |
| | controller | 100 | 0 | | |
| | sensor | 200 | 0 | | |
| priority_inversion | actuator | 200 | 0 | 2 | 0 |
| | controller | 200 | 0 | | |
| | sensor | 200 | 7 | | |

Totals: 43 incidents across the nine runs; 0 of them before the injected fault window.

## Incidents by rule

| scenario | rule | count |
|---|---|---|
| normal | (none) | 0 |
| clock_jitter | sustained_jitter | 1 |
| cpu_load | consecutive_deadline_misses | 2 |
| cpu_load | deadline_miss | 3 |
| cpu_load | elevated_latency | 2 |
| cpu_load | ipc_delay | 1 |
| delayed_ipc | consecutive_deadline_misses | 2 |
| delayed_ipc | deadline_miss | 2 |
| delayed_ipc | elevated_latency | 2 |
| delayed_ipc | ipc_delay | 1 |
| execution_overrun | consecutive_deadline_misses | 3 |
| execution_overrun | deadline_miss | 3 |
| execution_overrun | elevated_latency | 3 |
| execution_overrun | ipc_delay | 2 |
| execution_overrun | sustained_jitter | 1 |
| message_loss | deadline_miss | 3 |
| message_loss | elevated_latency | 2 |
| message_loss | heartbeat_timeout | 1 |
| message_loss | ipc_delay | 1 |
| message_loss | ipc_timeout | 1 |
| message_loss | sustained_jitter | 1 |
| missing_heartbeat | heartbeat_timeout | 1 |
| component_termination | component_gone | 2 |
| component_termination | ipc_peer_gone | 1 |
| priority_inversion | deadline_miss | 1 |
| priority_inversion | priority_inversion | 1 |

## What this table does and does not show

- It shows that the rule engine produced no incident in the clean run and no incident before the injected fault window in any fault run.
- It shows the per-task miss counts of each run.
- It does not show latency, jitter, overhead or any measured timing value, and it must not be read as a performance result.
- The runs are emulation on one vCPU. A held-out scenario set and a separate telemetry-overhead measurement were not run, and are listed as not built.
