"""Artifact metadata model with storage class tracking."""

import time
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import uuid4


class StorageClass(Enum):
    """Object storage classes ordered from fastest/hottest to slowest/coldest."""
    STANDARD = "standard"
    INFREQUENT_ACCESS = "infrequent_access"
    ARCHIVE = "archive"
    DEEP_ARCHIVE = "deep_archive"

    @property
    def retrieval_estimate(self) -> str:
        """Estimated retrieval latency for this storage class."""
        estimates = {
            "standard": "instant",
            "infrequent_access": "~1 minute",
            "archive": "~15 minutes",
            "deep_archive": "~12 hours",
        }
        return estimates.get(self.value, "unknown")

    @property
    def cost_per_gb(self) -> float:
        """Relative storage cost (normalised to STANDARD = 1.0)."""
        costs = {
            "standard": 1.0,
            "infrequent_access": 0.5,
            "archive": 0.25,
            "deep_archive": 0.10,
        }
        return costs.get(self.value, 1.0)

    @classmethod
    def is_cold(cls, storage_class: "StorageClass") -> bool:
        """Return True if the storage class is slower than standard."""
        return storage_class in (cls.ARCHIVE, cls.DEEP_ARCHIVE)

    @classmethod
    def from_string(cls, value: str) -> "StorageClass":
        """Parse a storage class string, case-insensitive."""
        mapping = {
            "standard": cls.STANDARD,
            "infrequent_access": cls.INFREQUENT_ACCESS,
            "infrequent access": cls.INFREQUENT_ACCESS,
            "ia": cls.INFREQUENT_ACCESS,
            "archive": cls.ARCHIVE,
            "deep_archive": cls.DEEP_ARCHIVE,
            "deep archive": cls.DEEP_ARCHIVE,
            "deep_archive_storage": cls.DEEP_ARCHIVE,
        }
        return mapping.get(value.strip().lower(), cls.STANDARD)


TRANSITION_ORDER = [
    StorageClass.STANDARD,
    StorageClass.INFREQUENT_ACCESS,
    StorageClass.ARCHIVE,
    StorageClass.DEEP_ARCHIVE,
]

STORAGE_CLASS_RETRIEVAL_MAP = {
    "standard": "instant",
    "infrequent_access": "~1 minute",
    "archive": "~15 minutes",
    "deep_archive": "~12 hours",
}


class ArtifactMetadata:
    """Tracks an artifact's identity, storage class, and lifecycle transitions."""

    def __init__(
        self,
        artifact_id: str = "",
        name: str = "",
        artifact_type: str = "",
        storage_class: StorageClass = StorageClass.STANDARD,
        size_bytes: int = 0,
    ):
        self.artifact_id = artifact_id or str(uuid4())
        self.name = name
        self.artifact_type = artifact_type
        self.storage_class = storage_class
        self.size_bytes = size_bytes
        self.created_at: float = time.time()
        self.updated_at: float = time.time()
        self.last_storage_transition_at: Optional[float] = None
        self.transition_history: List[Dict[str, Any]] = []

    def transition_to(self, new_class: StorageClass, reason: str = "") -> bool:
        """Record a storage class transition. Returns True if the class actually changed.

        Only records transitions that are to a *different* storage class
        (i.e. idempotent — transitioning to the current class is a no-op).
        """
        if new_class == self.storage_class:
            return False

        old_class = self.storage_class
        self.storage_class = new_class
        self.last_storage_transition_at = time.time()
        self.updated_at = time.time()

        self.transition_history.append({
            "from": old_class.value,
            "to": new_class.value,
            "timestamp": self.last_storage_transition_at,
            "reason": reason,
        })
        return True

    def is_cold_storage(self) -> bool:
        """Return True if this artifact is in a cold (non-standard) storage class."""
        return StorageClass.is_cold(self.storage_class)

    def retrieval_warning(self) -> Optional[str]:
        """Return a human-readable warning if this artifact is in cold storage."""
        if self.storage_class == StorageClass.STANDARD:
            return None
        return (
            f"Artifact '{self.name}' ({self.artifact_id[:8]}...) is in "
            f"{self.storage_class.value.replace('_', ' ').title()} storage. "
            f"Estimated retrieval time: {STORAGE_CLASS_RETRIEVAL_MAP.get(self.storage_class.value, 'unknown')}. "
            f"Additional retrieval costs may apply."
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a dictionary for API responses."""
        return {
            "artifact_id": self.artifact_id,
            "name": self.name,
            "artifact_type": self.artifact_type,
            "storage_class": self.storage_class.value,
            "size_bytes": self.size_bytes,
            "retrieval_estimate": STORAGE_CLASS_RETRIEVAL_MAP.get(self.storage_class.value, "unknown"),
            "is_cold_storage": self.is_cold_storage(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_storage_transition_at": self.last_storage_transition_at,
            "transition_count": len(self.transition_history),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ArtifactMetadata":
        """Deserialize from a dictionary."""
        obj = cls(
            artifact_id=data.get("artifact_id", ""),
            name=data.get("name", ""),
            artifact_type=data.get("artifact_type", ""),
            storage_class=StorageClass.from_string(data.get("storage_class", "standard")),
            size_bytes=data.get("size_bytes", 0),
        )
        obj.created_at = data.get("created_at", obj.created_at)
        obj.updated_at = data.get("updated_at", obj.updated_at)
        obj.last_storage_transition_at = data.get("last_storage_transition_at")
        obj.transition_history = data.get("transition_history", [])
        return obj


class ArtifactStore:
    """In-memory store for artifact metadata.

    Follows the same in-memory pattern as AgentRegistry and MetricsCollector.
    A production deployment would replace this with a database backend.
    """

    def __init__(self):
        self._artifacts: Dict[str, ArtifactMetadata] = {}

    def store(self, artifact: ArtifactMetadata) -> None:
        self._artifacts[artifact.artifact_id] = artifact

    def get(self, artifact_id: str) -> Optional[ArtifactMetadata]:
        return self._artifacts.get(artifact_id)

    def list(self) -> List[ArtifactMetadata]:
        return list(self._artifacts.values())

    def count(self) -> int:
        return len(self._artifacts)

    def delete(self, artifact_id: str) -> bool:
        return self._artifacts.pop(artifact_id, None) is not None

    def get_by_storage_class(self, storage_class: StorageClass) -> List[ArtifactMetadata]:
        return [a for a in self._artifacts.values() if a.storage_class == storage_class]

    def get_cold_artifacts(self) -> List[ArtifactMetadata]:
        return [a for a in self._artifacts.values() if a.is_cold_storage()]

# 2026-05-22T16:05:00 update
