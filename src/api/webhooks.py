"""Webhook Manager — Subscription registration, event type validation, and delivery.

Supports event type allowlisting at subscription creation time, preventing
delivery of events that haven't been explicitly opted into by the subscriber.
"""

import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


class WebhookEventType(str, Enum):
    """Canonical event types supported by the platform."""

    AGENT_REGISTERED = "agent.registered"
    AGENT_STATUS_CHANGED = "agent.status_changed"
    AGENT_DELETED = "agent.deleted"
    TASK_CREATED = "task.created"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    WORKFLOW_STARTED = "workflow.started"
    WORKFLOW_COMPLETED = "workflow.completed"
    WORKFLOW_FAILED = "workflow.failed"
    METRICS_THRESHOLD = "metrics.threshold_breached"
    SYSTEM_HEARTBEAT = "system.heartbeat"


# The well-known allowlist of event types.  Any event type submitted outside
# this set is rejected at subscription creation time.
EVENT_TYPE_ALLOWLIST: Set[str] = {e.value for e in WebhookEventType}


class WebhookError(Exception):
    """Base exception for webhook-related errors."""


class InvalidEventTypeError(WebhookError):
    """Raised when a subscription is created with a disallowed event type."""


class DeliveryFailedError(WebhookError):
    """Raised when a webhook delivery attempt fails."""


@dataclass
class WebhookSubscription:
    """A single webhook subscription owned by a workspace."""

    id: str
    workspace_id: str
    url: str
    event_types: Set[str]
    secret: str
    enabled: bool = True
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_delivery_at: Optional[float] = None
    retry_count: int = 0
    max_retries: int = 3


@dataclass
class DeliveryRecord:
    """Record of a single webhook delivery attempt."""

    id: str
    subscription_id: str
    event_type: str
    payload_hash: str
    status_code: Optional[int] = None
    success: bool = False
    attempted_at: float = field(default_factory=time.time)
    error_message: Optional[str] = None


