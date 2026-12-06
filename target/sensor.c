/* ChronoShield RT - sensor: periodic source of the synthetic workload.
 *
 * Releases a job every 20 ms (CS_PERIOD_NS in csevents.h): samples a synthetic value, MsgSends it to the
 * controller (with a 50 ms timeout), and reports job + ipc telemetry to
 * cslog. Heartbeat every 10 jobs.
 *
 * Fault roles owned here:
 *   clock_jitter        - the wake-up is perturbed +/-8 ms inside the fault
 *                         window, measured against the NOMINAL release grid
 *                         (expected_release_ns never moves, so the perturbation
 *                         shows up as release jitter instead of hiding itself)
 *   priority_inversion  - a low-priority thread holds a mutex the job needs,
 *                         and a medium-priority thread (priority below the
 *                         controller and the actuator, above the holder)
 *                         preempts the holder. The job's wait is recorded as
 *                         scheduling delay, before start_ns; its own execution
 *                         time stays at baseline. That is the inversion
 *                         signature the host-side rule looks for.
 *   message_loss        - controller never sees every second job (no send)
 *
 * A failed send records the errno name ("ESRCH", "ETIMEDOUT", ...) so the
 * host can tell "peer process is gone" apart from "peer is slow".
 */
#include "csevents.h"

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

static char    scenario[32] = "normal";
static uint64_t fault_begin = 100, fault_end = 160, total_jobs = 300;
static int     ctl_coid = -1, log_coid = -1;
static int     prio_inv = 0;
static volatile int run_started = 0;   /* aligns the helper threads with job 0 */
/* the helper threads follow the sensor's job index, not their own clock, so
 * the fault window is exactly the same window for every thread */
static volatile uint64_t cur_job = 0;
static pthread_mutex_t inv_mtx;   /* protocol set in inv_mtx_init() */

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

/* Instrumentation span: what a thread was doing, bracketed in wall-clock time.
 *
 * These make the inversion claim checkable instead of suspected. The holder
 * brackets its critical section and, inside it, the work it does and the slow
 * operation it sleeps through; the interference thread brackets its burn. A
 * waiter that was blocked while the holder was inside its sleep is resource
 * blocking; a waiter that was blocked while the holder was inside its work and
 * the interference thread was burning was preempted inside the section, which
 * is the inversion. On one vCPU those two are mutually exclusive: the
 * interference thread only runs when the holder is off the CPU.
 */
static void emit_span(int coid, const char *name, const char *state)
{
    cs_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.kind = EV_SPAN;
    ev.src = SRC_SENSOR;
    snprintf(ev.name, sizeof(ev.name), "%s", name);
    snprintf(ev.state, sizeof(ev.state), "%s", state);
    cs_emit(coid, &ev);
}

/* The mutex the priority_inversion scenario depends on.
 *
 * PTHREAD_MUTEX_INITIALIZER gives the mutex default attributes, and the QNX
 * default mutex protocol is PTHREAD_PRIO_INHERIT: a waiting high-priority
 * thread lends its priority to the holder, the medium-priority thread cannot
 * preempt the holder, and the wait we inject would be resource blocking with
 * inheritance rather than priority inversion. The finding would then rest on
 * an assumption about the default instead of on the workload.
 *
 * So the protocol is set explicitly to PTHREAD_PRIO_NONE, the documented
 * no-inheritance mode. The holder keeps its own (lower) priority while it
 * runs, the medium thread preempts it, and the sensor's job waits for as long
 * as the holder is off the CPU. That wait is priority inversion by definition.
 *
 * The protocol is also emitted in the stream as a config event, so the
 * analysis cites the recorded value instead of assuming it.
 */
static int inv_mtx_init(void)
{
    pthread_mutexattr_t attr;
    int rc = pthread_mutexattr_init(&attr);

    if (rc != EOK)
        return rc;
    rc = pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_NONE);
    if (rc == EOK)
        rc = pthread_mutex_init(&inv_mtx, &attr);
    pthread_mutexattr_destroy(&attr);
    return rc;
}

