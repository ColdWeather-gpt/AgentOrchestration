"""Tests for the SDK base agent module."""

import pytest
from src.sdk.agent import BaseAgent


class _TestAgent(BaseAgent):
    """Concrete agent for testing the abstract BaseAgent."""

    async def setup(self) -> None:
        pass

    async def handle_task(self, task: dict) -> None:
        pass

    async def cleanup(self) -> None:
        pass


class TestSetMetadata:
    """Tests for BaseAgent.set_metadata validation."""

    def test_valid_string_key(self):
        """A non-empty string key should be accepted."""
        agent = _TestAgent("test-1", "Test Agent")
        agent.set_metadata("my_key", "my_value")
        assert agent.get_metadata("my_key") == "my_value"

    def test_empty_string_key_raises(self):
        """An empty-string key should raise ValueError."""
        agent = _TestAgent("test-2", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata("", "value")

    def test_none_key_raises(self):
        """None as key should raise ValueError."""
        agent = _TestAgent("test-3", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata(None, "value")  # type: ignore[arg-type]

    def test_integer_key_raises(self):
        """An integer key should raise ValueError."""
        agent = _TestAgent("test-4", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata(42, "value")  # type: ignore[arg-type]

    def test_float_key_raises(self):
        """A float key should raise ValueError."""
        agent = _TestAgent("test-5", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata(3.14, "value")  # type: ignore[arg-type]

    def test_boolean_key_raises(self):
        """A boolean key should raise ValueError."""
        agent = _TestAgent("test-6", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata(True, "value")  # type: ignore[arg-type]

    def test_list_key_raises(self):
        """A list key should raise ValueError."""
        agent = _TestAgent("test-7", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata(["key"], "value")  # type: ignore[arg-type]

    def test_dict_key_raises(self):
        """A dict key should raise ValueError."""
        agent = _TestAgent("test-8", "Test Agent")
        with pytest.raises(ValueError, match="non-empty string"):
            agent.set_metadata({"k": "v"}, "value")  # type: ignore[arg-type]

    def test_whitespace_only_key(self):
        """A whitespace-only string key — current validation rejects as
        non-empty string under the 'not key' check; empty string '' is
        falsy.  Accepting whitespace strings is reasonable, but we test
        the boundary."""
        agent = _TestAgent("test-9", "Test Agent")
        agent.set_metadata("   ", "value")
        assert agent.get_metadata("   ") == "value"

    def test_multiple_valid_keys(self):
        """Multiple set_metadata calls with valid keys should all succeed."""
        agent = _TestAgent("test-10", "Test Agent")
        agent.set_metadata("key1", 1)
        agent.set_metadata("key2", "two")
        agent.set_metadata("key3", [3])
        assert agent.get_metadata("key1") == 1
        assert agent.get_metadata("key2") == "two"
        assert agent.get_metadata("key3") == [3]

    def test_overwrite_existing_key(self):
        """Overwriting an existing key should update the value."""
        agent = _TestAgent("test-11", "Test Agent")
        agent.set_metadata("key", "original")
        agent.set_metadata("key", "updated")
        assert agent.get_metadata("key") == "updated"

    def test_error_message_includes_key_repr(self):
        """The ValueError message should include the repr of the invalid key."""
        agent = _TestAgent("test-12", "Test Agent")
        with pytest.raises(ValueError) as exc:
            agent.set_metadata("", "value")
        assert repr("") in str(exc.value)

    def test_error_message_includes_type_name(self):
        """The ValueError message should mention the type of the invalid key."""
        agent = _TestAgent("test-13", "Test Agent")
        with pytest.raises(ValueError) as exc:
            agent.set_metadata(None, "value")
        assert "NoneType" in str(exc.value)
