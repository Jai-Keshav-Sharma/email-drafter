from types import SimpleNamespace

from app import db


class RecordingCollection:
    def __init__(self):
        self.indexes: list[tuple] = []
        self.inserted: list[dict] = []

    async def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))
        return "index-created"

    async def insert_one(self, document: dict):
        self.inserted.append(document)
        return SimpleNamespace(inserted_id="id")


async def test_ensure_indexes_creates_unique_and_query_indexes(monkeypatch):
    tenants = RecordingCollection()
    templates = RecordingCollection()
    tools = RecordingCollection()
    runs = RecordingCollection()
    monkeypatch.setattr(db, "tenants", tenants)
    monkeypatch.setattr(db, "templates", templates)
    monkeypatch.setattr(db, "tools", tools)
    monkeypatch.setattr(db, "runs", runs)

    await db.ensure_indexes()

    assert tenants.indexes == [("namespace", {"unique": True})]
    assert templates.indexes == [
        ([("namespace", 1), ("template_id", 1)], {"unique": True})
    ]
    assert tools.indexes == [
        ([("namespace", 1), ("name", 1)], {"unique": True})
    ]
    assert runs.indexes == [
        ("run_id", {"unique": True}),
        ([("namespace", 1), ("created_at", -1)], {}),
        ([("namespace", 1), ("message_id", 1)], {}),
    ]


async def test_save_run_inserts_document(monkeypatch):
    runs = RecordingCollection()
    monkeypatch.setattr(db, "runs", runs)
    document = {"run_id": "run-1", "namespace": "acme-ecom"}

    await db.save_run(document)

    assert runs.inserted == [document]


async def test_close_closes_mongo_client(monkeypatch):
    closed = []

    class FakeClient:
        async def close(self):
            closed.append(True)

    monkeypatch.setattr(db, "client", FakeClient())

    await db.close()

    assert closed == [True]
