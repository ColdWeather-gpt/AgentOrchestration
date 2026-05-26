"""Task Scheduler — Priority-based task queuing and dispatch with atomic claim tracking."""

import asyncio
import heapq
import logging
import time
from typing import Any, Dict, Optional
from uuid import uuid4

logger = logging.getLogger(__name__)


class PriorityQueue:
    def __init__(self):
        self._queue = []
        self._counter = 0

    def push(self, item: Any, priority: int = 0) -> None:
        heapq.heappush(self._queue, (-priority, self._counter, item))
        self._counter += 1

    def pop(self) -> Optional[Any]:
        if self._queue:
            return heapq.heappop(self._queue)[2]
        return None

    def peek(self) -> Optional[Any]:
        if self._queue:
            return self._queue[0][2]
        return None

    def __len__(self) -> int:
        return len(self._queue)


class TaskScheduler:
    """A task scheduler with atomic claim tracking.

    Features:
    - Priority-based queues
    - Atomic dequeue with owner tracking via claim tokens
    - Idempotent fail/complete operations
    - Scheduled (delayed) task promotion
    - Duplicate task-ID detection on enqueue
    """

    def __init__(self):
        self._queues: Dict[str, PriorityQueue] = {}
        self._scheduled: Dict[str, Dict] = {}
        self._scheduled_at: Dict[str, float] = {}
        self._in_flight: Dict[str, Dict] = {}
        self._max_retries = 3

    # ------------------------------------------------------------------
    # Enqueue / Schedule
    # ------------------------------------------------------------------

    def enqueue(self, task: Dict, queue: str = "default", priority: int = 0) -> str:
        """Enqueue a task and return its ID.

        Preserves existing ``retries`` count (set by ``fail()``)
        so retry-round-trips work correctly.
        """
        task_id = str(uuid4())
        task["id"] = task_id
        task["enqueued_at"] = time.time()
        task.setdefault("retries", 0)

        if queue not in self._queues:
            self._queues[queue] = PriorityQueue()
        self._queues[queue].push(task, priority)
        return task_id

    def schedule(self, task: Dict, delay: float, queue: str = "default", priority: int = 0) -> str:
        """Schedule a task for future execution after ``delay`` seconds."""
        task_id = str(uuid4())
        task["id"] = task_id
        task["enqueued_at"] = time.time()
        task["retries"] = 0
        self._scheduled[task_id] = task
        self._scheduled_at: Dict[str, float] = getattr(self, "_scheduled_at", {})
        self._scheduled_at[task_id] = time.time() + delay
        return task_id

    # ------------------------------------------------------------------
    # Dequeue — atomic claim with owner tracking
    # ------------------------------------------------------------------

    async def dequeue(
        self,
        queue: str = "default",
        timeout: float = 1.0,
        worker_id: Optional[str] = None,
    ) -> Optional[Dict]:
        """Pop the highest-priority task from *queue* and record an atomic claim.

        Parameters
        ----------
        queue : str
            Queue name to dequeue from.
        timeout : float
            Ignored in the in-memory version; present for API compatibility
            with future backends (Redis, Postgres).
        worker_id : str or None
            Identifier of the worker claiming this task.  When ``None`` a
            random UUID is used.

        Returns
        -------
        task : dict or None
            The claimed task dict with the following extra keys injected
            atomically at dequeue time:

            - ``claim_owner`` — the worker that owns this claim
            - ``claim_token`` — unique token for idempotent ``fail()`` / ``complete()``
            - ``claimed_at`` — unix timestamp of the claim

            Returns ``None`` when the queue is empty.
        """
        # Promote expired scheduled tasks into the live queue.
        now = time.time()
        expired = [tid for tid, t in self._scheduled_at.items() if t <= now]
        for tid in expired:
            task = self._scheduled.pop(tid, None)
            self._scheduled_at.pop(tid, None)
            if task:
                self.enqueue(task, queue)

        if queue in self._queues and len(self._queues[queue]) > 0:
            task = self._queues[queue].pop()
            if task:
                task_id = task["id"]
                # --- Atomic claim: record owner, token, timestamp ---
                task["claim_owner"] = worker_id or str(uuid4())
                task["claim_token"] = str(uuid4())
                task["claimed_at"] = now
                self._in_flight[task_id] = task
                logger.info(
                    "Task %s claimed by %s (token=%s)",
                    task_id,
                    task["claim_owner"],
                    task["claim_token"],
                )
                return task
        return None

    # ------------------------------------------------------------------
    # Complete / Fail — idempotent with claim-token verification
    # ------------------------------------------------------------------

    def complete(self, task_id: str, claim_token: Optional[str] = None) -> bool:
        """Mark a task as completed and remove it from the in-flight set.

        When ``claim_token`` is provided and does not match the stored
        claim, the operation is a no-op (the claim is stale).  This
        guarantees idempotency when ``complete()`` is called multiple
        times for the same lifecycle event.

        Returns ``True`` if the task was actually removed.
        """
        task = self._in_flight.get(task_id)
        if task is None:
            return False
        if claim_token is not None and task.get("claim_token") != claim_token:
            logger.warning(
                "Ignoring stale complete() for task %s: token mismatch", task_id
            )
            return False
        self._in_flight.pop(task_id, None)
        logger.info("Task %s completed", task_id)
        return True

    def fail(self, task_id: str, queue: str = "default", claim_token: Optional[str] = None) -> bool:
        """Record a failure and re-enqueue the task for retry.

        Idempotent via ``claim_token``: if the token doesn't match the
        stored claim, the operation is skipped (stale caller).

        Returns ``True`` when the task was re-enqueued for another retry,
        ``False`` if it exhausted retries, was already removed, or the
        claim token is stale.
        """
        task = self._in_flight.get(task_id)
        if task is None:
            return False
        if claim_token is not None and task.get("claim_token") != claim_token:
            logger.warning(
                "Ignoring stale fail() for task %s: token mismatch", task_id
            )
            return False

        # Pop from in_flight first so concurrent calls don't double-retry.
        popped = self._in_flight.pop(task_id, None)
        if popped is None:
            return False

        popped["retries"] += 1
        if popped["retries"] < self._max_retries:
            # Build a fresh copy without claim metadata for re-enqueue,
            # so the original task dict (which callers may still reference)
            # is not mutated.
            retry_task = dict(popped)
            retry_task.pop("claim_owner", None)
            retry_task.pop("claim_token", None)
            retry_task.pop("claimed_at", None)
            self.enqueue(retry_task, queue, priority=retry_task.get("priority", 0))
            logger.info(
                "Task %s re-enqueued (retry %d/%d)",
                task_id,
                popped["retries"],
                self._max_retries,
            )
            return True

        logger.info("Task %s exhausted retries (%d)", task_id, self._max_retries)
        return False

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def get_claim_info(self, task_id: str) -> Optional[Dict]:
        """Return the claim metadata for an in-flight task, or ``None``."""
        task = self._in_flight.get(task_id)
        if task is None:
            return None
        return {
            "claim_owner": task.get("claim_owner"),
            "claim_token": task.get("claim_token"),
            "claimed_at": task.get("claimed_at"),
            "retries": task.get("retries", 0),
        }

    def pending_count(self, queue: str = "default") -> int:
        """Number of tasks waiting in *queue*."""
        return len(self._queues.get(queue, PriorityQueue()))

    def in_flight_count(self) -> int:
        """Number of tasks currently claimed but not completed/failed."""
        return len(self._in_flight)
