import json
from pathlib import Path
from typing import Any

from app.tools.base import tool

SAMPLE_ORDERS_PATH = (
    Path(__file__).resolve().parent.parent.parent / "examples" / "sample_orders.json"
)


@tool(
    name="lookup_order_status",
    description=(
        "Look up the current status of a customer order by order ID. "
        "Use it when the customer asks about an existing order."
    ),
    parameters={
        "type": "object",
        "properties": {
            "order_id": {
                "type": "string",
                "description": "The order ID, for example 1234.",
            }
        },
        "required": ["order_id"],
    },
)
async def lookup_order_status(order_id: str) -> dict[str, Any]:
    """Example tool backed by examples/sample_orders.json."""
    orders = json.loads(SAMPLE_ORDERS_PATH.read_text(encoding="utf-8"))
    order = orders.get(order_id)
    if order is None:
        return {"found": False, "order_id": order_id}
    return {"found": True, "order_id": order_id, **order}
