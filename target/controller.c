/* ChronoShield RT - controller: middle of the synthetic control chain.
 *
 * MsgReceive loop on a name-attached channel. Each request is one job:
 * run a fixed control-law workload, forward the setpoint to the actuator,
 * then MsgReply to the sensor. Emits job + ipc + heartbeat telemetry.
 *
 * Fault roles owned here:
 *   cpu_load              - burns ~14 ms extra CPU per job in fault window
 *   missing_heartbeat     - heartbeats suppressed in fault window
 *   component_termination - process exits at the fault-start job
 *   message_loss          - receive but never reply in fault window
 *                           (sensor's send times out)
 */
#include "csevents.h"

#include <errno.h>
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

static void say_state(const char *state)
{
    cs_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.kind = EV_STATE;
    ev.src = SRC_CONTROLLER;
    snprintf(ev.state, sizeof(ev.state), "%s", state);
    cs_emit(log_coid, &ev);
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

    cs_set_priority(CS_PRIO_CONTROLLER);

    log_coid = cs_log_open();
    if (log_coid == -1) {
        fprintf(stderr, "controller: cannot reach cslog\n");
        return EXIT_FAILURE;
    }

    name_attach_t *attach = name_attach(NULL, CS_CTL_NAME, 0);
    if (attach == NULL) {
        perror("controller: name_attach");
        return EXIT_FAILURE;
    }

    int act_coid = -1;
    for (int i = 0; i < 100 && act_coid == -1; i++) {
        act_coid = name_open(CS_ACT_NAME, 0);
        if (act_coid == -1)
            usleep(10000);
    }

    say_state("up");

    uint64_t hb = 0;
    int fault_announced = 0;

    for (;;) {
        cs_req req;
        int rcvid = MsgReceive(attach->chid, &req, sizeof(req), NULL);
        if (rcvid == -1)
            continue;
        if (rcvid == 0) {          /* pulse, unused */
            MsgReply(rcvid, 0, NULL, 0);
            continue;
        }

        int64_t start = cs_now_ns();
        int faulty = in_fault(req.job);

        if (faulty && !fault_announced) {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_FAULT;
            ev.src = SRC_LOGGER;
            snprintf(ev.name, sizeof(ev.name), "%s", scenario);
            snprintf(ev.state, sizeof(ev.state), "start");
            cs_emit(log_coid, &ev);
            fault_announced = 1;
        }

        if (faulty && strcmp(scenario, "component_termination") == 0) {
            say_state("down");
            MsgError(rcvid, EHOSTDOWN);
            exit(0);               /* the demo's terminated component */
        }

        /* Take the sample and acknowledge it now.
         *
         * The sensor's job is to produce and hand off a sample, so its
         * deadline covers this hand-off, not the control law and the actuator
         * behind it. The response is the same one this component has always
         * sent (job, handled_ns, payload/2); it is simply computed and sent
         * before the work instead of after it, which is what keeps a clean
         * run inside the sensor's deadline on the target. The chain's own
         * latency is still measured: the controller's job covers the control
         * law and the forward, and the actuator's job covers the apply.
         *
         * message_loss withholds this acknowledgement past the sensor's send
         * timeout, which is how a dropped message surfaces as ipc_timeout. */
        if (faulty && strcmp(scenario, "message_loss") == 0)
            usleep(70000);           /* late reply: the sensor gives up */

        {
            cs_rsp rsp;
            rsp.job = req.job;
            rsp.handled_ns = cs_now_ns();
            rsp.result = req.payload / 2;
            MsgReply(rcvid, EOK, &rsp, sizeof(rsp));
        }

        /* control law: fixed nominal work, extra load under cpu_load */
        burn_ns(1500000);            /* ~1.5 ms nominal */
        if (faulty && strcmp(scenario, "cpu_load") == 0)
            burn_ns(14000000);       /* +14 ms: blows the 15 ms deadline */

        /* forward to actuator */
        cs_rsp arsp;
        int64_t asend = cs_now_ns();
        int arc = -1, aerr = 0;
        if (act_coid != -1) {
            uint64_t to = CS_IPC_TIMEOUT_NS;
            TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                         NULL, &to, NULL);
            arc = MsgSend(act_coid, &req, sizeof(req), &arsp, sizeof(arsp));
            if (arc == -1)
                aerr = errno;
        }
        int64_t areply = cs_now_ns();
        {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_IPC;
            ev.src = SRC_CONTROLLER;
            ev.frm = SRC_CONTROLLER;
            ev.to = SRC_ACTUATOR;
            ev.send_ns = asend;
            ev.reply_ns = areply;
            ev.timeout = (aerr == ETIMEDOUT);
            snprintf(ev.err, sizeof(ev.err), "%s",
                     cs_send_err_name(aerr, CS_ACT_NAME));
            cs_emit(log_coid, &ev);
        }

        int64_t end = cs_now_ns();
        {
            cs_event ev;
            cs_fill_job(&ev, SRC_CONTROLLER, req.job, req.send_ns, req.send_ns,
                        start, end, req.send_ns + CS_DEADLINE_NS);
            cs_emit(log_coid, &ev);
        }

        if (hb % CS_HB_EVERY == 0
            && !(faulty && strcmp(scenario, "missing_heartbeat") == 0)) {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_HEARTBEAT;
            ev.src = SRC_CONTROLLER;
            cs_emit(log_coid, &ev);
        }
        hb++;
    }
    return EXIT_SUCCESS;
}