/* low-priority thread that sits on the job mutex during priority_inversion.
 *
 * It holds the resource for about 14 ms out of every 16 ms: 2 ms of work
 * inside the critical section (which the medium-priority thread preempts, so
 * the section stretches) followed by a 12 ms slow operation, then it lets go
 * for 2 ms. A job released while the resource is held waits up to 14 ms.
 *
 * The hold is sized against the sensor's own job: the job has a small configured amount of work
 * and the deadline is 15 ms, so only a wait longer than 11.5 ms can breach it,
 * and the wait alone has to be what pushes the job over. That keeps the breach
 * attributable to the inversion instead of to the size of the job. */
static void *blocker_thread(void *arg)
{
    (void)arg;
    while (!run_started)
        usleep(1000);
    for (;;) {
        if (in_fault(cur_job)) {
            pthread_mutex_lock(&inv_mtx);
            emit_span(log_coid, "critical_section", "start");
            emit_span(log_coid, "critical_work", "start");
            burn_ns(2000000);        /* 2 ms of work while holding */
            emit_span(log_coid, "critical_work", "stop");
            emit_span(log_coid, "holder_sleep", "start");
            usleep(12000);           /* ... and a slow operation: ~14 ms held */
            emit_span(log_coid, "holder_sleep", "stop");
            emit_span(log_coid, "critical_section", "stop");
            pthread_mutex_unlock(&inv_mtx);
            usleep(2000);            /* 2 ms of the resource being free */
        } else {
            usleep(1000);
        }
    }
    return NULL;
}

/* medium-priority interference: burns CPU in the fault window. Its priority
 * is above the lock holder and below the controller, so it stretches the
 * holder's critical section without touching the rest of the chain. */
static void *medium_thread(void *arg)
{
    (void)arg;
    while (!run_started)
        usleep(1000);
    for (;;) {
        if (in_fault(cur_job)) {
            int64_t end = cs_now_ns() + 1500000LL;   /* 1.5 ms of CPU */
            volatile uint64_t x = 0;
            emit_span(log_coid, "interference", "start");
            while (cs_now_ns() < end)
                x++;
            emit_span(log_coid, "interference", "stop");
            usleep(8500);
        } else {
            usleep(2000);
        }
    }
    return NULL;
}

static void emit_fault(const char *state)
{
    cs_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.kind = EV_FAULT;
    ev.src = SRC_LOGGER;
    snprintf(ev.name, sizeof(ev.name), "%s", scenario);
    snprintf(ev.state, sizeof(ev.state), "%s", state);
    cs_emit(log_coid, &ev);
}

static void start_thread(void *(*fn)(void *), int prio)
{
    pthread_t tid;
    pthread_attr_t attr;
    struct sched_param sp;
    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    pthread_attr_setschedparam(&attr, &sp);
    if (pthread_create(&tid, &attr, fn, NULL) != 0)
        fprintf(stderr, "sensor: cannot start helper thread\n");
}