class WebhookManager:
    """Manages webhook subscriptions, event type validation, and delivery."""

    def __init__(self, allowlist: Optional[Set[str]] = None):
        self._subscriptions: Dict[str, WebhookSubscription] = {}
        self._delivery_records: List[DeliveryRecord] = []
        self._allowlist: Set[str] = allowlist or EVENT_TYPE_ALLOWLIST
        self._delivery_handler: Optional[Callable] = None

    # ── Subscription management ─────────────────────────────────────

    def create_subscription(
        self,
        workspace_id: str,
        url: str,
        event_types: List[str],
        secret: Optional[str] = None,
    ) -> WebhookSubscription:
        """Create a new webhook subscription.

        Validates that *all* requested event types are in the allowlist
        *before* persisting the subscription.  This is the "fail closed
        at subscription create" enforcement point.
        """
        event_set = set(event_types)
        invalid = event_set - self._allowlist
        if invalid:
            raise InvalidEventTypeError(
                f"Event type(s) not in allowlist: {sorted(invalid)}. "
                f"Allowed: {sorted(self._allowlist)}"
            )

        sub = WebhookSubscription(
            id=str(uuid.uuid4()),
            workspace_id=workspace_id,
            url=url,
            event_types=event_set,
            secret=secret or self._generate_secret(),
        )
        self._subscriptions[sub.id] = sub
        logger.info(
            "Webhook subscription created: id=%s workspace=%s events=%s",
            sub.id, workspace_id, sorted(event_set),
        )
        return sub

    def get_subscription(self, subscription_id: str) -> Optional[WebhookSubscription]:
        return self._subscriptions.get(subscription_id)

    def list_subscriptions(self, workspace_id: Optional[str] = None) -> List[WebhookSubscription]:
        if workspace_id:
            return [s for s in self._subscriptions.values() if s.workspace_id == workspace_id]
        return list(self._subscriptions.values())

    def update_subscription(
        self,
        subscription_id: str,
        url: Optional[str] = None,
        event_types: Optional[List[str]] = None,
        enabled: Optional[bool] = None,
    ) -> bool:
        """Update an existing subscription.

        If *event_types* is provided, the new set is also validated against
        the allowlist before applying the change.
        """
        sub = self._subscriptions.get(subscription_id)
        if sub is None:
            return False

        if event_types is not None:
            event_set = set(event_types)
            invalid = event_set - self._allowlist
            if invalid:
                raise InvalidEventTypeError(
                    f"Event type(s) not in allowlist: {sorted(invalid)}"
                )
            sub.event_types = event_set

        if url is not None:
            sub.url = url
        if enabled is not None:
            sub.enabled = enabled

        sub.updated_at = time.time()
        return True

    def delete_subscription(self, subscription_id: str) -> bool:
        sub = self._subscriptions.pop(subscription_id, None)
        return sub is not None

    # ── Event delivery ──────────────────────────────────────────────

    def set_delivery_handler(self, handler: Callable) -> None:
        """Register an external handler that performs the actual HTTP POST.

        The handler receives (url, payload_dict, secret) and should return
        (status_code, error_message_or_None).
        """
        self._delivery_handler = handler

    def dispatch(self, event_type: str, payload: Dict[str, Any]) -> List[DeliveryRecord]:
        """Dispatch an event to all subscriptions that include *event_type*.

        Returns a list of DeliveryRecord (one per matched subscription).
        Idempotent retry is not handled here — the caller retries via
        ``retry_delivery`` for records that failed transiently.
        """
        if event_type not in self._allowlist:
            raise InvalidEventTypeError(
                f"Cannot dispatch unknown event type: {event_type}"
            )

        records: List[DeliveryRecord] = []
        for sub in self._subscriptions.values():
            if not sub.enabled or event_type not in sub.event_types:
                continue

            record = DeliveryRecord(
                id=str(uuid.uuid4()),
                subscription_id=sub.id,
                event_type=event_type,
                payload_hash=hashlib.sha256(
                    json.dumps(payload, sort_keys=True).encode()
                ).hexdigest()[:16],
            )

            if self._delivery_handler:
                try:
                    status_code, error = self._delivery_handler(sub.url, payload, sub.secret)
                    record.status_code = status_code
                    record.success = 200 <= status_code < 300
                    record.error_message = error
                except Exception as exc:
                    record.success = False
                    record.error_message = str(exc)

            record.attempted_at = time.time()
            if record.success:
                sub.last_delivery_at = record.attempted_at
                sub.retry_count = 0
            else:
                sub.retry_count += 1

            self._delivery_records.append(record)
            records.append(record)
            logger.info(
                "Delivery %s: sub=%s event=%s success=%s",
                record.id, sub.id, event_type, record.success,
            )

        return records

    def retry_delivery(self, record_id: str) -> Optional[DeliveryRecord]:
        """Retry a single failed delivery.

        Returns ``None`` if the record doesn't exist, the subscription
        is disabled, or max retries have been exhausted.
        """
        for record in self._delivery_records:
            if record.id != record_id:
                continue
            sub = self._subscriptions.get(record.subscription_id)
            if sub is None or not sub.enabled:
                return None
            if sub.retry_count >= sub.max_retries:
                logger.warning("Max retries reached for delivery %s", record_id)
                return None

            if self._delivery_handler:
                try:
                    status_code, error = self._delivery_handler(
                        sub.url, {"event": record.event_type}, sub.secret
                    )
                    record.status_code = status_code
                    record.success = 200 <= status_code < 300
                    record.error_message = error
                except Exception as exc:
                    record.success = False
                    record.error_message = str(exc)

            record.attempted_at = time.time()
            if record.success:
                sub.last_delivery_at = record.attempted_at
                sub.retry_count = 0
            else:
                sub.retry_count += 1

            return record

        return None

    # ── Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _generate_secret() -> str:
        return hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:32]

    @staticmethod
    def sign_payload(payload: Dict[str, Any], secret: str) -> str:
        """HMAC-SHA256 signature for webhook payload verification."""
        body = json.dumps(payload, sort_keys=True).encode()
        return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    # ── Workspace isolation ─────────────────────────────────────────

    def workspace_subscriptions(self, workspace_id: str) -> List[WebhookSubscription]:
        """Return only subscriptions owned by *workspace_id*.

        This is the workspace isolation enforcement point: no subscription
        is visible outside its owning workspace.
        """
        return [s for s in self._subscriptions.values() if s.workspace_id == workspace_id]

    # ── Introspection ───────────────────────────────────────────────

    @property
    def allowlist(self) -> Set[str]:
        return set(self._allowlist)

    def delivery_history(self, subscription_id: Optional[str] = None, limit: int = 50) -> List[DeliveryRecord]:
        """Retrieve delivery history, optionally filtered by subscription."""
        records = self._delivery_records
        if subscription_id:
            records = [r for r in records if r.subscription_id == subscription_id]
        return sorted(records, key=lambda r: r.attempted_at, reverse=True)[:limit]
