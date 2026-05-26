"""Metrics collection and reporting — with name validation and optional sanitization."""

import re
import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional
from threading import Lock


# Default policy: metric names must be dot-separated alphanumeric segments.
# Examples: "requests.total", "db.query.duration", "cache.hit.ratio"
METRIC_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)*$")


class MetricNameError(ValueError):
    """Raised when a metric name violates the naming policy."""
    pass


class MetricsCollector:
    def __init__(
        self,
        name_policy: Optional[Callable[[str], bool]] = None,
        sanitizer: Optional[Callable[[str], str]] = None,
    ):
        self._lock = Lock()
        self._counters: Dict[str, int] = defaultdict(int)
        self._gauges: Dict[str, float] = {}
        self._histograms: Dict[str, List[float]] = defaultdict(list)
        self._timers: Dict[str, float] = {}

        # Name validation policy — default rejects names with unsafe characters
        # or identifiers that look like environment clues (e.g. trailing digits
        # that could be PIDs or container IDs).
        self._name_policy = name_policy or self._default_name_policy

        # Optional sanitizer — applied to metric *names* in snapshot output.
        # The default sanitizer strips digits at segment boundaries that might
        # be environment identifiers (e.g. "node_pod_12345" -> "node_pod_<id>").
        self._sanitizer = sanitizer

    # ── Name policy ─────────────────────────────────────────────────────

    @staticmethod
    def _default_name_policy(name: str) -> bool:
        """Default validation: accept well-formed dot-separated identifiers.

        Rejects empty strings, names with trailing digits (potential
        environment identifiers), and names with special characters.
        """
        if not name or len(name) > 256:
            return False
        if not METRIC_NAME_RE.match(name):
            return False
        # Reject segments that are purely numeric or end in 3+ consecutive digits
        # (common patterns for auto-generated environment labels / PIDs).
        for segment in name.split("."):
            if segment.isdigit():
                return False
            if len(segment) > 3 and segment[-3:].isdigit():
                return False
        return True

    def set_sanitizer(self, sanitizer: Optional[Callable[[str], str]]) -> None:
        """Set or clear the output sanitizer."""
        with self._lock:
            self._sanitizer = sanitizer

    def _validate_name(self, name: str) -> None:
        if not self._name_policy(name):
            raise MetricNameError(
                f"Invalid metric name: '{name}'. "
                "Names must be dot-separated alphanumeric segments "
                "(e.g. 'requests.total', 'db.query.duration')."
            )

    def _sanitize_name(self, name: str) -> str:
        if self._sanitizer:
            return self._sanitizer(name)
        # Default sanitizer: replace trailing digit sequences in segments
        # with '<id>' to hide potential environment identifiers.
        parts = name.split(".")
        sanitized = []
        for p in parts:
            # If a segment ends in 3+ digits (likely a PID/container ID), mask it
            match = re.search(r"^(.*?)(\d{3,})$", p)
            if match:
                p = match.group(1) + "<id>"
                # If stripping left it empty, keep the masked version clean
                if not p or p == "<id>":
                    p = "<id>"
            sanitized.append(p)
        return ".".join(sanitized)

    # ── Recording ───────────────────────────────────────────────────────

    def increment(self, metric: str, value: int = 1) -> None:
        self._validate_name(metric)
        with self._lock:
            self._counters[metric] += value

    def gauge(self, metric: str, value: float) -> None:
        self._validate_name(metric)
        with self._lock:
            self._gauges[metric] = value

    def observe(self, metric: str, value: float) -> None:
        self._validate_name(metric)
        with self._lock:
            self._histograms[metric].append(value)

    def start_timer(self, metric: str) -> None:
        self._validate_name(metric)
        with self._lock:
            self._timers[metric] = time.time()

    def stop_timer(self, metric: str) -> float:
        with self._lock:
            if metric in self._timers:
                duration = time.time() - self._timers.pop(metric)
                self._histograms[metric].append(duration)
                return duration
        return 0.0

    # ── Snapshot (sanitized output) ─────────────────────────────────────

    def snapshot(self) -> Dict:
        """Return a sanitized snapshot of all collected metrics.

        Metric names are passed through the sanitizer before being
        included in the output.
        """
        def sanitize_dict(src: Dict) -> Dict:
            return {self._sanitize_name(k): v for k, v in src.items()}

        with self._lock:
            return {
                "counters": sanitize_dict(dict(self._counters)),
                "gauges": sanitize_dict(dict(self._gauges)),
                "histograms": {
                    self._sanitize_name(k): {
                        "count": len(v),
                        "sum": sum(v),
                        "avg": sum(v) / len(v) if v else 0,
                    }
                    for k, v in self._histograms.items()
                },
            }

    # ── Raw introspection (unsanitized, for debugging) ──────────────────

    def raw_counters(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._counters)

    def raw_gauges(self) -> Dict[str, float]:
        with self._lock:
            return dict(self._gauges)

    def raw_histograms(self) -> Dict[str, List[float]]:
        with self._lock:
            return dict(self._histograms)
