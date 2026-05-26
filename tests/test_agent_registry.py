import pytest
from src.agent.registry import AgentRegistry, AgentStatus, AgentAuthError


class TestAgentRegistry:
    def setup_method(self):
        self.registry = AgentRegistry()

    def test_register_agent(self):
        agent_id = self.registry.register("test-agent", "worker.processor")
        assert agent_id is not None
        assert self.registry.count() == 1

    def test_get_agent(self):
        agent_id = self.registry.register("test-agent", "worker.processor")
        agent = self.registry.get(agent_id)
        assert agent is not None
        assert agent["name"] == "test-agent"
        assert agent["type"] == "worker.processor"

    def test_get_nonexistent_agent(self):
        agent = self.registry.get("nonexistent-id")
        assert agent is None

    def test_list_agents(self):
        self.registry.register("agent-1", "worker.processor")
        self.registry.register("agent-2", "worker.analyzer")
        self.registry.register("agent-3", "monitor.watcher")
        assert len(self.registry.list()) == 3

    def test_list_agents_by_group(self):
        self.registry.register("agent-1", "worker.processor")
        self.registry.register("agent-2", "monitor.watcher")
        workers = self.registry.list(group="worker")
        assert len(workers) == 1

    def test_update_status(self):
        agent_id = self.registry.register("test-agent", "worker.processor")
        assert self.registry.update_status(agent_id, AgentStatus.RUNNING)
        agent = self.registry.get(agent_id)
        assert agent["status"] == "running"

    def test_delete_agent(self):
        agent_id = self.registry.register("test-agent", "worker.processor")
        assert self.registry.delete(agent_id)
        assert self.registry.count() == 0

    def test_delete_nonexistent_agent(self):
        assert not self.registry.delete("nonexistent-id")


