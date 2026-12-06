"""Bounded telemetry store: dedupe, out-of-order tolerance, overflow counting."""
import threading
from collections import deque

from .protocol import ProtocolError, parse_line, validate


class Store:
    def __init__(self, max_events=50000):
        self.max_events = max_events
        self._events = deque()
        self._seen = set()  # (src, seq) for retained events only
        self._lock = threading.Lock()
        self.origin = None
        self.stats = {"accepted": 0, "duplicates": 0, "invalid": 0,
                      "dropped_overflow": 0, "out_of_order": 0}
        self._last_ts = {}

    def add(self, ev):
        """Add a validated event dict. Returns True if stored."""
        with self._lock:
            key = (ev["src"], ev["seq"])
            if key in self._seen:
                self.stats["duplicates"] += 1
                return False
            if ev["kind"] == "hello":
                self.origin = ev["origin"]
            last = self._last_ts.get(ev["src"])
            if last is not None and ev["ts_ns"] < last:
                self.stats["out_of_order"] += 1
            self._last_ts[ev["src"]] = max(ev["ts_ns"], last or 0)
            if len(self._events) >= self.max_events:
                old = self._events.popleft()
                self._seen.discard((old["src"], old["seq"]))
                self.stats["dropped_overflow"] += 1
            self._events.append(ev)
            self._seen.add(key)
            self.stats["accepted"] += 1
            return True

    def add_line(self, raw):
        try:
            ev = parse_line(raw)
        except ProtocolError:
            with self._lock:
                self.stats["invalid"] += 1
            return False
        return self.add(ev)

    def add_dict(self, d):
        try:
            ev = validate(d)
        except ProtocolError:
            with self._lock:
                self.stats["invalid"] += 1
            return False
        return self.add(ev)

    def events(self):
        """Events sorted by (ts_ns, src, seq): order independent of arrival."""
        with self._lock:
            return sorted(self._events,
                          key=lambda e: (e["ts_ns"], e["src"], e["seq"]))

    def __len__(self):
        with self._lock:
            return len(self._events)
