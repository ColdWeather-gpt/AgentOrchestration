"""Lifecycle sync module — scheduled task that queries object storage
for lifecycle transitions and updates artifact metadata accordingly."""

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Set

from .metadata import ArtifactMetadata, ArtifactStore, StorageClass, STORAGE_CLASS_RETRIEVAL_MAP

logger = logging.getLogger(__name__)


class StorageProviderStub:
    """Stub that simulates an external object storage provider.

    In production, this would be replaced with an S3/CloudStorage client
    that queries lifecycle rules (e.g. S3 Lifecycle Configuration,
    GCS Object Lifecycle Management) and returns the current storage class
    for each object.

    The stub returns the same class for all artifacts — the real provider
    would query each object individually.
    """

    def __init__(self, simulated_class: StorageClass = StorageClass.STANDARD):
        self._simulated_class = simulated_class
        self._known_artifacts: Dict[str, StorageClass] = {}

    def set_simulated_class(self, storage_class: StorageClass) -> None:
        self._simulated_class = storage_class

    def get_storage_class(self, artifact_id: str, name: str = "") -> StorageClass:
        """Return the current storage class of an artifact from the external provider.

        In production, this would call the object storage API:
          s3_client.get_object(Bucket=bucket, Key=artifact_key)['StorageClass']
        """
        return self._known_artifacts.get(artifact_id, self._simulated_class)

    def bulk_check(self, artifact_ids: List[str]) -> Dict[str, StorageClass]:
        """Check storage class for multiple artifacts at once.

        In production, this could use batch operations (S3 Batch, GCS bulk).
        """
        return {aid: self.get_storage_class(aid) for aid in artifact_ids}

    def override_class(self, artifact_id: str, storage_class: StorageClass) -> None:
        """Override the simulated class for a specific artifact (for testing)."""
        self._known_artifacts[artifact_id] = storage_class


class LifecycleSyncManager:
    """Manages scheduled sync of storage class transitions.

    Runs a sync cycle that:
      1. Queries the storage provider for the current storage class of each artifact
      2. Compares against cached metadata
      3. Records transitions when classes differ
      4. Logs warnings for artifacts that moved to cold storage
    """

    def __init__(
        self,
        artifact_store: ArtifactStore,
        storage_provider: Optional[StorageProviderStub] = None,
        sync_interval_seconds: int = 3600,
    ):
        self.artifact_store = artifact_store
        self.storage_provider = storage_provider or StorageProviderStub()
        self.sync_interval_seconds = sync_interval_seconds
        self._last_sync_at: Optional[float] = None
        self._sync_count: int = 0
        self._transition_callbacks: List[Callable[[ArtifactMetadata, StorageClass, StorageClass], None]] = []

    def register_transition_callback(
        self, callback: Callable[[ArtifactMetadata, StorageClass, StorageClass], None]
    ) -> None:
        """Register a callback that fires on each detected transition.

        The callback receives (artifact, old_class, new_class).
        Useful for metrics, alerting, or webhook notifications.
        """
        self._transition_callbacks.append(callback)

    def sync(self) -> Dict[str, Any]:
        """Run a single sync cycle. Returns a summary dict.

        Returns:
            {
                "artifacts_checked": int,
                "transitions_detected": int,
                "errors": int,
                "new_cold_artifacts": List[str],
                "details": [...],
            }
        """
        artifacts = self.artifact_store.list()
        if not artifacts:
            self._last_sync_at = time.time()
            self._sync_count += 1
            return {
                "artifacts_checked": 0,
                "transitions_detected": 0,
                "errors": 0,
                "new_cold_artifacts": [],
                "details": [],
            }

        artifact_ids = [a.artifact_id for a in artifacts]
        try:
            current_classes = self.storage_provider.bulk_check(artifact_ids)
        except Exception as e:
            logger.error(f"Storage provider bulk check failed: {e}")
            return {
                "artifacts_checked": len(artifact_ids),
                "transitions_detected": 0,
                "errors": len(artifact_ids),
                "new_cold_artifacts": [],
                "details": [],
            }

        transitions = 0
        errors = 0
        new_cold: List[str] = []
        details: List[Dict[str, Any]] = []

        for artifact in artifacts:
            current = current_classes.get(artifact.artifact_id)
            if current is None:
                errors += 1
                continue

            old_class = artifact.storage_class
            if current == old_class:
                continue

            was_cold = artifact.is_cold_storage()
            reason = f"Lifecycle sync detected transition"
            artifact.transition_to(current, reason=reason)
            transitions += 1

            for cb in self._transition_callbacks:
                try:
                    cb(artifact, old_class, current)
                except Exception as e:
                    logger.warning(f"Transition callback failed: {e}")

            if not was_cold and artifact.is_cold_storage():
                new_cold.append(artifact.artifact_id)

            details.append({
                "artifact_id": artifact.artifact_id,
                "name": artifact.name,
                "from": old_class.value,
                "to": current.value,
                "retrieval_estimate": STORAGE_CLASS_RETRIEVAL_MAP.get(current.value, "unknown"),
            })

            logger.info(
                f"Artifact {artifact.name} ({artifact.artifact_id[:8]}...) "
                f"storage class changed: {old_class.value} → {current.value}"
            )

        self._last_sync_at = time.time()
        self._sync_count += 1

        return {
            "artifacts_checked": len(artifacts),
            "transitions_detected": transitions,
            "errors": errors,
            "new_cold_artifacts": new_cold,
            "details": details,
        }

    @property
    def last_sync_at(self) -> Optional[float]:
        return self._last_sync_at

    @property
    def sync_count(self) -> int:
        return self._sync_count

    def should_run(self) -> bool:
        """Return True if enough time has passed since the last sync."""
        if self._last_sync_at is None:
            return True
        return (time.time() - self._last_sync_at) >= self.sync_interval_seconds

# 2026-05-22T16:05:00 update
