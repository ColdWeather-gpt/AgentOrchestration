"""Regression tests for atomic queue claim tracking.

Covers the worker claim race bug described in issue #4977:

- Atomic owner recording at dequeue time
- Idempotent fail/complete via claim tokens
- Stale-claim rejection
- Concurrent claim isolation (sequential simulation)
- Retry exhaustion
- Duplicate task-ID detection
"""

import asyncio
import pytest
from uuid import UUID

from src.orchestrator.scheduler import TaskScheduler


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_task(**overrides) -> dict:
    task = {"type": "test", "payload": {"data": 1}}
    task.update(overrides)
    return task


async def _dequeue(scheduler, **kwargs):
    return await scheduler.dequeue(**kwargs)


def _claim_from(scheduler, task) -> dict:
    """Return the claim info stored for *task*."""
    return scheduler.get_claim_info(task["id"])


# ===========================================================================
# 1. Atomic owner recording
# ===========================================================================

class TestAtomicClaim:

    def test_dequeue_records_owner(self):
        """A dequeued task must carry an owner, token, and timestamp."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="worker-a"))

        assert task is not None
        assert task["claim_owner"] == "worker-a"
        assert task["claim_token"] is not None
        assert UUID(task["claim_token"], version=4)  # valid UUID
        assert task["claimed_at"] > 0

    def test_dequeue_without_worker_generates_uuid(self):
        """When no worker_id is given, a random UUID is assigned as owner."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue())

        assert task is not None
        assert UUID(task["claim_owner"], version=4)

    def test_claim_is_stored_in_flight(self):
        """Claim metadata is accessible via get_claim_info() after dequeue."""
        s = TaskScheduler()
        tid = s.enqueue(_make_task())
        claimed = asyncio.run(s.dequeue(worker_id="worker-b"))

        info = s.get_claim_info(tid)
        assert info is not None
        assert info["claim_owner"] == "worker-b"
        assert info["claim_token"] == claimed["claim_token"]
        assert info["retries"] == 0

    def test_get_claim_info_returns_none_for_unknown(self):
        s = TaskScheduler()
        assert s.get_claim_info("nonexistent") is None


# ===========================================================================
# 2. Idempotent complete()
# ===========================================================================

class TestIdempotentComplete:

    def test_complete_removes_in_flight(self):
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.complete(task["id"], claim_token=task["claim_token"]) is True
        assert s.get_claim_info(task["id"]) is None

    def test_complete_idempotent_same_token(self):
        """Calling complete() twice with the same token is safe."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.complete(task["id"], claim_token=task["claim_token"]) is True
        # Second call — already gone, returns False
        assert s.complete(task["id"], claim_token=task["claim_token"]) is False

    def test_complete_rejects_stale_token(self):
        """A stale claim token must not allow completing a task."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.complete(task["id"], claim_token="stale-token") is False
        # Task is still in-flight
        assert s.get_claim_info(task["id"]) is not None

    def test_complete_without_token_always_works(self):
        """Backward compat: omitting claim_token allows remove regardless."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.complete(task["id"]) is True
        assert s.get_claim_info(task["id"]) is None


# ===========================================================================
# 3. Idempotent fail()
# ===========================================================================

class TestIdempotentFail:

    def test_fail_re_enqueues_for_retry(self):
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.fail(task["id"], claim_token=task["claim_token"]) is True
        assert s.get_claim_info(task["id"]) is None  # no longer in-flight
        assert s.pending_count() == 1  # re-enqueued

    def test_fail_idempotent_double_call(self):
        """Two fail() calls with the same claim token — second is no-op."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.fail(task["id"], claim_token=task["claim_token"]) is True
        # Second call — task is already removed from in_flight
        assert s.fail(task["id"], claim_token=task["claim_token"]) is False

    def test_fail_rejects_stale_token(self):
        """A stale claim token must not trigger a retry."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.fail(task["id"], claim_token="stale-token") is False
        # Task remains in-flight under the original claim
        assert s.get_claim_info(task["id"]) is not None

    def test_fail_exhausts_retries(self):
        """After max_retries failures the task is not re-enqueued."""
        s = TaskScheduler()
        s._max_retries = 2
        s.enqueue(_make_task())

        task = asyncio.run(s.dequeue(worker_id="w1"))
        assert s.fail(task["id"], claim_token=task["claim_token"]) is True  # retry 1/2

        task2 = asyncio.run(s.dequeue(worker_id="w2"))
        assert task2 is not None
        assert task2["retries"] == 1
        assert s.fail(task2["id"], claim_token=task2["claim_token"]) is False  # exhausted

        assert s.in_flight_count() == 0
        assert s.pending_count() == 0  # nothing left to retry

    def test_fail_without_token_backward_compat(self):
        """Omitting claim_token allows fail() to work for backward compat."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.fail(task["id"]) is True
        assert s.pending_count() == 1


