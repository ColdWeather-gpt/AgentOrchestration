"""Tests for MetricsCollector — metric name validation and sanitization."""

import re
import time

import pytest

from src.common.metrics import MetricsCollector, MetricNameError, METRIC_NAME_RE


class TestMetricsCollector:
    def setup_method(self):
        self.metrics = MetricsCollector()

    def test_increment(self):
        self.metrics.increment("requests.total")
        self.metrics.increment("requests.total")
        snapshot = self.metrics.snapshot()
        assert snapshot["counters"]["requests.total"] == 2

    def test_gauge(self):
        self.metrics.gauge("memory.usage", 85.5)
        snapshot = self.metrics.snapshot()
        assert snapshot["gauges"]["memory.usage"] == 85.5

    def test_observe(self):
        self.metrics.observe("response.time", 0.5)
        self.metrics.observe("response.time", 1.5)
        snapshot = self.metrics.snapshot()
        assert snapshot["histograms"]["response.time"]["count"] == 2
        assert snapshot["histograms"]["response.time"]["avg"] == 1.0

    def test_timer(self):
        self.metrics.start_timer("operation")
        time.sleep(0.01)
        duration = self.metrics.stop_timer("operation")
        assert duration > 0.005


class TestMetricNameValidation:
    """Coverage for bounty #4548: validate and sanitize metric names."""

    def setup_method(self):
        self.metrics = MetricsCollector()

    # ── Valid names ─────────────────────────────────────────────────────

    def test_valid_simple_name(self):
        self.metrics.increment("requests")
        assert "requests" in self.metrics.snapshot()["counters"]

    def test_valid_dotted_name(self):
        self.metrics.increment("db.query.duration")
        assert "db.query.duration" in self.metrics.snapshot()["counters"]

    def test_valid_with_underscores(self):
        self.metrics.gauge("memory_usage_bytes", 1024)
        assert "memory_usage_bytes" in self.metrics.snapshot()["gauges"]

    def test_valid_single_segment(self):
        self.metrics.observe("latency", 0.1)
        assert "latency" in self.metrics.snapshot()["histograms"]

    # ── Invalid names ───────────────────────────────────────────────────

    def test_rejects_empty_name(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("")

    def test_rejects_name_with_spaces(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("bad name")

    def test_rejects_name_with_special_chars(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("bad@metric!")

    def test_rejects_name_starting_with_digit(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("1st_metric")

    def test_rejects_name_with_trailing_digits(self):
        """Names ending in 3+ digits look like environment identifiers."""
        with pytest.raises(MetricNameError):
            self.metrics.increment("node_pod_12345")

    def test_rejects_purely_numeric_segment(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("pod.12345.cpu")

    def test_rejects_name_over_256_chars(self):
        with pytest.raises(MetricNameError):
            self.metrics.increment("a." * 130 + "b")

    def test_increment_only_valid_names(self):
        """Only valid metric names should be recorded."""
        with pytest.raises(MetricNameError):
            self.metrics.increment("")
        # Valid names still work
        self.metrics.increment("valid.metric")
        assert self.metrics.snapshot()["counters"]["valid.metric"] == 1

    # ── Default sanitization ────────────────────────────────────────────

    def test_sanitizer_masks_trailing_digits_in_segment(self):
        """Segments ending in 3+ digits get <id> in snapshot output."""
        metrics = MetricsCollector(name_policy=lambda n: True)
        metrics.increment("node_pod.temp_12345")
        snapshot = metrics.snapshot()
        assert "node_pod.temp_<id>" in snapshot["counters"]
        assert "node_pod.temp_12345" not in snapshot["counters"]

    def test_sanitizer_masks_env_identifiers_in_snapshot(self):
        """Default sanitizer masks trailing digit sequences in snapshot."""
        # Use a valid metric, then manually set a counter with an env-like name
        # The sanitizer only runs on snapshot output, so we need to record
        # with the raw name and check the output.
        metrics = MetricsCollector(name_policy=lambda n: True)  # Accept anything
        metrics.increment("node_pod_12345.cpu")
        snapshot = metrics.snapshot()
        # The segment "node_pod_12345" should be sanitized to "node_pod_<id>"
        assert "node_pod_<id>.cpu" in snapshot["counters"]
        assert "node_pod_12345.cpu" not in snapshot["counters"]

    def test_sanitizer_preserves_clean_names(self):
        """Clean metric names are not modified by the default sanitizer."""
        self.metrics.increment("requests.total")
        self.metrics.increment("db.query.ok")
        snapshot = self.metrics.snapshot()
        assert "requests.total" in snapshot["counters"]
        assert "db.query.ok" in snapshot["counters"]

    def test_sanitizer_masks_pid_suffixes(self):
        metrics = MetricsCollector(name_policy=lambda n: True)
        metrics.gauge("process_12345.memory", 85.5)
        snapshot = metrics.snapshot()
        assert "process_<id>.memory" in snapshot["gauges"]

    def test_histogram_names_also_sanitized(self):
        metrics = MetricsCollector(name_policy=lambda n: True)
        metrics.observe("http_8080.latency", 0.5)
        snapshot = metrics.snapshot()
        assert "http_<id>.latency" in snapshot["histograms"]

    # ── Custom sanitizer ────────────────────────────────────────────────

    def test_custom_sanitizer(self):
        def custom_sanitizer(name: str) -> str:
            return name.replace("internal", "redacted")
        metrics = MetricsCollector(sanitizer=custom_sanitizer)
        metrics.increment("internal.secret.count")
        snapshot = metrics.snapshot()
        assert "redacted.secret.count" in snapshot["counters"]
        assert "internal.secret.count" not in snapshot["counters"]

    def test_swap_sanitizer_at_runtime(self):
        self.metrics.increment("test.metric")
        # Initially no sanitizer
        snapshot_before = self.metrics.snapshot()
        assert "test.metric" in snapshot_before["counters"]
        # Set a sanitizer
        self.metrics.set_sanitizer(lambda n: n + ".sanitized")
        snapshot_after = self.metrics.snapshot()
        assert "test.metric.sanitized" in snapshot_after["counters"]
        # Clear sanitizer
        self.metrics.set_sanitizer(None)
        snapshot_cleared = self.metrics.snapshot()
        assert "test.metric" in snapshot_cleared["counters"]

    # ── Custom name policy ──────────────────────────────────────────────

    def test_custom_name_policy_accepts_everything(self):
        """A permissive policy allows all names."""
        metrics = MetricsCollector(name_policy=lambda n: True)
        metrics.increment("anything goes here!!@@##")
        assert metrics.snapshot()["counters"]["anything goes here!!@@##"] == 1

    def test_custom_name_policy_strict(self):
        """A strict policy can reject names the default allows."""
        def strict_policy(name: str) -> bool:
            return bool(re.match(r"^[a-z]+(\.[a-z]+)*$", name))
        metrics = MetricsCollector(name_policy=strict_policy)
        metrics.increment("simple.name")
        assert metrics.snapshot()["counters"]["simple.name"] == 1
        with pytest.raises(MetricNameError):
            metrics.increment("HasUpper.Case")

    # ── Raw introspection (unsanitized) ─────────────────────────────────

    def test_raw_counters_unsanitized(self):
        metrics = MetricsCollector(name_policy=lambda n: True)
        metrics.increment("node_12345.cpu")
        raw = metrics.raw_counters()
        assert "node_12345.cpu" in raw
        assert "node_<id>.cpu" not in raw

    # ── Edge cases ──────────────────────────────────────────────────────

    def test_gauge_and_timer_also_validated(self):
        with pytest.raises(MetricNameError):
            self.metrics.gauge("bad gauge!", 1.0)
        with pytest.raises(MetricNameError):
            self.metrics.start_timer("bad timer!")

    def test_concurrent_safety(self):
        """Basic check that the lock doesn't prevent correct operations."""
        self.metrics.increment("counter.a")
        self.metrics.increment("counter.b")
        self.metrics.gauge("gauge.x", 10)
        self.metrics.observe("hist.y", 0.5)
        snapshot = self.metrics.snapshot()
        assert snapshot["counters"]["counter.a"] == 1
        assert snapshot["counters"]["counter.b"] == 1
        assert snapshot["gauges"]["gauge.x"] == 10
        assert snapshot["histograms"]["hist.y"]["count"] == 1

    def test_regex_pattern_in_readme(self):
        """METRIC_NAME_RE matches known good patterns."""
        assert METRIC_NAME_RE.match("requests")
        assert METRIC_NAME_RE.match("requests.total")
        assert METRIC_NAME_RE.match("db.query.duration_ms")
        assert not METRIC_NAME_RE.match("")
        assert not METRIC_NAME_RE.match(" bad")
        assert not METRIC_NAME_RE.match("1bad")
        assert not METRIC_NAME_RE.match("bad name")