class TestAuthorizationCacheRecheck:
    """Coverage for bounty #4540: recheck authorization on cached resolution."""

    def setup_method(self):
        self.registry = AgentRegistry()

    # ── Auth cache: recheck after invalidation ──────────────────────────

    def test_auth_cache_is_fresh_on_first_get(self):
        """After register, get() should populate the auth cache with fresh ops."""
        aid = self.registry.register("a1", "worker.processor")
        ops = self.registry._recheck_authorization(self.registry._agents[aid])
        assert "read" in ops
        assert "update" in ops
        assert "delete" in ops

    def test_auth_cache_invalidated_on_status_change(self):
        """Changing status bumps auth_version, so subsequent get() re-evaluates."""
        aid = self.registry.register("a1", "worker.processor")
        # Cache the initial ops
        ops_before = self.registry._recheck_authorization(self.registry._agents[aid])
        assert "execute" not in ops_before  # PENDING cannot execute

        self.registry.update_status(aid, AgentStatus.RUNNING)
        # After status change, cache should be stale and re-evaluated on next access
        ops_after = self.registry._recheck_authorization(self.registry._agents[aid])
        assert "execute" in ops_after  # RUNNING can execute

    def test_get_triggers_recheck_after_status_change(self):
        """Calling get() after a status change returns fresh auth without stale cache."""
        aid = self.registry.register("a1", "worker.processor")
        # First get populates cache
        self.registry.get(aid)
        # Change status
        self.registry.update_status(aid, AgentStatus.RUNNING)
        # Second get should see updated state (and recheck)
        agent = self.registry.get(aid)
        assert agent["status"] == "running"
        assert self.registry.check_authorized(aid, "execute") is True

    def test_auth_cache_invalidated_on_config_change(self):
        """Config changes also bump auth_version and invalidate cache."""
        aid = self.registry.register("a1", "worker.processor")
        version_before = self.registry._auth_version
        self.registry.update_config(aid, {"key": "value"})
        assert self.registry._auth_version > version_before
        # Cache entry should be gone
        assert aid not in self.registry._auth_cache

    # ── Permission transitions ──────────────────────────────────────────

    def test_pending_to_running_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        assert self.registry.update_status(aid, AgentStatus.RUNNING) is True

    def test_pending_to_failed_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        assert self.registry.update_status(aid, AgentStatus.FAILED) is True

    def test_pending_to_stopped_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        assert self.registry.update_status(aid, AgentStatus.STOPPED) is True

    def test_running_to_paused_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        assert self.registry.update_status(aid, AgentStatus.PAUSED) is True

    def test_running_to_terminated_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        assert self.registry.update_status(aid, AgentStatus.TERMINATED) is True

    def test_pending_to_terminated_denied(self):
        """PENDING -> TERMINATED is not a valid transition."""
        aid = self.registry.register("a1", "worker.processor")
        with pytest.raises(AgentAuthError):
            self.registry.update_status(aid, AgentStatus.TERMINATED)

    def test_terminated_has_no_transitions(self):
        """TERMINATED is a sink state — no transitions out."""
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        self.registry.update_status(aid, AgentStatus.TERMINATED)
        for target in AgentStatus:
            with pytest.raises(AgentAuthError):
                self.registry.update_status(aid, target)

    def test_failed_to_terminated_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.FAILED)
        assert self.registry.update_status(aid, AgentStatus.TERMINATED) is True

    def test_failed_to_running_denied(self):
        """FAILED -> RUNNING is not a direct transition (must go through PENDING)."""
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.FAILED)
        with pytest.raises(AgentAuthError):
            self.registry.update_status(aid, AgentStatus.RUNNING)

    def test_failed_to_pending_allowed(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.FAILED)
        assert self.registry.update_status(aid, AgentStatus.PENDING) is True

    # ── check_authorized ────────────────────────────────────────────────

    def test_check_authorized_read(self):
        aid = self.registry.register("a1", "worker.processor")
        assert self.registry.check_authorized(aid, "read") is True

    def test_check_authorized_execute_on_pending(self):
        aid = self.registry.register("a1", "worker.processor")
        assert self.registry.check_authorized(aid, "execute") is False

    def test_check_authorized_execute_on_running(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        assert self.registry.check_authorized(aid, "execute") is True

    def test_check_authorized_execute_on_terminated(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        self.registry.update_status(aid, AgentStatus.TERMINATED)
        assert self.registry.check_authorized(aid, "execute") is False

    def test_check_authorized_nonexistent(self):
        assert self.registry.check_authorized("no-such-id", "read") is False

    def test_check_authorized_update_on_terminated(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        self.registry.update_status(aid, AgentStatus.TERMINATED)
        assert self.registry.check_authorized(aid, "update") is False

    def test_check_authorized_delete_on_terminated(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        self.registry.update_status(aid, AgentStatus.TERMINATED)
        assert self.registry.check_authorized(aid, "delete") is False

    # ── Regression: stale cache does not survive resolution ─────────────

    def test_stale_cache_rechecked_on_list(self):
        """list() should trigger recheck for every returned agent."""
        aid = self.registry.register("a1", "worker.processor")
        # Prime cache via get()
        self.registry.get(aid)
        # Change status behind the scenes
        self.registry.update_status(aid, AgentStatus.RUNNING)
        # list() should re-evaluate
        agents = self.registry.list()
        assert len(agents) == 1
        assert agents[0]["status"] == "running"

    def test_multiple_agents_cache_independence(self):
        """Cache entries for different agents should not interfere."""
        a1 = self.registry.register("a1", "worker.processor")
        a2 = self.registry.register("a2", "monitor.watcher")
        self.registry.get(a1)
        self.registry.get(a2)
        # Change only a1
        self.registry.update_status(a1, AgentStatus.RUNNING)
        # a1's cache should be invalidated
        assert a1 not in self.registry._auth_cache
        # a2's cache should still be intact
        assert a2 in self.registry._auth_cache

    def test_cache_version_tracking(self):
        """Auth cache version tracks registry auth_version."""
        aid = self.registry.register("a1", "worker.processor")
        self.registry.get(aid)
        assert self.registry._auth_cache_version[aid] == self.registry._auth_version
        # Bump version by changing status
        self.registry.update_status(aid, AgentStatus.RUNNING)
        # Cache entry removed
        assert aid not in self.registry._auth_cache_version
        # Re-accessing restores it with new version
        self.registry.get(aid)
        assert self.registry._auth_cache_version[aid] == self.registry._auth_version

    # ── Edge cases ──────────────────────────────────────────────────────

    def test_delete_clears_auth_entirely(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.get(aid)
        self.registry.delete(aid)
        assert aid not in self.registry._auth_cache
        assert self.registry.get(aid) is None

    def test_update_config_maintains_status_auth(self):
        aid = self.registry.register("a1", "worker.processor")
        self.registry.update_status(aid, AgentStatus.RUNNING)
        self.registry.update_config(aid, {"timeout": 30})
        # After config change, auth cache was invalidated, but recheck
        # should still see RUNNING status
        assert self.registry.check_authorized(aid, "execute") is True
        assert self.registry.get(aid)["status"] == "running"
