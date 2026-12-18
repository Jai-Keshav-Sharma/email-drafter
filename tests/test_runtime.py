from types import SimpleNamespace

from app import graph as graph_module
from app.graph import build_runtime
from app.templates import template_from_document
from tests.factories import make_config, make_template_doc


def _wire_builders(monkeypatch):
    calls = {
        "tools": None,
        "agent": None,
        "embedder": None,
        "graph": None,
    }

    def fake_build_tools(entries):
        calls["tools"] = entries
        return ["bound-tool"]

    def fake_make_agent(config, tools):
        calls["agent"] = {"config": config, "tools": tools}
        return "fake-agent"

    def fake_embedder(config):
        calls["embedder"] = config
        return "fake-embedder"

    def fake_build_graph(config, templates, agent, embedder):
        calls["graph"] = {
            "config": config,
            "templates": templates,
            "agent": agent,
            "embedder": embedder,
        }
        return "fake-graph"

    monkeypatch.setattr(graph_module, "build_tools", fake_build_tools)
    monkeypatch.setattr(graph_module, "make_agent", fake_make_agent)
    monkeypatch.setattr(graph_module, "Embedder", fake_embedder)
    monkeypatch.setattr(graph_module, "build_graph", fake_build_graph)
    return calls


def test_build_runtime_wires_tools_agent_and_templates_for_tag_mode(monkeypatch):
    calls = _wire_builders(monkeypatch)
    config = make_config()
    templates = [template_from_document(make_template_doc())]
    entries = [{"name": "lookup_order_status", "enabled": True}]

    runtime = build_runtime(config, templates, entries)

    assert runtime.namespace == "acme-ecom"
    assert runtime.config is config
    assert runtime.templates == templates
    assert runtime.graph == "fake-graph"
    assert calls["tools"] == entries
    assert calls["agent"] == {"config": config, "tools": ["bound-tool"]}
    assert calls["embedder"] is None
    assert calls["graph"]["agent"] == "fake-agent"
    assert calls["graph"]["embedder"] is None
    assert calls["graph"]["templates"] == templates


def test_build_runtime_creates_embedder_for_similarity_template_mode(monkeypatch):
    calls = _wire_builders(monkeypatch)
    config = make_config(
        template_matching={"method": "similarity", "similarity_threshold": 0.7}
    )

    runtime = build_runtime(config, [], [])

    assert runtime.graph == "fake-graph"
    assert calls["embedder"] == config.embedding
    assert calls["graph"]["embedder"] == "fake-embedder"


def test_build_runtime_skips_embedder_for_free_form_mode(monkeypatch):
    calls = _wire_builders(monkeypatch)
    config = make_config(
        mode="free_form",
        template_matching={"method": "similarity", "similarity_threshold": 0.7},
    )

    build_runtime(config, [], [])

    assert calls["embedder"] is None
    assert calls["graph"]["embedder"] is None
