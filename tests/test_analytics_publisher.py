"""Comprehensive tests for AnalyticsPublisher — data anonymization validation.

Covers all specified requirements:
- Configurable threshold (default 5)
- Suppressed groups (below threshold)
- Published groups (at or above threshold)
- Return dict structure
- PublishError edge cases (None, empty, negative counts, invalid types)
"""

import pytest

from src.analytics.publisher import AnalyticsPublisher, PublishError


class TestAnalyticsPublisherInit:
    """Constructor and configuration."""

    def test_default_threshold(self):
        publisher = AnalyticsPublisher()
        assert publisher.minimum_anonymity_threshold == 5

    def test_custom_threshold(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=10)
        assert publisher.minimum_anonymity_threshold == 10

    def test_threshold_of_one(self):
        """Threshold 1 means every group is published (no suppression)."""
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=1)
        assert publisher.minimum_anonymity_threshold == 1

    def test_threshold_must_be_at_least_one(self):
        with pytest.raises(PublishError, match="must be >= 1"):
            AnalyticsPublisher(minimum_anonymity_threshold=0)
        with pytest.raises(PublishError, match="must be >= 1"):
            AnalyticsPublisher(minimum_anonymity_threshold=-1)
        with pytest.raises(PublishError, match="must be >= 1"):
            AnalyticsPublisher(minimum_anonymity_threshold=-100)

    def test_threshold_property_is_readable(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=42)
        assert publisher.minimum_anonymity_threshold == 42


class TestAnalyticsPublisherPublish:
    """Core publish() behaviour."""

    def test_all_groups_above_threshold_are_published(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"group_a": 10, "group_b": 7, "group_c": 5}
        result = publisher.publish(groups)
        assert result["published"] == {"group_a": 10, "group_b": 7, "group_c": 5}
        assert result["suppressed"] == 0
        assert result["threshold"] == 5

    def test_groups_below_threshold_are_suppressed(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"big_cohort": 100, "small_cohort": 2, "tiny_cohort": 1}
        result = publisher.publish(groups)
        assert result["published"] == {"big_cohort": 100}
        assert result["suppressed"] == 2
        assert result["threshold"] == 5

    def test_suppressed_group_names_are_not_exposed(self):
        """Suppressed count is an int — no names leak."""
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"good": 10, "bad": 3}
        result = publisher.publish(groups)
        assert isinstance(result["suppressed"], int)
        assert result["suppressed"] == 1
        # The name "bad" should never appear in the result
        assert "bad" not in result["published"]

    def test_mixed_threshold_behaviour(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=3)
        groups = {
            "pass_5": 5,
            "pass_3": 3,
            "fail_2": 2,
            "fail_1": 1,
            "fail_0": 0,
        }
        result = publisher.publish(groups)
        assert result["published"] == {"pass_5": 5, "pass_3": 3}
        assert result["suppressed"] == 3
        assert result["threshold"] == 3

    def test_threshold_at_boundary(self):
        """Count == threshold should be published, count == threshold-1 should not."""
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"at_threshold": 5, "just_below": 4}
        result = publisher.publish(groups)
        assert "at_threshold" in result["published"]
        assert "just_below" not in result["published"]
        assert result["suppressed"] == 1

    def test_all_groups_suppressed(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=10)
        groups = {"small_a": 1, "small_b": 2, "small_c": 9}
        result = publisher.publish(groups)
        assert result["published"] == {}
        assert result["suppressed"] == 3

    def test_zero_count_is_suppressed(self):
        """Zero counts are below any positive threshold."""
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"zero_group": 0}
        result = publisher.publish(groups)
        assert result["published"] == {}
        assert result["suppressed"] == 1

    def test_threshold_one_publishes_nonzero_counts(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=1)
        groups = {"a": 1, "b": 0, "c": 100}
        result = publisher.publish(groups)
        # 0 < 1, so group "b" is suppressed
        assert result["published"] == {"a": 1, "c": 100}
        assert result["suppressed"] == 1

    def test_single_group_suppressed(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"lonely": 3}
        result = publisher.publish(groups)
        assert result["published"] == {}
        assert result["suppressed"] == 1

    def test_single_group_published(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"lonely": 10}
        result = publisher.publish(groups)
        assert result["published"] == {"lonely": 10}
        assert result["suppressed"] == 0

    def test_return_dict_keys(self):
        publisher = AnalyticsPublisher()
        result = publisher.publish({"only": 5})
        assert set(result.keys()) == {"published", "suppressed", "threshold"}

    def test_threshold_in_result_matches_config(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=7)
        result = publisher.publish({"x": 10})
        assert result["threshold"] == 7

    def test_preserves_group_order(self):
        """Published groups should maintain original iteration order (Python 3.7+)."""
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=5)
        groups = {"z_last": 10, "a_first": 10, "m_mid": 10}
        result = publisher.publish(groups)
        expected_order = list(groups.keys())
        assert list(result["published"].keys()) == expected_order

    def test_large_threshold(self):
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=1_000_000)
        groups = {"tiny": 1, "medium": 500_000, "large": 1_000_000, "huge": 2_000_000}
        result = publisher.publish(groups)
        assert result["published"] == {"large": 1_000_000, "huge": 2_000_000}
        assert result["suppressed"] == 2

    def test_many_groups(self):
        groups = {f"group_{i}": i for i in range(100)}
        publisher = AnalyticsPublisher(minimum_anonymity_threshold=50)
        result = publisher.publish(groups)
        assert len(result["published"]) == 50  # indices 50..99
        assert result["suppressed"] == 50     # indices 0..49


class TestPublishError:
    """Edge cases that should raise PublishError."""

    def test_none_metric_groups_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must not be None"):
            publisher.publish(None)  # type: ignore[arg-type]

    def test_empty_metric_groups_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must not be empty"):
            publisher.publish({})

    def test_negative_count_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be non-negative"):
            publisher.publish({"group_a": -1})

    def test_negative_count_among_valid_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be non-negative"):
            publisher.publish({"good": 10, "bad": -5, "also_good": 7})

    def test_non_dict_metric_groups_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be a dict"):
            publisher.publish("not_a_dict")  # type: ignore[arg-type]

    def test_list_metric_groups_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be a dict"):
            publisher.publish(["a", "b"])  # type: ignore[arg-type]

    def test_float_count_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be an integer"):
            publisher.publish({"group_a": 5.5})

    def test_string_count_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be an integer"):
            publisher.publish({"group_a": "10"})

    def test_bool_count_raises(self):
        """bool is a subclass of int in Python, but should be rejected."""
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be an integer"):
            publisher.publish({"group_a": True})

    def test_none_count_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be an integer"):
            publisher.publish({"group_a": None})  # type: ignore[arg-type]

    def test_mixed_types_in_counts_raises(self):
        publisher = AnalyticsPublisher()
        with pytest.raises(PublishError, match="must be an integer"):
            publisher.publish({"good": 10, "bad": 2.5, "ugly": -1})
