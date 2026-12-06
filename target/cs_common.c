/* ChronoShield RT - shared target helpers. */
#include "csevents.h"

#include <errno.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/netmgr.h>
#include <sys/neutrino.h>

int64_t cs_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int cs_log_open(void)
{
    int coid;
    /* cslog may still be starting; retry briefly */
    for (int i = 0; i < 100; i++) {
        coid = name_open(CS_LOG_NAME, 0);
        if (coid != -1)
            return coid;
        usleep(10000);
    }
    return -1;
}

int cs_emit(int coid, cs_event *ev)
{
    int rcvd = 0;
    ev->ts_ns = cs_now_ns();
    if (coid == -1)
        return -1;
    /* short timeout: telemetry must never stall the real-time path */
    uint64_t to = CS_IPC_TIMEOUT_NS;
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                 NULL, &to, NULL);
    return MsgSend(coid, ev, sizeof(*ev), &rcvd, sizeof(rcvd));
}

void cs_fill_job(cs_event *ev, uint32_t src, uint64_t job,
                 int64_t expected, int64_t actual, int64_t start,
                 int64_t end, int64_t deadline)
{
    memset(ev, 0, sizeof(*ev));
    ev->kind = EV_JOB;
    ev->src = src;
    ev->job = job;
    ev->expected_release_ns = expected;
    ev->actual_release_ns = actual;
    ev->start_ns = start;
    ev->end_ns = end;
    ev->deadline_ns = deadline;
}

const char *cs_err_name(int err)
{
    switch (err) {
    case 0:           return "";
    case ETIMEDOUT:   return "ETIMEDOUT";
    case EINTR:       return "EINTR";
    case ESRCH:       return "ESRCH";
    case ENOSYS:      return "ENOSYS";
    case ECONNREFUSED:return "ECONNREFUSED";
    case EHOSTDOWN:   return "EHOSTDOWN";
    case EPERM:       return "EPERM";
    case EIO:         return "EIO";
    default:          return "EIO";
    }
}

const char *cs_send_err_name(int err, const char *peer_name)
{
    if (err == 0)
        return "";
    if (err == ETIMEDOUT || err == EINTR)
        return cs_err_name(err);
    /* ambiguous failure (QNX gives EIO on a connection whose server exited):
     * ask the name space whether the peer is still attached. */
    if (peer_name) {
        int probe = name_open(peer_name, 0);
        if (probe == -1)
            return "ESRCH";        /* not attached: the peer process is gone */
        ConnectDetach(probe);
    }
    return cs_err_name(err);
}

void cs_set_priority(int prio)
{
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    if (SchedSet(0, 0, SCHED_RR, &sp) == -1)
        fprintf(stderr, "cs_set_priority(%d) failed\n", prio);
}

const char *cs_src_name(uint32_t src)
{
    switch (src) {
    case SRC_SENSOR:     return "sensor";
    case SRC_CONTROLLER: return "controller";
    case SRC_ACTUATOR:   return "actuator";
    case SRC_HEALTH:     return "health";
    case SRC_LOGGER:     return "logger";
    default:             return "unknown";
    }
}
