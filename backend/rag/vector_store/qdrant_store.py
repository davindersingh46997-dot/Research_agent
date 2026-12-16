from collections.abc import Sequence
from pathlib import Path

from backend.rag.errors import VectorStoreError
from backend.rag.types import VectorPoint


COLLECTION_NAME = "multimodal_documents"
TEXT_DIMENSION = 384
IMAGE_DIMENSION = 512


class QdrantStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._client = None

    def ensure_collection(self) -> None:
        client = self._get_client()
        try:
            from qdrant_client.models import (
                Distance,
                VectorParams,
            )

            if not client.collection_exists(COLLECTION_NAME):
                client.create_collection(
                    collection_name=COLLECTION_NAME,
                    vectors_config={
                        "text": VectorParams(
                            size=TEXT_DIMENSION,
                            distance=Distance.COSINE,
                        ),
                        "image": VectorParams(
                            size=IMAGE_DIMENSION,
                            distance=Distance.COSINE,
                        ),
                    },
                )
                return

            collection = client.get_collection(COLLECTION_NAME)
            vectors = collection.config.params.vectors
            if not isinstance(vectors, dict):
                raise VectorStoreError(
                    "The Qdrant collection does not use named vectors."
                )
            expected = {
                "text": TEXT_DIMENSION,
                "image": IMAGE_DIMENSION,
            }
            for name, dimension in expected.items():
                vector = vectors.get(name)
                if (
                    vector is None
                    or vector.size != dimension
                    or str(vector.distance).lower().split(".")[-1] != "cosine"
                ):
                    raise VectorStoreError(
                        f"The Qdrant vector configuration for '{name}' is incompatible."
                    )
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                "The Qdrant collection could not be validated."
            ) from exc

    def upsert(self, points: Sequence[VectorPoint]) -> None:
        if not points:
            return
        client = self._get_client()
        try:
            from qdrant_client.models import PointStruct

            client.upsert(
                collection_name=COLLECTION_NAME,
                points=[
                    PointStruct(
                        id=point.point_id,
                        vector={point.vector_name: point.vector},
                        payload=point.payload,
                    )
                    for point in points
                ],
                wait=True,
            )
        except Exception as exc:
            raise VectorStoreError(
                "Qdrant could not store the generated vectors."
            ) from exc

    def search_text(
        self,
        vector: Sequence[float],
        *,
        limit: int,
    ) -> list[object]:
        return self._search(vector, vector_name="text", limit=limit)

    def search_image(
        self,
        vector: Sequence[float],
        *,
        limit: int,
    ) -> list[object]:
        return self._search(vector, vector_name="image", limit=limit)

    def delete_document(self, document_id: str) -> None:
        client = self._get_client()
        try:
            from qdrant_client.models import FieldCondition, Filter, MatchValue

            client.delete(
                collection_name=COLLECTION_NAME,
                points_selector=Filter(
                    must=[
                        FieldCondition(
                            key="document_id",
                            match=MatchValue(value=document_id),
                        )
                    ]
                ),
                wait=True,
            )
        except Exception as exc:
            raise VectorStoreError(
                "Qdrant could not delete the document vectors."
            ) from exc

    def _search(
        self,
        vector: Sequence[float],
        *,
        vector_name: str,
        limit: int,
    ) -> list[object]:
        client = self._get_client()
        try:
            response = client.query_points(
                collection_name=COLLECTION_NAME,
                query=list(vector),
                using=vector_name,
                limit=limit,
                with_payload=True,
            )
            return list(response.points)
        except Exception as exc:
            raise VectorStoreError(
                f"Qdrant text-to-{vector_name} retrieval failed."
            ) from exc

    def _get_client(self) -> object:
        if self._client is None:
            try:
                from qdrant_client import QdrantClient

                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._client = QdrantClient(path=str(self._path))
            except Exception as exc:
                raise VectorStoreError(
                    "The local Qdrant store is unavailable."
                ) from exc
        return self._client