int main(int argc, char **argv)
{
    int opt;
    while ((opt = getopt(argc, argv, "s:b:e:n:")) != -1) {
        switch (opt) {
        case 's': snprintf(scenario, sizeof(scenario), "%s", optarg); break;
        case 'b': fault_begin = strtoull(optarg, NULL, 10); break;
        case 'e': fault_end = strtoull(optarg, NULL, 10); break;
        case 'n': total_jobs = strtoull(optarg, NULL, 10); break;
        }
    }

    prio_inv = strcmp(scenario, "priority_inversion") == 0;
    cs_set_priority(CS_PRIO_SENSOR);

    log_coid = cs_log_open();
    if (log_coid == -1) {
        fprintf(stderr, "sensor: cannot reach cslog\n");
        return EXIT_FAILURE;
    }

    /* config: what this workload is running, recorded in the capture */
    {
        cs_event ev;
        memset(&ev, 0, sizeof(ev));
        ev.kind = EV_CONFIG;
        ev.src = SRC_SENSOR;
        snprintf(ev.note, sizeof(ev.note), "%s", "PTHREAD_PRIO_NONE");
        cs_emit(log_coid, &ev);
    }

    if (prio_inv) {
        if (inv_mtx_init() != EOK) {
            fprintf(stderr, "sensor: cannot set the mutex protocol\n");
            return EXIT_FAILURE;
        }
        start_thread(blocker_thread, CS_PRIO_BLOCKER);
        start_thread(medium_thread, CS_PRIO_MEDIUM);
    }

    /* wait for the controller to attach */
    for (int i = 0; i < 100 && ctl_coid == -1; i++) {
        ctl_coid = name_open(CS_CTL_NAME, 0);
        if (ctl_coid == -1)
            usleep(10000);
    }
    if (ctl_coid == -1) {
        fprintf(stderr, "sensor: cannot reach controller\n");
        return EXIT_FAILURE;
    }

    {
        cs_event ev;
        memset(&ev, 0, sizeof(ev));
        ev.kind = EV_STATE;
        ev.src = SRC_SENSOR;
        snprintf(ev.state, sizeof(ev.state), "up");
        cs_emit(log_coid, &ev);
    }

    int64_t period = CS_PERIOD_NS;
    int64_t expected = cs_now_ns() + period;
    int fault_announced = 0;
    uint32_t rng = 0x12345678;

    run_started = 1;
    for (uint64_t job = 0; job < total_jobs; job++) {
        cur_job = job;
        int64_t actual = cs_now_ns();      /* the job is released here */
        int faulty = in_fault(job);

        if (faulty && !fault_announced) { emit_fault("start"); fault_announced = 1; }
        if (!faulty && fault_announced && job == fault_end) emit_fault("stop");

        if (prio_inv)
            pthread_mutex_lock(&inv_mtx);  /* may wait behind the holder */

        int64_t start = cs_now_ns();       /* running here: the wait above is
                                            * scheduling delay, not execution */

        cs_req req;
        cs_rsp rsp;
        req.job = job;
        req.send_ns = cs_now_ns();
        req.payload = (int32_t)(job & 0x7fffffff);

        int send_err = 0;
        int rc = -1;

        int skip_send = faulty && strcmp(scenario, "message_loss") == 0
                        && (job % 2 == 0);
        if (!skip_send) {
            uint64_t to = CS_IPC_TIMEOUT_NS;
            TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                         NULL, &to, NULL);
            rc = MsgSend(ctl_coid, &req, sizeof(req), &rsp, sizeof(rsp));
            if (rc == -1)
                send_err = errno;
        } else {
            send_err = ETIMEDOUT;   /* we never sent: record a lost interaction */
        }
        int64_t reply_ns = cs_now_ns();

        if (prio_inv)
            pthread_mutex_unlock(&inv_mtx);

        {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_IPC;
            ev.src = SRC_SENSOR;
            ev.frm = SRC_SENSOR;
            ev.to = SRC_CONTROLLER;
            ev.send_ns = req.send_ns;
            ev.reply_ns = reply_ns;
            ev.timeout = (send_err == ETIMEDOUT);
            snprintf(ev.err, sizeof(ev.err), "%s",
                     cs_send_err_name(send_err, CS_CTL_NAME));
            cs_emit(log_coid, &ev);
        }
        {
            cs_event ev;
            int64_t end = cs_now_ns();
            cs_fill_job(&ev, SRC_SENSOR, job, expected, actual, start, end,
                        expected + CS_DEADLINE_NS);
            cs_emit(log_coid, &ev);
        }
        if (job % CS_HB_EVERY == 0) {
            cs_event ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = EV_HEARTBEAT;
            ev.src = SRC_SENSOR;
            cs_emit(log_coid, &ev);
        }

        /* next release: always the nominal grid */
        expected += period;
        int64_t sleep_ns = expected - cs_now_ns();
        if (faulty && strcmp(scenario, "clock_jitter") == 0) {
            rng = rng * 1664525u + 1013904223u;
            int64_t j = (int64_t)(rng % 16000000u) - 8000000LL;  /* +/-8 ms */
            sleep_ns += j;
            if (sleep_ns < 0)
                sleep_ns = 0;
            /* expected is NOT moved: the perturbation is measured against the
             * nominal release grid, which is what release jitter means */
        }
        if (sleep_ns > 0) {
            struct timespec st;
            st.tv_sec = sleep_ns / 1000000000LL;
            st.tv_nsec = sleep_ns % 1000000000LL;
            clock_nanosleep(CLOCK_MONOTONIC, 0, &st, NULL);
        }
    }
    if (fault_announced && total_jobs <= fault_end)
        emit_fault("stop");
    return EXIT_SUCCESS;
}
