#!/bin/sh
# ChronoShield RT scenario runner (runs on the QNX guest).
# usage: cs_run.sh SCENARIO [JOBS] [FAULT_BEGIN] [FAULT_END]
#   JOBS         jobs the sensor releases (default 200)
#   FAULT_BEGIN  first job of the fault window (per scenario, see below)
#   FAULT_END    first job after the fault window (per scenario, see below)
#
# priority_inversion uses a short window on purpose: one tight episode of
# blocked jobs, not a minute of them, so the incident list stays readable.
S=$1
case "$S" in
    priority_inversion) DEF_B=100; DEF_E=130 ;;
    *)                  DEF_B=100; DEF_E=160 ;;
esac
N=${2:-200}
B=${3:-$DEF_B}
E=${4:-$DEF_E}

echo "CS_BEGIN $S jobs=$N fault=$B..$E"
cslog &
sleep 1
actuator -s "$S" -b "$B" -e "$E" &
controller -s "$S" -b "$B" -e "$E" &
sleep 1
sensor -s "$S" -b "$B" -e "$E" -n "$N"
sleep 1
slay -f cslog actuator controller sensor 2>/dev/null
echo "CS_END $S"
