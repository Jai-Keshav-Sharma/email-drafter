import time
from contextvars import ContextVar, Token
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from app.tools import get_handler

_tool_calls: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "draft_tool_calls", default=None
)


def start_recording(calls: list[dict[str, Any]]) -> Token:
    """Start collecting tool calls for the current async task."""
    return _tool_calls.set(calls)


def stop_recording(token: Token) -> None:
    _tool_calls.reset(token)


def _make_tool(entry: dict[str, Any]) -> BaseTool:
    name = entry["name"]
    handler_name = entry["handler"]
    handler = get_handler(handler_name)
    if handler is None:
        raise ValueError(
            f"Tool {name!r} references unknown handler {handler_name!r}"
        )

    async def call(**kwargs: Any) -> Any:
        calls = _tool_calls.get()
        record: dict[str, Any] | None = None
        if calls is not None:
            record = {
                "tool": name,
                "arguments": kwargs,
                "result": None,
                "error": None,
                "duration_ms": None,
            }
            calls.append(record)

        started = time.perf_counter()
        try:
            result = await handler(**kwargs)
        except Exception as exc:
            if record is not None:
                record["error"] = f"{type(exc).__name__}: {exc}"
                record["duration_ms"] = round(
                    (time.perf_counter() - started) * 1000, 1
                )
            raise
        if record is not None:
            record["result"] = result
            record["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result

    return StructuredTool.from_function(
        coroutine=call,
        name=name,
        description=entry["description"],
        args_schema=entry["parameters"],
    )


def build_tools(entries: list[dict[str, Any]]) -> list[BaseTool]:
    """Resolve enabled registry documents to runnable tools."""
    return [_make_tool(entry) for entry in entries]
