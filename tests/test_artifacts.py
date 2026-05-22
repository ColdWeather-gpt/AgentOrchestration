"""Tests for the artifacts module — metadata, lifecycle sync, and reporting."""

import pytest
import time
from src.artifacts.metadata import (
    ArtifactMetadata,
    ArtifactStore,
    StorageClass,
)
from src.artifacts.lifecycle import LifecycleSyncManager, StorageProviderStub
from src.artifacts.reporting import ArtifactReportGenerator, RetrievalWarning


class TestStorageClass:
    def test_from_string_standard(self):
        assert StorageClass.from_string("standard") == StorageClass.STANDARD

    def test_from_string_infrequent(self):
        assert StorageClass.from_string("infrequent_access") == StorageClass.INFREQUENT_ACCESS

    def test_from_string_ia_alias(self):
        assert StorageClass.from_string("IA") == StorageClass.INFREQUENT_ACCESS

    def test_from_string_archive(self):
        assert StorageClass.from_string("Archive") == StorageClass.ARCHIVE

    def test_from_string_deep_archive(self):
        assert StorageClass.from_string("Deep_Archive_Storage") == StorageClass.DEEP_ARCHIVE

    def test_from_string_unknown_defaults_to_standard(self):
        assert StorageClass.from_string("glacier") == StorageClass.STANDARD

    def test_is_cold(self):
        assert StorageClass.is_cold(StorageClass.ARCHIVE)
        assert StorageClass.is_cold(StorageClass.DEEP_ARCHIVE)
        assert not StorageClass.is_cold(StorageClass.STANDARD)
        assert not StorageClass.is_cold(StorageClass.INFREQUENT_ACCESS)

    def test_retrieval_estimates(self):
        assert StorageClass.STANDARD.retrieval_estimate == "instant"
        assert StorageClass.ARCHIVE.retrieval_estimate == "~15 minutes"
        assert StorageClass.DEEP_ARCHIVE.retrieval_estimate == "~12 hours"

    def test_cost_per_gb(self):
        assert StorageClass.STANDARD.cost_per_gb == 1.0
        assert StorageClass.DEEP_ARCHIVE.cost_per_gb < 0.5  # cheapest


class TestArtifactMetadata:
    def test_create_default_storage_class(self):
        meta = ArtifactMetadata(name="test-artifact")
        assert meta.storage_class == StorageClass.STANDARD
        assert not meta.is_cold_storage()

    def test_create_with_custom_class(self):
        meta = ArtifactMetadata(
            name="cold-artifact",
            storage_class=StorageClass.ARCHIVE,
        )
        assert meta.storage_class == StorageClass.ARCHIVE
        assert meta.is_cold_storage()

    def test_transition_to_new_class(self):
        meta = ArtifactMetadata(name="test")
        assert meta.transition_to(StorageClass.INFREQUENT_ACCESS, reason="lifecycle")
        assert meta.storage_class == StorageClass.INFREQUENT_ACCESS
        assert len(meta.transition_history) == 1
        assert meta.transition_history[0]["from"] == "standard"
        assert meta.transition_history[0]["to"] == "infrequent_access"

    def test_transition_to_same_class_is_noop(self):
        meta = ArtifactMetadata(name="test")
        assert not meta.transition_to(StorageClass.STANDARD)
        assert len(meta.transition_history) == 0

    def test_retrieval_warning_standard(self):
        meta = ArtifactMetadata(name="test")
        assert meta.retrieval_warning() is None

    def test_retrieval_warning_archive(self):
        meta = ArtifactMetadata(name="old-artifact", storage_class=StorageClass.ARCHIVE)
        warning = meta.retrieval_warning()
        assert warning is not None
        assert "Archive" in warning
        assert "~15 minutes" in warning

    def test_to_dict(self):
        meta = ArtifactMetadata(
            artifact_id="abc-123",
            name="test-artifact",
            artifact_type="model",
            storage_class=StorageClass.ARCHIVE,
            size_bytes=1024,
        )
        d = meta.to_dict()
        assert d["artifact_id"] == "abc-123"
        assert d["name"] == "test-artifact"
        assert d["storage_class"] == "archive"
        assert d["is_cold_storage"] is True
        assert d["retrieval_estimate"] == "~15 minutes"
        assert d["transition_count"] == 0

    def test_from_dict_roundtrip(self):
        original = ArtifactMetadata(
            name="roundtrip-test",
            storage_class=StorageClass.ARCHIVE,
            size_bytes=2048,
        )
        original.transition_to(StorageClass.INFREQUENT_ACCESS, reason="test")
        data = original.to_dict()
        restored = ArtifactMetadata.from_dict(data)
        assert restored.artifact_id == original.artifact_id
        assert restored.name == original.name
        assert restored.storage_class == original.storage_class
        assert restored.size_bytes == original.size_bytes


