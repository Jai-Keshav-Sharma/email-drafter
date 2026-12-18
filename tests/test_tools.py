import pytest
from langchain_core.tools import BaseTool

from app.tools import TOOL_CATALOG
from app.tools.runtime import build_tools, start_recording, stop_recording


def _entry(name: str = "lookup_order_status", handler: str = "lookup_order_status") -> dict:
    registered = TOOL_CATALOG[name]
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
