"""Tests for the Webhook Manager — event type validation, subscription lifecycle,
delivery, retries, and workspace isolation."""

import time
from unittest.mock import Mock

import pytest

from src.api.webhooks import (
    WebhookManager,
    WebhookSubscription,
    WebhookEventType,
    EVENT_TYPE_ALLOWLIST,
    InvalidEventTypeError,
    DeliveryRecord,
)


class TestEventTypeAllowlist:
    """Coverage for bounty #4516: validate event type allowlist at subscription create."""

    def setup_method(self):
        self.manager = WebhookManager()

    # ── Allowlist at subscription creation ──────────────────────────────

    def test_create_subscription_valid_event_types(self):
        """A subscription with valid event types from the allowlist succeeds."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=["agent.registered", "agent.status_changed"],
        )
        assert sub is not None
        assert sub.id is not None
        assert sub.event_types == {"agent.registered", "agent.status_changed"}
        assert sub.enabled is True

    def test_create_subscription_single_event_type(self):
        """A subscription with a single valid event type works."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=["task.completed"],
        )
        assert sub.event_types == {"task.completed"}

    def test_create_subscription_rejects_invalid_event_type(self):
        """A subscription with an unknown event type is rejected at creation."""
        with pytest.raises(InvalidEventTypeError) as exc:
            self.manager.create_subscription(
                workspace_id="ws-1",
                url="https://example.com/hooks",
                event_types=["agent.registered", "made.up.type"],
            )
        assert "made.up.type" in str(exc.value)

    def test_create_subscription_rejects_all_invalid(self):
        """All invalid types are reported in the error message."""
        with pytest.raises(InvalidEventTypeError) as exc:
            self.manager.create_subscription(
                workspace_id="ws-1",
                url="https://example.com/hooks",
                event_types=["foo.bar", "baz.qux"],
            )
        msg = str(exc.value)
        assert "foo.bar" in msg
        assert "baz.qux" in msg

    def test_create_subscription_empty_event_list(self):
        """An empty event type list is valid (no events delivered)."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=[],
        )
        assert sub.event_types == set()

    def test_create_subscription_generates_secret(self):
        """A secret is auto-generated if not provided."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=["system.heartbeat"],
        )
        assert sub.secret is not None
        assert len(sub.secret) == 32

    # ── Update validation ───────────────────────────────────────────────

    def test_update_subscription_validates_event_types(self):
        """Updating event types also checks the allowlist."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=["agent.registered"],
        )
        with pytest.raises(InvalidEventTypeError):
            self.manager.update_subscription(
                sub.id,
                event_types=["agent.registered", "invalid.type"],
            )
        # Original types should be preserved
        assert self.manager.get_subscription(sub.id).event_types == {"agent.registered"}

    def test_update_subscription_allows_valid_change(self):
        """Changing to a different valid event type succeeds."""
        sub = self.manager.create_subscription(
            workspace_id="ws-1",
            url="https://example.com/hooks",
            event_types=["agent.registered"],
        )
        assert self.manager.update_subscription(
            sub.id,
            event_types=["task.completed", "task.failed"],
        )
        updated = self.manager.get_subscription(sub.id)
        assert updated.event_types == {"task.completed", "task.failed"}

    # ── Subscription lifecycle ─────────────────────────────────────────

    def test_get_nonexistent_subscription(self):
        assert self.manager.get_subscription("no-such-id") is None

    def test_list_subscriptions_by_workspace(self):
        self.manager.create_subscription("ws-1", "https://a.com/hooks", ["agent.registered"])
        self.manager.create_subscription("ws-1", "https://b.com/hooks", ["task.created"])
        self.manager.create_subscription("ws-2", "https://c.com/hooks", ["agent.registered"])
        ws1_subs = self.manager.list_subscriptions(workspace_id="ws-1")
        assert len(ws1_subs) == 2
        ws2_subs = self.manager.list_subscriptions(workspace_id="ws-2")
        assert len(ws2_subs) == 1

    def test_delete_subscription(self):
        sub = self.manager.create_subscription("ws-1", "https://a.com/hooks", ["agent.registered"])
        assert self.manager.delete_subscription(sub.id)
        assert self.manager.get_subscription(sub.id) is None

    def test_delete_nonexistent(self):
        assert not self.manager.delete_subscription("no-such-id")

    # ── Workspace isolation ────────────────────────────────────────────

    def test_workspace_isolation(self):
        """Subscriptions from different workspaces are not visible cross-workspace."""
        self.manager.create_subscription("ws-alpha", "https://alpha.com/hooks", ["agent.registered"])
        self.manager.create_subscription("ws-beta", "https://beta.com/hooks", ["task.created"])
        alpha = self.manager.workspace_subscriptions("ws-alpha")
        beta = self.manager.workspace_subscriptions("ws-beta")
        assert len(alpha) == 1
        assert len(beta) == 1
        assert alpha[0].url == "https://alpha.com/hooks"
        assert beta[0].url == "https://beta.com/hooks"

    # ── Delivery ────────────────────────────────────────────────────────

    def test_dispatch_valid_event_succeeds(self, monkeypatch):
        """Dispatching an allowlisted event calls the delivery handler."""
        handler = Mock(return_value=(200, None))
        self.manager.set_delivery_handler(handler)
        self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])

        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert len(records) == 1
        assert records[0].success is True
        assert records[0].status_code == 200
        assert records[0].event_type == "task.completed"
        handler.assert_called_once()

    def test_dispatch_unknown_event_type_raises(self):
        """Dispatching a non-allowlisted event type raises."""
        self.manager.create_subscription("ws-1", "https://example.com/hooks", ["agent.registered"])
        with pytest.raises(InvalidEventTypeError):
            self.manager.dispatch("made.up.event", {})

    def test_dispatch_skips_disabled_subscriptions(self):
        """Disabled subscriptions do not receive events."""
        handler = Mock()
        self.manager.set_delivery_handler(handler)
        sub = self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])
        self.manager.update_subscription(sub.id, enabled=False)

        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert len(records) == 0
        handler.assert_not_called()

    def test_dispatch_only_matched_event_types(self):
        """Only subscriptions that include the dispatched event type receive it."""
        handler = Mock(return_value=(200, None))
        self.manager.set_delivery_handler(handler)
        self.manager.create_subscription("ws-1", "https://a.com/hooks", ["task.completed"])
        self.manager.create_subscription("ws-2", "https://b.com/hooks", ["agent.registered"])

        records = self.manager.dispatch("agent.registered", {"agent_id": "a-1"})
        assert len(records) == 1
        # Only the second sub received it
        assert records[0].subscription_id != self.manager.list_subscriptions()[0].id

    def test_delivery_failure_recorded(self):
        """A non-2xx response is recorded as a failure."""
        handler = Mock(return_value=(500, "Internal Server Error"))
        self.manager.set_delivery_handler(handler)
        self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])

        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert len(records) == 1
        assert records[0].success is False
        assert records[0].status_code == 500

    def test_delivery_handler_exception_recorded(self):
        """An exception in the handler is recorded as a failure."""
        def failing_handler(url, payload, secret):
            raise ConnectionError("Connection refused")
        self.manager.set_delivery_handler(failing_handler)
        self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])

        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert len(records) == 1
        assert records[0].success is False
        assert "Connection refused" in (records[0].error_message or "")

    # ── Idempotent retries ─────────────────────────────────────────────

    def test_retry_failed_delivery(self, monkeypatch):
        """A failed delivery can be retried and succeed."""
        attempt = [0]

        def flaky_handler(url, payload, secret):
            attempt[0] += 1
            if attempt[0] == 1:
                return (502, "Bad Gateway")
            return (200, None)

        self.manager.set_delivery_handler(flaky_handler)
        self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])
        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert records[0].success is False

        retry = self.manager.retry_delivery(records[0].id)
        assert retry is not None
        assert retry.success is True

    def test_retry_exhausts_max_retries(self):
        """Retries stop after max_retries attempts."""
        handler = Mock(return_value=(500, "Error"))
        self.manager.set_delivery_handler(handler)
        sub = self.manager.create_subscription("ws-1", "https://example.com/hooks", ["task.completed"])

        # Dispatch fails
        records = self.manager.dispatch("task.completed", {"task_id": "t-1"})
        assert records[0].success is False

        # Exhaust retries
        for _ in range(sub.max_retries):
            self.manager.retry_delivery(records[0].id)

        # Next retry returns None
        assert self.manager.retry_delivery(records[0].id) is None

    def test_retry_nonexistent_record(self):
        assert self.manager.retry_delivery("no-such-record") is None

    # ── Payload signing ────────────────────────────────────────────────

    def test_sign_payload_consistent(self):
        """Signing the same payload twice with the same secret produces the same signature."""
        sig1 = WebhookManager.sign_payload({"event": "test"}, "secret123")
        sig2 = WebhookManager.sign_payload({"event": "test"}, "secret123")
        assert sig1 == sig2

    def test_sign_payload_different_secrets(self):
        """Different secrets produce different signatures."""
        sig1 = WebhookManager.sign_payload({"event": "test"}, "secret-a")
        sig2 = WebhookManager.sign_payload({"event": "test"}, "secret-b")
        assert sig1 != sig2

    # ── Allowlist introspection ────────────────────────────────────────

    def test_allowlist_contains_standard_events(self):
        assert WebhookEventType.AGENT_REGISTERED.value in EVENT_TYPE_ALLOWLIST
        assert WebhookEventType.TASK_COMPLETED.value in EVENT_TYPE_ALLOWLIST
        assert WebhookEventType.SYSTEM_HEARTBEAT.value in EVENT_TYPE_ALLOWLIST

    def test_custom_allowlist(self):
        """A custom allowlist restricts what event types are accepted."""
        manager = WebhookManager(allowlist={"custom.event.one", "custom.event.two"})
        sub = manager.create_subscription("ws-1", "https://example.com/hooks", ["custom.event.one"])
        assert sub.event_types == {"custom.event.one"}
        with pytest.raises(InvalidEventTypeError):
            manager.create_subscription("ws-1", "https://example.com/hooks", ["agent.registered"])

    # ── Delivery history ───────────────────────────────────────────────

    def test_delivery_history_filtered(self):
        handler = Mock(return_value=(200, None))
        self.manager.set_delivery_handler(handler)
        sub = self.manager.create_subscription("ws-1", "https://a.com/hooks", ["task.completed", "task.failed"])
        sub2 = self.manager.create_subscription("ws-2", "https://b.com/hooks", ["task.completed"])

        self.manager.dispatch("task.completed", {"task_id": "t-1"})
        self.manager.dispatch("task.failed", {"task_id": "t-1"})

        history = self.manager.delivery_history(subscription_id=sub.id)
        assert len(history) == 2
        # Ensure records from sub2 are excluded
        history_ids = {r.subscription_id for r in history}
        assert history_ids == {sub.id}

    # ── Edge cases ─────────────────────────────────────────────────────

    def test_subscription_update_toggle_enabled(self):
        sub = self.manager.create_subscription("ws-1", "https://a.com/hooks", ["agent.registered"])
        assert sub.enabled is True
        self.manager.update_subscription(sub.id, enabled=False)
        assert self.manager.get_subscription(sub.id).enabled is False
        self.manager.update_subscription(sub.id, enabled=True)
        assert self.manager.get_subscription(sub.id).enabled is True

    def test_update_subscription_url(self):
        sub = self.manager.create_subscription("ws-1", "https://old.com/hooks", ["agent.registered"])
        self.manager.update_subscription(sub.id, url="https://new.com/hooks")
        assert self.manager.get_subscription(sub.id).url == "https://new.com/hooks"

    def test_dispatch_empty_subscriptions(self):
        """Dispatching with no matching subscriptions returns empty list."""
        records = self.manager.dispatch("agent.registered", {"agent_id": "a-1"})
        assert records == []

    def test_update_nonexistent_subscription(self):
        assert not self.manager.update_subscription("no-such-id", url="https://x.com")
