"""Agent Registry — Manages agent lifecycle and metadata."""

import json
import time
import uuid
from enum import Enum
from typing import Any, Dict, List, Optional, Set


class AgentStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    FAILED = "failed"
    TERMINATED = "terminated"


class AgentAuthError(Exception):
    """Raised when an authorization check fails during agent resolution."""
    pass


class AgentRegistry:
    def __init__(self, storage_backend: str = "memory"):
        self.storage_backend = storage_backend
        self._agents: Dict[str, Dict[str, Any]] = {}
        self._index: Dict[str, List[str]] = {}
        # Authorization cache: agent_id -> set of allowed operations
        # Cached at resolution time; invalidated on any state/meta change.
        self._auth_cache: Dict[str, Set[str]] = {}
        # Monotonic version counter bumped on every mutation that affects permissions.
        self._auth_version: int = 0
        # Maps each agent to the auth_version at which its cache entry was written.
        self._auth_cache_version: Dict[str, int] = {}

    # ── permission helpers ──────────────────────────────────────────────

    _ALLOWED_TRANSITIONS: Dict[AgentStatus, Set[AgentStatus]] = {
        AgentStatus.PENDING: {AgentStatus.RUNNING, AgentStatus.STOPPED, AgentStatus.FAILED},
        AgentStatus.RUNNING: {AgentStatus.PAUSED, AgentStatus.STOPPED, AgentStatus.FAILED, AgentStatus.TERMINATED},
        AgentStatus.PAUSED: {AgentStatus.RUNNING, AgentStatus.STOPPED, AgentStatus.TERMINATED},
        AgentStatus.STOPPED: {AgentStatus.PENDING, AgentStatus.RUNNING},
        AgentStatus.FAILED: {AgentStatus.PENDING, AgentStatus.TERMINATED},
        AgentStatus.TERMINATED: set(),
    }

    def _authorized_operations(self, agent: Dict[str, Any]) -> Set[str]:
        """Determine which operations are allowed for an agent given its current state."""
        ops: Set[str] = {"read", "list"}
        status = AgentStatus(agent["status"])
        # Agents in a terminal or failed state cannot be transitioned
        if status in (AgentStatus.TERMINATED, AgentStatus.FAILED):
            ops.discard("update")
            ops.discard("delete")
        else:
            ops.add("update")
            ops.add("delete")
        # Only running/paused agents can execute tasks
        if status in (AgentStatus.RUNNING, AgentStatus.PAUSED):
            ops.add("execute")
        return ops

    def _invalidate_auth_cache(self, agent_id: Optional[str] = None) -> None:
        """Bump auth version and optionally clear a single cache entry."""
        self._auth_version += 1
        if agent_id:
            self._auth_cache.pop(agent_id, None)
            self._auth_cache_version.pop(agent_id, None)

    def _recheck_authorization(self, agent: Dict[str, Any]) -> Set[str]:
        """Resolve (or re-resolve) the authorized operations for an agent.

        Returns the cached ops if the cache is fresh, otherwise re-evaluates
        and stores the result.  This is the "recheck on cached resolution"
        entry point: if the auth version has moved since the cache was written
        the entry is discarded and recomputed.
        """
        agent_id = agent["id"]
        cached_version = self._auth_cache_version.get(agent_id)
        if cached_version == self._auth_version and agent_id in self._auth_cache:
            return self._auth_cache[agent_id]

        ops = self._authorized_operations(agent)
        self._auth_cache[agent_id] = ops
        self._auth_cache_version[agent_id] = self._auth_version
        return ops

    # ── public API ──────────────────────────────────────────────────────

    def register(self, name: str, agent_type: str, config: Optional[Dict] = None) -> str:
        agent_id = str(uuid.uuid4())
        timestamp = time.time()
        self._agents[agent_id] = {
            "id": agent_id,
            "name": name,
            "type": agent_type,
            "status": AgentStatus.PENDING.value,
            "config": config or {},
            "created_at": timestamp,
            "updated_at": timestamp,
            "version": "1.0.0",
            "metrics": {"tasks_completed": 0, "errors": 0, "uptime": 0},
        }
        group = agent_type.split(".")[0]
        if group not in self._index:
            self._index[group] = []
        self._index[group].append(agent_id)
        # Registration resets auth for this agent — new entity, fresh cache.
        self._invalidate_auth_cache(agent_id)
        return agent_id

    def get(self, agent_id: str) -> Optional[Dict[str, Any]]:
        agent = self._agents.get(agent_id)
        if agent is None:
            return None
        # Recheck authorization on every resolution.
        self._recheck_authorization(agent)
        return agent

    def list(self, status: Optional[AgentStatus] = None, group: Optional[str] = None) -> List[Dict[str, Any]]:
        agents = list(self._agents.values())
        if status:
            agents = [a for a in agents if a["status"] == status.value]
        if group:
            agent_ids = self._index.get(group, [])
            agents = [a for a in agents if a["id"] in agent_ids]
        # Warm auth cache for every agent returned.
        for a in agents:
            self._recheck_authorization(a)
        return agents

    def update_status(self, agent_id: str, status: AgentStatus) -> bool:
        if agent_id not in self._agents:
            return False
        agent = self._agents[agent_id]
        current = AgentStatus(agent["status"])
        allowed = self._ALLOWED_TRANSITIONS.get(current, set())
        if status not in allowed:
            raise AgentAuthError(
                f"Transition from {current.value} to {status.value} is not allowed "
                f"for agent {agent_id}. Allowed: {[s.value for s in allowed]}"
            )
        agent["status"] = status.value
        agent["updated_at"] = time.time()
        # Permission-relevant state changed — invalidate cache.
        self._invalidate_auth_cache(agent_id)
        return True

    def update_config(self, agent_id: str, config: Dict[str, Any]) -> bool:
        """Update agent configuration — triggers auth cache invalidation."""
        if agent_id not in self._agents:
            return False
        self._agents[agent_id]["config"] = config
        self._agents[agent_id]["updated_at"] = time.time()
        self._invalidate_auth_cache(agent_id)
        return True

    def delete(self, agent_id: str) -> bool:
        if agent_id not in self._agents:
            return False
        agent = self._agents.pop(agent_id)
        group = agent["type"].split(".")[0]
        if group in self._index and agent_id in self._index[group]:
            self._index[group].remove(agent_id)
        self._invalidate_auth_cache(agent_id)
        return True

    def count(self) -> int:
        return len(self._agents)

    # ── authorization introspection ─────────────────────────────────────

    def check_authorized(self, agent_id: str, operation: str) -> bool:
        """Check whether *operation* is currently allowed for *agent_id*.

        This performs a fresh permission check — it does *not* rely on the
        cache alone — ensuring that callers always see the live policy state.
        """
        agent = self._agents.get(agent_id)
        if agent is None:
            return False
        ops = self._recheck_authorization(agent)
        return operation in ops