class TestArtifactStore:
    def setup_method(self):
        self.store = ArtifactStore()

    def test_store_and_get(self):
        meta = ArtifactMetadata(name="test")
        self.store.store(meta)
        assert self.store.get(meta.artifact_id) is meta

    def test_get_nonexistent(self):
        assert self.store.get("nonexistent") is None

    def test_count(self):
        self.store.store(ArtifactMetadata(name="a"))
        self.store.store(ArtifactMetadata(name="b"))
        assert self.store.count() == 2

    def test_delete(self):
        meta = ArtifactMetadata(name="test")
        self.store.store(meta)
        assert self.store.delete(meta.artifact_id)
        assert self.store.count() == 0

    def test_get_by_storage_class(self):
        a1 = ArtifactMetadata(name="hot", storage_class=StorageClass.STANDARD)
        a2 = ArtifactMetadata(name="cold", storage_class=StorageClass.ARCHIVE)
        self.store.store(a1)
        self.store.store(a2)
        cold = self.store.get_by_storage_class(StorageClass.ARCHIVE)
        assert len(cold) == 1
        assert cold[0].name == "cold"

    def test_get_cold_artifacts(self):
        a1 = ArtifactMetadata(name="hot")
        a2 = ArtifactMetadata(name="cold", storage_class=StorageClass.DEEP_ARCHIVE)
        a3 = ArtifactMetadata(name="warm", storage_class=StorageClass.INFREQUENT_ACCESS)
        self.store.store(a1)
        self.store.store(a2)
        self.store.store(a3)
        cold = self.store.get_cold_artifacts()
        assert len(cold) == 1
        assert cold[0].name == "cold"


class TestLifecycleSyncManager:
    def setup_method(self):
        self.store = ArtifactStore()
        self.provider = StorageProviderStub()
        self.sync = LifecycleSyncManager(
            artifact_store=self.store,
            storage_provider=self.provider,
            sync_interval_seconds=5,
        )

    def test_sync_with_no_artifacts(self):
        result = self.sync.sync()
        assert result["artifacts_checked"] == 0
        assert result["transitions_detected"] == 0

    def test_sync_detects_transition(self):
        meta = ArtifactMetadata(name="transition-me", storage_class=StorageClass.STANDARD)
        self.store.store(meta)

        self.provider.set_simulated_class(StorageClass.ARCHIVE)
        result = self.sync.sync()

        assert result["artifacts_checked"] == 1
        assert result["transitions_detected"] == 1
        assert result["new_cold_artifacts"] == [meta.artifact_id]
        assert meta.storage_class == StorageClass.ARCHIVE

    def test_sync_no_change(self):
        meta = ArtifactMetadata(name="stable", storage_class=StorageClass.STANDARD)
        self.store.store(meta)

        result = self.sync.sync()
        assert result["artifacts_checked"] == 1
        assert result["transitions_detected"] == 0
        assert meta.storage_class == StorageClass.STANDARD

    def test_sync_callback_fires(self):
        meta = ArtifactMetadata(name="cb-test", storage_class=StorageClass.STANDARD)
        self.store.store(meta)

        callbacks_fired = []

        def on_transition(artifact, old_class, new_class):
            callbacks_fired.append((artifact.artifact_id, old_class.value, new_class.value))

        self.sync.register_transition_callback(on_transition)
        self.provider.set_simulated_class(StorageClass.ARCHIVE)
        self.sync.sync()

        assert len(callbacks_fired) == 1
        assert callbacks_fired[0] == (meta.artifact_id, "standard", "archive")

    def test_should_run(self):
        assert self.sync.should_run()  # Never run before
        self.sync.sync()
        assert not self.sync.should_run()  # Just ran, interval is 5s

    def test_bulk_check_individual_overrides(self):
        a1 = ArtifactMetadata(name="a", storage_class=StorageClass.STANDARD)
        a2 = ArtifactMetadata(name="b", storage_class=StorageClass.STANDARD)
        self.store.store(a1)
        self.store.store(a2)

        self.provider.override_class(a1.artifact_id, StorageClass.DEEP_ARCHIVE)
        self.provider.override_class(a2.artifact_id, StorageClass.INFREQUENT_ACCESS)

        result = self.sync.sync()
        assert result["transitions_detected"] == 2
        assert a1.storage_class == StorageClass.DEEP_ARCHIVE
        assert a2.storage_class == StorageClass.INFREQUENT_ACCESS


