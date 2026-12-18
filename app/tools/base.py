from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

ToolHandler = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class RegisteredTool:
    """A code-defined tool: runtime handler plus registry metadata."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    @property
    def handler_name(self) -> str:
        return self.handler.__name__


TOOL_CATALOG: dict[str, RegisteredTool] = {}


def tool(
    *,
    name: str,
    description: str,
    parameters: dict[str, Any],
):
    """Register an async tool handler in the code catalog."""

    def register(handler: ToolHandler) -> ToolHandler:
        if name in TOOL_CATALOG:
            raise ValueError(f"Tool {name!r} is already registered")
        TOOL_CATALOG[name] = RegisteredTool(
            name=name,
            description=description,
            parameters=parameters,
            handler=handler,
        )
        return handler

    return register


def get_handler(handler_name: str) -> ToolHandler | None:
    for registered in TOOL_CATALOG.values():
        if registered.handler_name == handler_name:
            return registered.handler
    return None
