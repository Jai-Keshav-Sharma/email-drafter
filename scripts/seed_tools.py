import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.db import close, tenants, tools
from app.tools import TOOL_CATALOG


async def seed_tools(namespace: str) -> None:
    tenant = await tenants.find_one({"namespace": namespace}, projection={"_id": 1})
    if tenant is None:
        raise SystemExit(
            f"Tenant {namespace!r} not found. Create it with POST /admin/tenants first."
        )

    inserted = 0
    skipped = 0
    for entry in TOOL_CATALOG.values():
        key = {"namespace": namespace, "name": entry.name}
        existing = await tools.find_one(key, projection={"_id": 1})
        if existing is not None:
            print(f"skip    tool {entry.name!r} handler={entry.handler_name}")
            skipped += 1
            continue

        await tools.insert_one(
            {
                **key,
                "description": entry.description,
                "parameters": entry.parameters,
                "handler": entry.handler_name,
                "enabled": True,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        print(f"insert  tool {entry.name!r} handler={entry.handler_name}")
        inserted += 1

    summary = f"Seeded namespace={namespace!r}: inserted={inserted} skipped={skipped}."
    if inserted:
        summary += " Reload the tenant to apply new tools."
    print(summary)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Insert tool registry entries for tools that do not exist yet."
    )
    parser.add_argument("--namespace", required=True, help="Tenant namespace")
    args = parser.parse_args()

    try:
        await seed_tools(args.namespace)
    finally:
        await close()


if __name__ == "__main__":
    asyncio.run(main())
