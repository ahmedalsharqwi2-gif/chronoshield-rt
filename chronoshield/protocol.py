"""ChronoShield RT wire protocol, version 1.

One JSON object per line (UTF-8, '\n' terminated), at most MAX_LINE bytes.
Every stream starts with a "hello" event that states its ORIGIN:
  "qnx-target"   telemetry produced by the target-side collector on QNX
  "host-fixture" synthetic telemetry produced on the host for tests/demo of
                 the host tools only. It is never QNX evidence.
All timestamps are integer nanoseconds from a monotonic clock.
"""
import json

PROTOCOL_VERSION = 1
MAX_LINE = 4096
ORIGINS = ("qnx-target", "host-fixture")
COMPONENTS = ("sensor", "controller", "actuator", "health", "logger")

# state values are normalised to up/down. The target's C code says
# running/stopped, which used to be rejected at ingest and silently dropped
# the whole state channel; both spellings are accepted here.
STATE_ALIASES = {"running": "up", "stopped": "down", "up": "up", "down": "down"}

# optional "err" on an ipc event: the errno name of a send that failed.
# "ESRCH" and friends mean the peer process is not there.
IPC_ERRORS = ("ETIMEDOUT", "EINTR", "ESRCH", "ENOSYS", "ECONNREFUSED",
              "EHOSTDOWN", "EPERM", "EIO")

# instrumentation spans the sensor emits during priority_inversion: what the
# lock holder and the interference thread were doing, bracketed in time
SPAN_NAMES = ("critical_section", "critical_work", "holder_sleep",
              "interference")

# mutex protocols a config event may declare. Only the first is interpreted;
# an unknown but well-formed token is kept as recorded.
CONFIG_PROTOCOLS = ("PTHREAD_PRIO_NONE", "PTHREAD_PRIO_INHERIT",
                    "PTHREAD_PRIO_PROTECT")

# kind -> required fields (besides v, seq, ts_ns, kind, src)
REQUIRED = {
    "hello": ("origin",),
    "job": ("task", "job", "expected_release_ns", "actual_release_ns",
            "start_ns", "end_ns", "deadline_ns"),
    "ipc": ("frm", "to", "send_ns", "reply_ns", "timeout"),
    "heartbeat": ("task",),
    "fault": ("name", "state"),
    "state": ("task", "state"),
    "config": ("mutex_protocol",),
    "span": ("name", "state"),
}
INT_FIELDS = {"seq", "ts_ns", "job", "expected_release_ns", "actual_release_ns",
              "start_ns", "end_ns", "deadline_ns", "send_ns", "reply_ns"}


class ProtocolError(ValueError):
    pass


def _str_field(ev, field, allowed=None):
    """Return ev[field] as a string, or raise ProtocolError.

    Every enum-like field is checked with this before it is used as a dict key
    or a tuple member: a list or a number there used to raise TypeError out of
    validate(), which escaped the store's ProtocolError handling and killed the
    ingest loop on one malformed line.
    """
    value = ev.get(field)
    if not isinstance(value, str):
        raise ProtocolError("field %s must be a string" % field)
    if allowed is not None and value not in allowed:
        raise ProtocolError("unknown %s: %r" % (field, value))
    return value


def parse_line(raw):
    """Parse and validate one line. Returns a dict or raises ProtocolError."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > MAX_LINE:
        raise ProtocolError("line too long")
    try:
        ev = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("invalid json: %s" % exc)
    return validate(ev)


def validate(ev):
    if not isinstance(ev, dict):
        raise ProtocolError("event is not an object")
    if ev.get("v") != PROTOCOL_VERSION:
        raise ProtocolError("unsupported protocol version")
    kind = _str_field(ev, "kind")
    if kind not in REQUIRED:
        raise ProtocolError("unknown kind")
    for f in ("seq", "ts_ns", "src"):
        if f not in ev:
            raise ProtocolError("missing field %s" % f)
    for f in REQUIRED[kind]:
        if f not in ev:
            raise ProtocolError("missing field %s" % f)
    for f in INT_FIELDS:
        if f in ev and (not isinstance(ev[f], int) or isinstance(ev[f], bool)
                        or ev[f] < 0):
            raise ProtocolError("field %s must be a non-negative integer" % f)
    _str_field(ev, "src", COMPONENTS)
    if kind == "hello":
        _str_field(ev, "origin", ORIGINS)
    if kind in ("job", "heartbeat", "state"):
        _str_field(ev, "task", COMPONENTS)
    if kind == "job":
        if ev["end_ns"] < ev["start_ns"]:
            raise ProtocolError("end before start")
        if ev["start_ns"] < ev["actual_release_ns"]:
            raise ProtocolError("start before release")
    if kind == "ipc":
        _str_field(ev, "frm", COMPONENTS)
        _str_field(ev, "to", COMPONENTS)
        if not isinstance(ev["timeout"], bool):
            raise ProtocolError("field timeout must be a boolean")
        if ev["reply_ns"] < ev["send_ns"] and not ev["timeout"]:
            raise ProtocolError("reply before send")
    if kind == "fault":
        _str_field(ev, "name")
        _str_field(ev, "state", ("start", "stop"))
    if kind == "state":
        _str_field(ev, "state", tuple(STATE_ALIASES))
        ev["state"] = STATE_ALIASES[ev["state"]]
    if kind == "span":
        _str_field(ev, "name", SPAN_NAMES)
        _str_field(ev, "state", ("start", "stop"))
    if kind == "config":
        proto = _str_field(ev, "mutex_protocol")
        # a protocol token is an upper-case identifier; anything else is a
        # malformed line, not a protocol this build does not know
        if not proto or len(proto) > 39 or not all(
                c.isupper() or c.isdigit() or c == "_" for c in proto):
            raise ProtocolError("bad mutex protocol: %r" % proto)
    if kind == "ipc" and "err" in ev:
        _str_field(ev, "err", IPC_ERRORS)
        if ev["err"] == "ETIMEDOUT" and not ev["timeout"]:
            raise ProtocolError("err ETIMEDOUT requires timeout=true")
        if ev["timeout"] and ev["err"] != "ETIMEDOUT":
            raise ProtocolError("timeout requires err ETIMEDOUT")
    return ev


def dumps(ev):
    return json.dumps(ev, separators=(",", ":"), sort_keys=True)
