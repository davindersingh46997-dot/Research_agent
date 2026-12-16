from collections.abc import Sequence
from typing import Protocol

from backend.rag.types import VectorPoint


class VectorStore(Protocol):
    def ensure_collection(self) -> None: ...

    def upsert(self, points: Sequence[VectorPoint]) -> None: ...

    def search_text(
        self,
        vector: Sequence[float],
        *,
        limit: int,
    ) -> list[object]: ...

    def search_image(
        self,
        vector: Sequence[float],
        *,
        limit: int,
    ) -> list[object]: ...

    def delete_document(self, document_id: str) -> None: ...
