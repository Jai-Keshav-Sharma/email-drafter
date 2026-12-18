import asyncio

import pytest
from langchain_core.tools import BaseTool

from app.tools import TOOL_CATALOG
from app.tools import runtime as runtime_module
from app.tools.runtime import build_tools, start_recording, stop_recording


def _entry(name: str = "lookup_order_status", handler: str = "lookup_order_status") -> dict:
    registered = TOOL_CATALOG.get(name, TOOL_CATALOG["lookup_order_status"])
    return {
        "namespace": "acme-ecom",
        "name": name,
        "description": registered.description,
        "parameters": registered.parameters,
        "handler": handler,
        "enabled": True,
    }


async def test_example_tool_returns_order_and_records_call():
    calls: list[dict] = []
    token = start_recording(calls)
    try:
        tools = build_tools([_entry()])
        assert isinstance(tools[0], BaseTool)
        result = await tools[0].ainvoke({"order_id": "1234"})
    finally:
        stop_recording(token)

    assert result["found"] is True
    assert result["status"] == "shipped"
    assert calls[0]["tool"] == "lookup_order_status"
    assert calls[0]["arguments"] == {"order_id": "1234"}
    assert calls[0]["error"] is None
    assert calls[0]["result"] == result


async def test_unknown_order_returns_not_found():
    tools = build_tools([_entry()])
    result = await tools[0].ainvoke({"order_id": "9999"})
    assert result == {"found": False, "order_id": "9999"}


def test_unknown_handler_is_rejected():
    with pytest.raises(ValueError, match="unknown handler"):
        build_tools([_entry(handler="missing_handler")])


async def test_tool_exception_is_recorded_and_reraised(monkeypatch):
    async def failing_handler(order_id: str):
        await asyncio.sleep(0)
        raise RuntimeError(f"lookup failed for {order_id}")

    monkeypatch.setattr(runtime_module, "get_handler", lambda name: failing_handler)
    calls: list[dict] = []
    tools = build_tools([_entry(name="failing_tool")])

    token = start_recording(calls)
    try:
        with pytest.raises(RuntimeError, match="lookup failed for 1234"):
            await tools[0].ainvoke({"order_id": "1234"})
    finally:
        stop_recording(token)

    assert len(calls) == 1
    assert calls[0]["tool"] == "failing_tool"
    assert calls[0]["arguments"] == {"order_id": "1234"}
    assert calls[0]["result"] is None
    assert calls[0]["error"] == "RuntimeError: lookup failed for 1234"
    assert calls[0]["duration_ms"] is not None


async def test_tool_works_and_is_not_recorded_without_active_recording():
    tools = build_tools([_entry()])
    result = await tools[0].ainvoke({"order_id": "1234"})
    assert result["found"] is True

    discarded: list[dict] = []
    token = start_recording(discarded)
    stop_recording(token)
    result = await tools[0].ainvoke({"order_id": "1234"})
    assert result["found"] is True
    assert discarded == []


async def test_concurrent_requests_record_tool_calls_in_isolation(monkeypatch):
    async def slow_handler(order_id: str):
        await asyncio.sleep(0.01)
        return {"found": True, "order_id": order_id}

    monkeypatch.setattr(runtime_module, "get_handler", lambda name: slow_handler)

    async def run_request(order_id: str) -> tuple[list[dict], dict]:
        calls: list[dict] = []
        token = start_recording(calls)
        try:
            tools = build_tools([_entry(name="slow_tool")])
            result = await tools[0].ainvoke({"order_id": order_id})
        finally:
            stop_recording(token)
        return calls, result

    (calls_a, result_a), (calls_b, result_b) = await asyncio.gather(
        run_request("AAA"), run_request("BBB")
    )

    assert result_a["order_id"] == "AAA"
    assert result_b["order_id"] == "BBB"
    assert [call["arguments"]["order_id"] for call in calls_a] == ["AAA"]
    assert [call["arguments"]["order_id"] for call in calls_b] == ["BBB"]
    assert calls_a[0]["result"] == {"found": True, "order_id": "AAA"}
    assert calls_b[0]["result"] == {"found": True, "order_id": "BBB"}

def test_duplicate_tool_registration_is_rejected():
    from app.tools.base import tool

    name = "temporary_duplicate_tool"

    @tool(
        name=name,
        description="First registration.",
        parameters={"type": "object", "properties": {}},
    )
    async def first_registration():
        return "ok"

    try:
        with pytest.raises(ValueError, match="already registered"):

            @tool(
                name=name,
                description="Second registration.",
                parameters={"type": "object", "properties": {}},
            )
            async def second_registration():
                return "duplicate"
    finally:
        TOOL_CATALOG.pop(name, None)

