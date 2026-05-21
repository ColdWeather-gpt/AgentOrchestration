"""Tests for SDK decorators — event handler validation."""

import pytest
from src.sdk.decorators import on_event


class TestOnEventDecorator:
    def test_valid_event_type(self):
        """A non-empty event type should register the handler."""
        @on_event("user.created")
        async def handler():
            return "ok"

        assert handler.__event_handler__ == "user.created"

    def test_empty_string_raises_value_error(self):
        """An empty event_type should raise ValueError at decoration time."""
        with pytest.raises(ValueError, match="event_type must be a non-empty string"):
            @on_event("")
            async def handler():
                pass

    def test_whitespace_only_raises_value_error(self):
        """A whitespace-only event_type should raise ValueError at decoration time."""
        with pytest.raises(ValueError, match="event_type must be a non-empty string"):
            @on_event("   ")
            async def handler():
                pass

    def test_none_event_type_raises_value_error(self):
        """A None event_type should raise ValueError at decoration time."""
        with pytest.raises(ValueError, match="event_type must be a non-empty string"):
            @on_event(None)  # type: ignore
            async def handler():
                pass

    def test_handler_executes_correctly(self):
        """The decorated handler should still work as expected."""
        @on_event("message.received")
        async def handler(msg: str):
            return f"Processed: {msg}"

        import asyncio
        result = asyncio.run(handler("hello"))
        assert result == "Processed: hello"

    def test_event_type_preserved_after_call(self):
        """event_type metadata should persist after the handler is called."""
        @on_event("order.placed")
        async def handler():
            return "done"

        import asyncio
        asyncio.run(handler())
        assert handler.__event_handler__ == "order.placed"
