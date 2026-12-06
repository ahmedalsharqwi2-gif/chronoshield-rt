/* ChronoShield RT - cslog: target logger process.
 *
 * Owns a name-attached channel; every component MsgSends cs_event structs.
 * cslog replies immediately, formats each event as one ChronoShield
 * protocol v1 JSON line (origin "qnx-target") and writes it to stdout,
 * which the boot script wires to the serial console captured by the host.
 */
#include "csevents.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

static const char *kind_name(uint32_t kind)
{
    switch (kind) {
    case EV_HELLO:     return "hello";
    case EV_JOB:       return "job";
    case EV_IPC:       return "ipc";
    case EV_HEARTBEAT: return "heartbeat";
    case EV_FAULT:     return "fault";
    case EV_STATE:     return "state";
    case EV_CONFIG:    return "config";
    case EV_SPAN:      return "span";
    default:           return "unknown";
    }
}

static uint64_t seqs[8];

static void print_event(const cs_event *ev)
{
    uint64_t seq;
    if (ev->src >= 8)
        return;
    seq = ++seqs[ev->src];

    printf("{\"v\":1,\"seq\":%llu,\"ts_ns\":%lld,\"kind\":\"%s\",\"src\":\"%s\"",
           (unsigned long long)seq, (long long)ev->ts_ns,
           kind_name(ev->kind), cs_src_name(ev->src));

    switch (ev->kind) {
    case EV_HELLO:
        printf(",\"origin\":\"%s\"", ev->origin);
        break;
    case EV_JOB:
        printf(",\"task\":\"%s\",\"job\":%llu"
               ",\"expected_release_ns\":%lld,\"actual_release_ns\":%lld"
               ",\"start_ns\":%lld,\"end_ns\":%lld,\"deadline_ns\":%lld",
               cs_src_name(ev->src), (unsigned long long)ev->job,
               (long long)ev->expected_release_ns,
               (long long)ev->actual_release_ns,
               (long long)ev->start_ns, (long long)ev->end_ns,
               (long long)ev->deadline_ns);
        break;
    case EV_IPC:
        printf(",\"frm\":\"%s\",\"to\":\"%s\",\"send_ns\":%lld"
               ",\"reply_ns\":%lld,\"timeout\":%s",
               cs_src_name(ev->frm), cs_src_name(ev->to),
               (long long)ev->send_ns, (long long)ev->reply_ns,
               ev->timeout ? "true" : "false");
        if (ev->err[0])
            printf(",\"err\":\"%s\"", ev->err);
        break;
    case EV_HEARTBEAT:
        printf(",\"task\":\"%s\"", cs_src_name(ev->src));
        break;
    case EV_FAULT:
        printf(",\"name\":\"%s\",\"state\":\"%s\"", ev->name, ev->state);
        break;
    case EV_STATE:
        printf(",\"task\":\"%s\",\"state\":\"%s\"",
               ev->name[0] ? ev->name : cs_src_name(ev->src), ev->state);
        break;
    case EV_SPAN:
        /* instrumentation: what a thread was doing, in wall-clock time */
        printf(",\"name\":\"%s\",\"state\":\"%s\"", ev->name, ev->state);
        break;
    case EV_CONFIG:
        /* the workload's own parameters, recorded in the stream so a finding
         * can cite them instead of assuming them */
        printf(",\"mutex_protocol\":\"%s\",\"holder_priority\":%d"
               ",\"medium_priority\":%d,\"sensor_priority\":%d"
               ",\"controller_priority\":%d,\"actuator_priority\":%d"
               ",\"logger_priority\":%d"
               ",\"period_ns\":%lld,\"deadline_ns\":%lld",
               ev->note, CS_PRIO_BLOCKER, CS_PRIO_MEDIUM, CS_PRIO_SENSOR,
               CS_PRIO_CONTROLLER, CS_PRIO_ACTUATOR, CS_PRIO_LOGGER,
               (long long)CS_PERIOD_NS, (long long)CS_DEADLINE_NS);
        break;
    }
    printf("}\n");
    fflush(stdout);
}

int main(void)
{
    name_attach_t *attach;
    cs_event ev;
    int rcvid;

    setvbuf(stdout, NULL, _IOLBF, 0);
    cs_set_priority(CS_PRIO_LOGGER);   /* telemetry is never blocked by work */

    attach = name_attach(NULL, CS_LOG_NAME, 0);
    if (attach == NULL) {
        perror("cslog: name_attach");
        return EXIT_FAILURE;
    }

    /* hello: declares this stream as real QNX-target telemetry */
    memset(&ev, 0, sizeof(ev));
    ev.kind = EV_HELLO;
    ev.src = SRC_LOGGER;
    ev.ts_ns = cs_now_ns();
    strcpy(ev.origin, "qnx-target");
    print_event(&ev);

    for (;;) {
        rcvid = MsgReceive(attach->chid, &ev, sizeof(ev), NULL);
        if (rcvid == -1)
            continue;
        if (rcvid == 0) {
            /* pulse: nothing defined yet, just ack */
            MsgReply(rcvid, 0, NULL, 0);
            continue;
        }
        print_event(&ev);
        {
            int ok = 0;
            MsgReply(rcvid, 0, &ok, sizeof(ok));
        }
    }
    return EXIT_SUCCESS;
}
