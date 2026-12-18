from copy import deepcopy
from dataclasses import dataclass


@dataclass
class FakeResult:
    matched_count: int = 0
    modified_count: int = 0
    deleted_count: int = 0


class FakeCursor:
    def __init__(self, documents: list[dict]):
        self._documents = documents

    def sort(self, keys, direction: int = 1):
        if isinstance(keys, str):
            keys = [(keys, direction)]
        self._documents.sort(
            key=lambda document: tuple(document.get(key) for key, _ in keys)
        )
        return self

    def __aiter__(self):
        self._iterator = iter(self._documents)
        return self

    async def __anext__(self):
        try:
            return next(self._iterator)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class FakeCollection:
    """Small in-memory stand-in for the async PyMongo operations used here."""

    def __init__(self):
        self.documents: list[dict] = []
        self._counter = 0

    def _next_id(self) -> str:
        self._counter += 1
        return f"id-{self._counter}"

    @staticmethod
    def _matches(document: dict, query: dict) -> bool:
        return all(document.get(key) == value for key, value in query.items())

    @staticmethod
    def _apply_update(document: dict, update: dict) -> None:
        for key, value in update.get("$set", {}).items():
            document[key] = deepcopy(value)
        for key, value in update.get("$inc", {}).items():
            document[key] = document.get(key, 0) + value

    async def find_one(self, query: dict, projection: dict | None = None) -> dict | None:
        for document in self.documents:
            if self._matches(document, query):
                return deepcopy(document)
        return None

    def find(self, query: dict) -> FakeCursor:
        return FakeCursor(
            [
                deepcopy(document)
                for document in self.documents
                if self._matches(document, query)
            ]
        )

    async def create_index(self, keys, **kwargs) -> str:
        return "index"

    async def insert_many(self, documents: list[dict]) -> FakeResult:
        for document in documents:
            new_document = deepcopy(document)
            new_document.setdefault("_id", self._next_id())
            self.documents.append(new_document)
        return FakeResult()

    async def insert_one(self, document: dict) -> FakeResult:
        new_document = deepcopy(document)
        new_document.setdefault("_id", self._next_id())
        self.documents.append(new_document)
        return FakeResult()

    async def update_one(
        self, query: dict, update: dict, upsert: bool = False
    ) -> FakeResult:
        for document in self.documents:
            if self._matches(document, query):
                self._apply_update(document, update)
                return FakeResult(matched_count=1, modified_count=1)

        if not upsert:
            return FakeResult()

        new_document: dict = {
            key: deepcopy(value)
            for key, value in query.items()
            if not key.startswith("$")
        }
        for key, value in update.get("$setOnInsert", {}).items():
            new_document[key] = deepcopy(value)
        self._apply_update(new_document, update)
        new_document.setdefault("_id", self._next_id())
        self.documents.append(new_document)
        return FakeResult(modified_count=1)

    async def delete_one(self, query: dict) -> FakeResult:
        for index, document in enumerate(self.documents):
            if self._matches(document, query):
                self.documents.pop(index)
                return FakeResult(deleted_count=1)
        return FakeResult()

    async def delete_many(self, query: dict) -> FakeResult:
        kept = [
            document
            for document in self.documents
            if not self._matches(document, query)
        ]
        deleted = len(self.documents) - len(kept)
        self.documents = kept
        return FakeResult(deleted_count=deleted)
