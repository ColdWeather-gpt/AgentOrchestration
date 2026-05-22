"""Artifact report generation with storage class awareness and retrieval warnings."""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, NamedTuple

from .metadata import ArtifactMetadata, ArtifactStore, StorageClass, STORAGE_CLASS_RETRIEVAL_MAP

logger = logging.getLogger(__name__)


class RetrievalWarning(NamedTuple):
    """A warning about an artifact that is in a slow/cold storage class."""
    artifact_id: str
    name: str
    storage_class: str
    retrieval_estimate: str
    message: str


_ESTIMATED_RETRIEVAL_DELAY_MAP = {
    "standard": "0s",
    "infrequent_access": "~60s",
    "archive": "~15m",
    "deep_archive": "~12h",
}


class ArtifactReportGenerator:
    """Generates structured reports on artifact state, including storage class
    warnings and lifecycle transition summaries."""

    def __init__(self, artifact_store: ArtifactStore):
        self.artifact_store = artifact_store

    def generate_full_report(self) -> Dict[str, Any]:
        """Generate a comprehensive artifact report.

        Returns:
            {
                "generated_at": float (timestamp),
                "total_artifacts": int,
                "by_storage_class": { class_name: count, ... },
                "cold_artifacts": int,
                "recent_transitions": int,
                "retrieval_warnings": List[RetrievalWarning],
                "artifacts": List[Dict],
            }
        """
        artifacts = self.artifact_store.list()
        by_class: Dict[str, int] = {sc.value: 0 for sc in StorageClass}
        warnings: List[Dict[str, Any]] = []
        recent_cutoff = datetime.now().timestamp() - 86400  # last 24h
        recent_transitions = 0
        artifact_dicts = []

        for artifact in artifacts:
            sc = artifact.storage_class.value
            if sc in by_class:
                by_class[sc] += 1

            if artifact.last_storage_transition_at and artifact.last_storage_transition_at >= recent_cutoff:
                recent_transitions += 1

            warning = artifact.retrieval_warning()
            if warning:
                warnings.append({
                    "artifact_id": artifact.artifact_id,
                    "name": artifact.name,
                    "storage_class": sc,
                    "retrieval_estimate": STORAGE_CLASS_RETRIEVAL_MAP.get(sc, "unknown"),
                    "message": warning,
                })

            artifact_dicts.append(artifact.to_dict())

        return {
            "generated_at": datetime.now().timestamp(),
            "total_artifacts": len(artifacts),
            "by_storage_class": by_class,
            "cold_artifacts": len([a for a in artifacts if a.is_cold_storage()]),
            "recent_transitions_24h": recent_transitions,
            "retrieval_warnings": warnings,
            "artifacts": artifact_dicts,
        }

    def generate_cost_summary(self) -> Dict[str, Any]:
        """Generate a cost-focused summary of artifact storage."""
        artifacts = self.artifact_store.list()
        total_cost = 0.0
        by_class_cost: Dict[str, float] = {}
        by_class_size: Dict[str, int] = {}

        for artifact in artifacts:
            sc = artifact.storage_class.value
            cost = artifact.size_bytes * artifact.storage_class.cost_per_gb
            total_cost += cost
            by_class_cost[sc] = by_class_cost.get(sc, 0) + cost
            by_class_size[sc] = by_class_size.get(sc, 0) + artifact.size_bytes

        return {
            "total_artifacts": len(artifacts),
            "estimated_monthly_cost_usd": round(total_cost / (1024 ** 3), 4),
            "by_storage_class": {
                sc: {
                    "count": len([a for a in artifacts if a.storage_class.value == sc]),
                    "size_bytes": by_class_size.get(sc, 0),
                    "estimated_cost": round(cost / (1024 ** 3), 4),
                }
                for sc, cost in by_class_cost.items()
            },
        }

    def generate_storage_class_report(self, storage_class: StorageClass) -> Dict[str, Any]:
        """Generate a focused report for all artifacts in a given storage class."""
        matching = [a for a in self.artifact_store.list() if a.storage_class == storage_class]
        return {
            "storage_class": storage_class.value,
            "count": len(matching),
            "retrieval_estimate": STORAGE_CLASS_RETRIEVAL_MAP.get(storage_class.value, "unknown"),
            "artifacts": [a.to_dict() for a in matching],
        }

    def get_artifact_report(self, artifact_id: str) -> Optional[Dict[str, Any]]:
        """Generate a single-artifact report with warnings."""
        artifact = self.artifact_store.get(artifact_id)
        if not artifact:
            return None
        entry = artifact.to_dict()
        entry["retrieval_warning"] = artifact.retrieval_warning()
        entry["is_cold"] = artifact.is_cold_storage()
        entry["transition_history"] = artifact.transition_history
        return entry

# 2026-05-22T16:05:00 update