class TestStorageProviderStub:
    def test_get_storage_class_default(self):
        provider = StorageProviderStub()
        assert provider.get_storage_class("any-id") == StorageClass.STANDARD

    def test_set_simulated_class(self):
        provider = StorageProviderStub()
        provider.set_simulated_class(StorageClass.DEEP_ARCHIVE)
        assert provider.get_storage_class("any-id") == StorageClass.DEEP_ARCHIVE

    def test_override_class(self):
        provider = StorageProviderStub()
        provider.override_class("special", StorageClass.ARCHIVE)
        assert provider.get_storage_class("special") == StorageClass.ARCHIVE
        assert provider.get_storage_class("other") == StorageClass.STANDARD

    def test_bulk_check(self):
        provider = StorageProviderStub()
        provider.override_class("a1", StorageClass.ARCHIVE)
        provider.override_class("a2", StorageClass.DEEP_ARCHIVE)
        result = provider.bulk_check(["a1", "a2", "a3"])
        assert result["a1"] == StorageClass.ARCHIVE
        assert result["a2"] == StorageClass.DEEP_ARCHIVE
        assert result["a3"] == StorageClass.STANDARD


class TestArtifactReportGenerator:
    def setup_method(self):
        self.store = ArtifactStore()
        self.generator = ArtifactReportGenerator(self.store)

    def test_empty_store_report(self):
        report = self.generator.generate_full_report()
        assert report["total_artifacts"] == 0
        assert report["cold_artifacts"] == 0
        assert len(report["retrieval_warnings"]) == 0

    def test_full_report_with_mixed_artifacts(self):
        self.store.store(ArtifactMetadata(name="hot", storage_class=StorageClass.STANDARD))
        self.store.store(ArtifactMetadata(name="warm", storage_class=StorageClass.INFREQUENT_ACCESS))
        self.store.store(ArtifactMetadata(name="cold", storage_class=StorageClass.ARCHIVE, size_bytes=1000))
        self.store.store(ArtifactMetadata(name="frozen", storage_class=StorageClass.DEEP_ARCHIVE))

        report = self.generator.generate_full_report()
        assert report["total_artifacts"] == 4
        assert report["cold_artifacts"] == 2
        assert len(report["retrieval_warnings"]) == 3  # infrequent_access + archive + deep_archive
        assert report["by_storage_class"]["standard"] == 1
        assert report["by_storage_class"]["archive"] == 1
        assert report["by_storage_class"]["deep_archive"] == 1

    def test_cost_summary(self):
        self.store.store(ArtifactMetadata(name="hot", storage_class=StorageClass.STANDARD, size_bytes=5_000_000_000))
        self.store.store(ArtifactMetadata(name="cold", storage_class=StorageClass.DEEP_ARCHIVE, size_bytes=50_000_000_000))

        summary = self.generator.generate_cost_summary()
        assert summary["total_artifacts"] == 2
        assert summary["estimated_monthly_cost_usd"] > 0

    def test_storage_class_report(self):
        self.store.store(ArtifactMetadata(name="a", storage_class=StorageClass.ARCHIVE))
        self.store.store(ArtifactMetadata(name="b", storage_class=StorageClass.STANDARD))
        self.store.store(ArtifactMetadata(name="c", storage_class=StorageClass.ARCHIVE))

        report = self.generator.generate_storage_class_report(StorageClass.ARCHIVE)
        assert report["count"] == 2
        assert len(report["artifacts"]) == 2

    def test_single_artifact_report(self):
        meta = ArtifactMetadata(name="single", storage_class=StorageClass.ARCHIVE)
        self.store.store(meta)

        report = self.generator.get_artifact_report(meta.artifact_id)
        assert report is not None
        assert report["name"] == "single"
        assert report["is_cold"] is True
        assert report["retrieval_warning"] is not None

    def test_nonexistent_artifact_report(self):
        assert self.generator.get_artifact_report("nonexistent") is None

# 2026-05-22T16:05:00 update
