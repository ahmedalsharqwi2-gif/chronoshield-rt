/* ChronoShield RT - QNX target shared event/message definitions.
 *
 * All telemetry flows through the logger process (cslog) over native QNX
 * MsgSend/MsgReceive/MsgReply IPC, so console output never interleaves and
 * producers get backpressure from a real microkernel channel.
 *
 * Wire format on the host side is the ChronoShield JSON-lines protocol v1;
 * cslog formats these structs into that protocol with origin "qnx-target".
 */
#ifndef CSEVENTS_H
#define CSEVENTS_H

#include <stdint.h>
#include <sys/neutrino.h>

#define CS_LOG_NAME   "chronoshield/log"
#define CS_CTL_NAME   "chronoshield/controller"
#define CS_ACT_NAME   "chronoshield/actuator"

/* Explicit priorities. The ordering is what makes the priority_inversion
 * scenario a real inversion: the medium thread sits BELOW the controller and
 * the actuator, so it can only preempt the low-priority lock holder. */
#define CS_PRIO_LOGGER    40
#define CS_PRIO_SENSOR    30
#define CS_PRIO_CONTROLLER 25
#define CS_PRIO_ACTUATOR  20
#define CS_PRIO_MEDIUM    15        /* interference thread: preempts the holder */
#define CS_PRIO_BLOCKER   10        /* holds the mutex the job needs */

#define CS_PERIOD_NS   20000000LL   /* 20 ms job period */
#define CS_DEADLINE_NS 15000000LL   /* deadline relative to expected release */
#define CS_HB_EVERY    10           /* heartbeat every N jobs */
#define CS_IPC_TIMEOUT_NS 50000000LL /* 50 ms MsgSend timeout */

enum cs_kind { EV_HELLO, EV_JOB, EV_IPC, EV_HEARTBEAT, EV_FAULT, EV_STATE,
               EV_CONFIG, EV_SPAN };
enum cs_src  { SRC_SENSOR, SRC_CONTROLLER, SRC_ACTUATOR, SRC_HEALTH, SRC_LOGGER };

/* telemetry event sent to cslog */
typedef struct {
    uint32_t kind;          /* enum cs_kind */
    uint32_t src;           /* enum cs_src  */
    int64_t  ts_ns;
    /* job */
    uint64_t job;
    int64_t  expected_release_ns, actual_release_ns, start_ns, end_ns, deadline_ns;
    /* ipc */
    uint32_t frm, to;       /* enum cs_src */
    int64_t  send_ns, reply_ns;
    uint32_t timeout;       /* 1 if MsgSend timed out */
    char     err[16];       /* errno name of a failed send: "ESRCH", ... */
    /* fault / state / hello */
    char     name[32];      /* fault name */
    char     state[16];     /* fault/state value: start|stop|running|stopped */
    char     origin[16];    /* hello origin: "qnx-target" */
    char     note[40];      /* config: the mutex protocol in effect, e.g.
                             * "PTHREAD_PRIO_NONE" */
} cs_event;

/* application request/response sensor -> controller -> actuator */
typedef struct {
    uint64_t job;
    int64_t  send_ns;
    int32_t  payload;
} cs_req;

typedef struct {
    uint64_t job;
    int64_t  handled_ns;
    int32_t  result;
} cs_rsp;

/* helpers implemented in cs_common.c */
int64_t  cs_now_ns(void);
int      cs_log_open(void);                       /* returns coid to cslog */
int      cs_emit(int coid, cs_event *ev);         /* fills ts_ns, sends */
const char *cs_err_name(int err);                 /* "ESRCH", "ETIMEDOUT", ... */
/* errno name for a failed send; probes the peer name first, so an ambiguous
 * errno on a dead connection is reported as ESRCH (peer not attached) */
const char *cs_send_err_name(int err, const char *peer_name);
void     cs_set_priority(int prio);               /* SchedSet on this thread */
void     cs_fill_job(cs_event *ev, uint32_t src, uint64_t job,
                     int64_t expected, int64_t actual, int64_t start,
                     int64_t end, int64_t deadline);
const char *cs_src_name(uint32_t src);

#endif
