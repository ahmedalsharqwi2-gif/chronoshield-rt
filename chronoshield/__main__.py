"""CLI: python -m chronoshield fixture|replay|serve ..."""
import argparse
import sys

from . import analysis, fixtures, replay, server
from .protocol import dumps
from .store import Store


def load(path):
    s = Store()
    with open(path, "rb") as f:
        for line in f:
            if line.strip():
                s.add_line(line.strip())
    return s


def main(argv=None):
    p = argparse.ArgumentParser(prog="chronoshield")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fixture", help="write a synthetic host-fixture stream")
    f.add_argument("scenario", choices=fixtures.SCENARIOS)
    f.add_argument("--seed", type=int, default=1)
    f.add_argument("-o", "--out", default="-")
    r = sub.add_parser("report", help="markdown report from a JSONL file")
    r.add_argument("file")
    r.add_argument("--csv")
    r.add_argument("--json")
    r.add_argument("--presentation", "--no-numbers", action="store_true",
                   dest="presentation",
                   help="hide every nanosecond figure (safe for screenshots "
                        "and video; the analysis is unchanged)")
    s = sub.add_parser("serve", help="dashboard on 127.0.0.1")
    s.add_argument("file")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--presentation", "--no-numbers", action="store_true",
                   dest="presentation",
                   help="dashboard with every nanosecond figure hidden "
                        "(opt-in; default dashboard is unchanged)")
    a = p.parse_args(argv)
    if a.cmd == "fixture":
        lines = "\n".join(dumps(e) for e in fixtures.generate(a.scenario, a.seed)) + "\n"
        if a.out == "-":
            sys.stdout.write(lines)
        else:
            open(a.out, "w").write(lines)
    elif a.cmd == "report":
        if a.presentation and (a.csv or a.json):
            sys.stderr.write("chronoshield: --csv and --json write raw "
                             "telemetry; they are not available together with "
                             "--presentation.\n")
            return 2
        st = load(a.file)
        evs = st.events()
        inc = analysis.detect(evs)
        print(replay.report_markdown(evs, inc, st.origin,
                                     presentation_mode=a.presentation))
        if a.csv:
            open(a.csv, "w").write(replay.events_to_csv(evs))
        if a.json:
            open(a.json, "w").write(replay.to_json(evs, inc, analysis.task_stats(evs),
                                                   st.origin,
                                                   presentation_mode=a.presentation))
    elif a.cmd == "serve":
        st = load(a.file)
        srv = server.make_dashboard(st, port=a.port, mode="replay",
                                    presentation_mode=a.presentation)
        print("dashboard: http://127.0.0.1:%d/ (origin: %s%s)"
              % (srv.server_address[1], st.origin,
                 ", presentation mode: numbers hidden" if a.presentation else ""))
        try:
            import time
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
