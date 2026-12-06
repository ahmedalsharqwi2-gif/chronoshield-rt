# Design notes (ChronoShield RT)

This file describes how the rules work. It holds no measured timing or performance results (QNX licence 4.6(i)). The full engineering log with measured tables is kept out of this repository.

## Rules and baselines
- Each run is judged against its own fault-free prefix (after a warm-up window). Per component the engine takes the median and p99 of execution time, latency and scheduling delay, and per IPC pair the round trip.
- Limits are multiples of that baseline plus a few fixed floors and the timing table in `target/csevents.h` (20 ms period, 15 ms deadline). They are constants chosen by us, not proven bounds. Not every limit is relative to the baseline.
- An episode groups related events; a cooldown stops one fault cycle from reporting twice. One rule can mark a lower rule as corroborated.

## Evidence classes
`measured` (seen in the event stream), `observed_downstream` (an effect seen on a component that depends on the faulty one) and `inferred` (from the dependency graph only). A suspected cause is never stated as proven.

## Priority inversion label
The target holds a lock across a sleep with mutex protocol PTHREAD_PRIO_NONE, and the logger records span events. If the waits of a blocked job fit the holder's sleep, the class is `resource-blocking-holder-sleep`. Preemption is only called proved when span events show it (`preemption_proved`). In our QEMU run it was not.

## Confirmed exit versus silence
`component_gone` is confirmed only by a state-down event or equivalent. A component that only goes quiet is reported as inferred, with `exit_observed: false` and, where it fits, `starved_by` its upstream component.

## Presentation mode
`--presentation` hides timing figures in evidence fields and in the explanation prose. `--csv` and `--json` are refused with it. Exports without it contain raw figures: do not publish them.

## Limits
Emulation only (QEMU, 1 vCPU). Synthetic workload. No hard real-time, safety or certification claim. Not built: secure target-to-host link, overhead study.