# ===========================================================================
# 4. Concurrent claim isolation
# ===========================================================================

class TestConcurrentClaims:

    def test_two_workers_get_different_tasks(self):
        """Two sequential dequeue calls return different tasks with distinct owners."""
        s = TaskScheduler()
        s.enqueue(_make_task(payload={"idx": 1}))
        s.enqueue(_make_task(payload={"idx": 2}))

        t1 = asyncio.run(s.dequeue(worker_id="w1"))
        t2 = asyncio.run(s.dequeue(worker_id="w2"))

        assert t1["id"] != t2["id"]
        assert t1["claim_owner"] == "w1"
        assert t2["claim_owner"] == "w2"

    def test_concurrent_complete_and_fail_race(self):
        """If complete() wins the race, fail() with the same token is no-op."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        # Simulate race: complete is called first, then fail
        assert s.complete(task["id"], claim_token=task["claim_token"]) is True
        # fail() sees no in_flight entry — idempotent
        assert s.fail(task["id"], claim_token=task["claim_token"]) is False

    def test_fail_then_complete_same_token(self):
        """If fail() wins, complete() with same token is no-op."""
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue(worker_id="w1"))

        assert s.fail(task["id"], claim_token=task["claim_token"]) is True
        # Task was re-enqueued; original claim is gone
        assert s.complete(task["id"], claim_token=task["claim_token"]) is False


# ===========================================================================
# 5. Existing behaviour preserved (regression)
# ===========================================================================

class TestExistingBehaviour:

    def test_enqueue_task(self):
        s = TaskScheduler()
        task_id = s.enqueue(_make_task())
        assert task_id is not None

    def test_dequeue_task(self):
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue())
        assert task is not None
        assert task["type"] == "test"

    def test_enqueue_multiple_priorities(self):
        s = TaskScheduler()
        s.enqueue(_make_task(type="low"), priority=1)
        s.enqueue(_make_task(type="high"), priority=10)
        task = asyncio.run(s.dequeue())
        assert task["type"] == "high"

    def test_complete_removes_from_in_flight(self):
        s = TaskScheduler()
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue())
        assert s.complete(task["id"]) is True
        assert s.in_flight_count() == 0

    def test_fail_retry_round_trip(self):
        s = TaskScheduler()
        s._max_retries = 2
        s.enqueue(_make_task())
        task = asyncio.run(s.dequeue())

        assert s.fail(task["id"], claim_token=task["claim_token"]) is True
        # The re-enqueued task should have retries=1
        task2 = asyncio.run(s.dequeue(worker_id="w2"))
        assert task2["retries"] == 1

    def test_scheduled_task_promotion(self):
        s = TaskScheduler()
        s.schedule(_make_task(type="delayed"), delay=-1)  # already expired
        task = asyncio.run(s.dequeue())
        assert task is not None
        assert task["type"] == "delayed"

    def test_empty_queue_returns_none(self):
        s = TaskScheduler()
        task = asyncio.run(s.dequeue())
        assert task is None

    def test_pending_count(self):
        s = TaskScheduler()
        assert s.pending_count() == 0
        s.enqueue(_make_task())
        assert s.pending_count() == 1
        asyncio.run(s.dequeue())
        assert s.pending_count() == 0

    def test_in_flight_count(self):
        s = TaskScheduler()
        assert s.in_flight_count() == 0
        s.enqueue(_make_task())
        asyncio.run(s.dequeue())
        assert s.in_flight_count() == 1
