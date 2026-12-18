import importlib.util
from datetime import datetime
from pathlib import Path

import pytest

from app.tools import TOOL_CATALOG
from tests.fake_db import FakeCollection


def _load_seed_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "seed_tools.py"
    spec = importlib.util.spec_from_file_location("seed_tools_test_module", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def seed_env(monkeypatch):
    module = _load_seed_module()
    tenants = FakeCollection()
    tools = FakeCollection()
    monkeypatch.setattr(module, "tenants", tenants)
    monkeypatch.setattr(module, "tools", tools)
    monkeypatch.setattr(
        module,
        "TOOL_CATALOG",
        {"lookup_order_status": TOOL_CATALOG["lookup_order_status"]},
    )
    return module, tenants, tools, TOOL_CATALOG["lookup_order_status"]


async def test_seed_tools_requires_existing_tenant(seed_env):
    module, _, tools, _ = seed_env

    with pytest.raises(SystemExit, match="Tenant 'missing' not found"):
        await module.seed_tools("missing")

    assert tools.documents == []


async def test_seed_tools_inserts_missing_entries(seed_env, capsys):
    module, tenants, tools, spec = seed_env
    await tenants.insert_one({"namespace": "acme-ecom"})

    await module.seed_tools("acme-ecom")

    assert len(tools.documents) == 1
    document = tools.documents[0]
    assert document["namespace"] == "acme-ecom"
    assert document["name"] == spec.name
    assert document["description"] == spec.description
    assert document["parameters"] == spec.parameters
    assert document["handler"] == spec.handler_name
    assert document["enabled"] is True
    assert isinstance(document["updated_at"], datetime)
    output = capsys.readouterr().out
    assert "insert  tool 'lookup_order_status'" in output
    assert "inserted=1 skipped=0" in output
    assert "Reload the tenant" in output


async def test_seed_tools_skips_existing_entries_and_preserves_edits(seed_env, capsys):
    module, tenants, tools, _ = seed_env
    await tenants.insert_one({"namespace": "acme-ecom"})
    existing = {
        "namespace": "acme-ecom",
        "name": "lookup_order_status",
        "description": "Custom description",
        "parameters": {"type": "object"},
        "handler": "lookup_order_status",
        "enabled": False,
    }
    await tools.insert_one(existing)

    await module.seed_tools("acme-ecom")

    assert len(tools.documents) == 1
    assert tools.documents[0]["description"] == "Custom description"
    assert tools.documents[0]["enabled"] is False
    output = capsys.readouterr().out
    assert "skip    tool 'lookup_order_status'" in output
    assert "inserted=0 skipped=1" in output
    assert "Reload the tenant" not in output


async def test_seed_tools_is_idempotent(seed_env, capsys):
    module, tenants, tools, _ = seed_env
    await tenants.insert_one({"namespace": "acme-ecom"})

    await module.seed_tools("acme-ecom")
    await module.seed_tools("acme-ecom")

    assert len(tools.documents) == 1
    output = capsys.readouterr().out
    assert "inserted=1 skipped=0" in output
    assert "inserted=0 skipped=1" in output

async def test_seed_tools_main_reads_namespace_and_closes_client(
    seed_env, monkeypatch
):
    module, tenants, tools, _ = seed_env
    await tenants.insert_one({"namespace": "acme-ecom"})
    closed = []

    async def fake_close():
        closed.append(True)

    monkeypatch.setattr(module, "close", fake_close)
    monkeypatch.setattr(
        "sys.argv", ["seed_tools.py", "--namespace", "acme-ecom"]
    )

    await module.main()

    assert len(tools.documents) == 1
    assert closed == [True]

