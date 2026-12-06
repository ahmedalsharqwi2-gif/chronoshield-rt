/* ChronoShield RT - actuator: end of the synthetic control chain.
 *
 * MsgReceive loop; applies the setpoint (fixed nominal work) and replies.
 * Emits job + heartbeat telemetry.
 *
 * Fault roles owned here:
 *   delayed_ipc       - holds the reply ~15 ms in the fault window
 *   execution_overrun - work stretches to ~19 ms, past its deadline
 */
#include "csevents.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

static char     scenario[32] = "normal";
static uint64_t fault_begin = 100, fault_end = 160;
static int      log_coid = -1;

static int in_fault(uint64_t job)
{
    return strcmp(scenario, "normal") != 0 && job >= fault_begin && job < fault_end;
}

static void burn_ns(int64_t ns)
{
    int64_t end = cs_now_ns() + ns;
    volatile uint64_t x = 0;
    while (cs_now_ns() < end)
        x++;
}

int main(int argc, char **argv)
{
    int opt;
    while ((opt = getopt(argc, argv, "s:b:e:")) != -1) {
        switch (opt) {
        case 's': snprintf(scenario, sizeof(scenario), "%s", optarg); break;
        case 'b': fault_begin = strtoull(optarg, NULL, 10); break;
        case 'e': fault_end = strtoull(optarg, NULL, 10); break;
        }
    }

    cs_set_priority(CS_PRIO_ACTUATOR);

    log_coid = cs_log_open();
    if (log_coid == -1) {
        fprintf(stderr, "actuator: cannot reach cslog\n");
        return EXIT_FAILURE;
    }

    name_attach_t *attach = name_attach(NULL, CS_ACT_NAME, 0);
    if (attach == NULL) {
        perror("actuator: name_attach");
        return EXIT_FAILURE;
    }

    {
        cs_event ev;
        memset(&ev, 0, sizeof(ev));
        ev.kind = EV_STATE;
        ev.src = SRC_ACTUATOR;
        snprintf(ev.state, sizeof(ev.state), "up");
        cs_emit(log_coid, &ev);
    }

    uint64_t hb = 0;
    for (;;) {
        cs_req req;
        int rcvid = MsgReceive(attach->chid, &req, sizeof(req), NULL);
        if (rcvid == -1)
            continue;
        if (rcvid == 0) {
            MsgReply(rcvid, 0, NULL, 0);
            continue;
        }

        int64_t start = cs_now_ns();
        int faulty = in_fault(req.job);

        burn_ns(800000);                                   /* ~0.8 ms nominal */
        if (faulty && strcmp(scenario, "execution_overrun") == 0)
            burn_ns(18000000);                             /* ~19 ms total */

        if (faulty && strcmp(scenario, "delayed_ipc") == 0)
            usleep(15000);                                 /* late reply */

        cs_rsp rsp;
        rsp.job = req.job;
        rsp.handled_ns = cs_now_ns();
        rsp.result = req.payload / 2;
        MsgReply(rcvid, EOK, &rsp, sizeof(rsp));

        int64_t end = cs_now_ns();
        {
            cs_event ev;
            cs_fill_job(&ev, SRC_ACTUATOR, req.job, req.send_ns, req.send_ns,
                        start, end, req.send_ns + CS_DEADLINE_NS);
            cs_emit(log_coid, &ev);
        }
        if (hb % CS_HB_EVERY == 0) {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_HEARTBEAT;
            ev.src = SRC_ACTUATOR;
            cs_emit(log_coid, &ev);
        }
        hb++;
    }
    return EXIT_SUCCESS;
}
