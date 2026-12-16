from backend.rag.embeddings.base import ImageEmbedder, TextEmbedder
from backend.rag.types import RetrievedImage, RetrievedPassage
from backend.rag.vector_store.base import VectorStore


class Retriever:
    def __init__(
        self,
        *,
        text_embedder: TextEmbedder,
        image_embedder: ImageEmbedder,
        vector_store: VectorStore,
    ) -> None:
        self._text_embedder = text_embedder
        self._image_embedder = image_embedder
        self._vector_store = vector_store

    def search_text(self, query: str, limit: int) -> list[RetrievedPassage]:
        vector = self._text_embedder.embed_query(query)
        points = self._vector_store.search_text(vector, limit=limit)
        return [
            RetrievedPassage(
                source_id=f"S{index}",
                document_id=str(point.payload["document_id"]),
                filename=str(point.payload["filename"]),
                page_number=_optional_int(point.payload.get("page_number")),
                slide_number=_optional_int(point.payload.get("slide_number")),
                section=_optional_str(point.payload.get("section")),
                chunk_id=_optional_str(point.payload.get("chunk_id")),
                text=str(point.payload.get("content") or ""),
                retrieval_score=_score(point.score),
            )
            for index, point in enumerate(points, start=1)
        ]

    def search_images(self, query: str, limit: int) -> list[RetrievedImage]:
        vector = self._image_embedder.embed_query(query)
        points = self._vector_store.search_image(vector, limit=limit)
        return [
            RetrievedImage(
                source_id=f"I{index}",
                document_id=str(point.payload["document_id"]),
                filename=str(point.payload["filename"]),
                asset_path=str(point.payload["asset_path"]),
                page_number=_optional_int(point.payload.get("page_number")),
                slide_number=_optional_int(point.payload.get("slide_number")),
                element_id=str(point.payload["element_id"]),
                retrieval_score=_score(point.score),
            )
            for index, point in enumerate(points, start=1)
        ]


def _optional_int(value: object) -> int | None:
    return int(value) if value is not None else None


def _optional_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _score(value: object) -> float:
    score = float(value)
    return max(0.0, min(1.0, score))
