"""Data anonymization validation for analytics publishing.

Ensures that published metric groups meet a minimum anonymity threshold
to prevent re-identification of individual users or entities from
aggregate analytics data.
"""

from typing import Dict, List, Optional


class PublishError(Exception):
    """Raised when analytics publishing encounters an unrecoverable error.

    Examples include empty/null metric groups, negative counts, or
    invalid threshold configuration.
    """
    pass


class AnalyticsPublisher:
    """Publishes metric groups with configurable anonymity threshold validation.

    Metric groups are dicts mapping ``group_name -> count``.  The
    ``publish()`` method checks each group against
    ``minimum_anonymity_threshold`` — any group whose count is strictly
    *below* the threshold is **suppressed** (not included in the
    published output).  Groups at or above the threshold are included.

    The suppressed group names are never exposed in the return value to
    prevent leaking information about small cohorts.

    Parameters
    ----------
    minimum_anonymity_threshold : int, optional
        Minimum count required for a metric group to be published.
        Must be >= 1.  Defaults to 5.

    Raises
    ------
    PublishError
        If the threshold is invalid (< 1).
    """

    def __init__(self, minimum_anonymity_threshold: int = 5) -> None:
        if minimum_anonymity_threshold < 1:
            raise PublishError(
                f"minimum_anonymity_threshold must be >= 1, "
                f"got {minimum_anonymity_threshold}"
            )
        self._threshold = minimum_anonymity_threshold

    @property
    def minimum_anonymity_threshold(self) -> int:
        """Current anonymity threshold."""
        return self._threshold

    # ── Public API ───────────────────────────────────────────────────────

    def publish(self, metric_groups: Dict[str, int]) -> Dict:
        """Validate and publish metric groups against the anonymity threshold.

        Parameters
        ----------
        metric_groups : Dict[str, int]
            Mapping of group name → count for each analytics cohort.
            Must not be None.  Counts must be non-negative integers.

        Returns
        -------
        dict
            A dictionary with three keys:

            - **published** (``Dict[str, int]``) — metric groups whose
              count >= threshold.
            - **suppressed** (``int``) — the *total number* of groups
              that were suppressed.  Individual group names are **not**
              included to preserve anonymity.
            - **threshold** (``int``) — the threshold that was applied.

        Raises
        ------
        PublishError
            If *metric_groups* is ``None``, is empty, or contains
            negative counts.
        """
        if metric_groups is None:
            raise PublishError("metric_groups must not be None")

        if not isinstance(metric_groups, dict):
            raise PublishError(
                f"metric_groups must be a dict, got {type(metric_groups).__name__}"
            )

        if not metric_groups:
            raise PublishError("metric_groups must not be empty")

        self._validate_counts(metric_groups)

        published: Dict[str, int] = {}
        suppressed_count: int = 0

        for group_name, count in metric_groups.items():
            if count >= self._threshold:
                published[group_name] = count
            else:
                suppressed_count += 1

        return {
            "published": published,
            "suppressed": suppressed_count,
            "threshold": self._threshold,
        }

    # ── Internal helpers ─────────────────────────────────────────────────

    @staticmethod
    def _validate_counts(metric_groups: Dict[str, int]) -> None:
        """Check all counts are non-negative."""
        for name, count in metric_groups.items():
            if not isinstance(count, int) or isinstance(count, bool):
                raise PublishError(
                    f"Count for group '{name}' must be an integer, "
                    f"got {type(count).__name__}"
                )
            if count < 0:
                raise PublishError(
                    f"Count for group '{name}' must be non-negative, got {count}"
                )
