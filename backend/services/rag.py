from collections.abc import Sequence
from pathlib import Path

from backend.core.database import get_engine
from backend.rag.embeddings.base import ImageEmbedder, TextEmbedder
from backend.rag.embeddings.model_registry import EmbeddingModelRegistry
from backend.rag.errors import (
    DocumentIngestionError,
    EmbeddingModelError,
    ExtractionError,
    OCRError,
    VectorStoreError,
)
from backend.rag.ingestion.extractors.image_extractor import ImageExtractor
from backend.rag.ingestion.extractors.pdf_extractor import PDFExtractor
from backend.rag.ingestion.extractors.pptx_extractor import PPTXExtractor
from backend.rag.ingestion.chunking.chunker import Chunker
from backend.rag.ingestion.pipeline import IngestionPipeline
from backend.rag.retrieval.search import Retriever
from backend.rag.storage.file_storage import FileStorage
from backend.rag.storage.metadata_storage import (
    JsonMetadataStore,
    MetadataStore,
    PostgresMetadataStore,
)
from backend.rag.types import (
    IndexedDocument,
    IngestedDocument,
    RetrievedImage,
    RetrievedPassage,
    RetrievedTableRecord,
)
from backend.rag.vector_store.base import VectorStore
from backend.rag.vector_store.qdrant_store import QdrantStore


MAX_FILES_PER_UPLOAD = 10
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_UPLOAD_BYTES = 30 * 1024 * 1024
TableExtractionError = ExtractionError

__all__ = [
    "DocumentIngestionError",
    "EmbeddingModelError",
    "IndexedDocument",
    "IngestedDocument",
    "MAX_FILE_BYTES",
    "MAX_FILES_PER_UPLOAD",
    "MAX_TOTAL_UPLOAD_BYTES",
    "RAGService",
    "RetrievedImage",
    "RetrievedPassage",
    "RetrievedTableRecord",
    "TableExtractionError",
    "VectorStoreError",
]


class _EmbeddingModelAdapter:
    def __init__(self, model: object) -> None:
        self._model = model

    @property
    def model_name(self) -> str:
        return "injected-model"

    @property
    def model_version(self) -> str:
        return "injected"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = list(self._model.embed(texts))
        return [[float(value) for value in vector] for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        vectors = list(self._model.query_embed(text))
        if len(vectors) != 1:
            raise EmbeddingModelError(
                "The injected embedding model returned an invalid query vector."
            )
        return [float(value) for value in vectors[0]]


class RAGService:
    def __init__(
        self,
        database_path: str | Path | None = None,
        embedding_model: object | None = None,
        *,
        storage_root: str | Path | None = None,
        text_embedder: TextEmbedder | None = None,
        image_embedder: ImageEmbedder | None = None,
        vector_store: VectorStore | None = None,
        metadata_store: MetadataStore | None = None,
        chunker: Chunker | None = None,
        tesseract_cmd: str | None = None,
        text_batch_size: int = 16,
        image_batch_size: int = 4,
    ) -> None:
        if storage_root is None:
            storage_root = (
                Path(database_path).parent
                if database_path is not None
                else Path(".cache/rag")
            )
        self._storage_root = Path(storage_root)
        self._files = FileStorage(self._storage_root)

        if metadata_store is None:
            engine = get_engine()
            metadata_store = (
                PostgresMetadataStore(engine)
                if engine is not None
                else JsonMetadataStore(self._files)
            )
        self._metadata = metadata_store

        if text_embedder is None and embedding_model is not None:
            text_embedder = _EmbeddingModelAdapter(embedding_model)
        registry = EmbeddingModelRegistry(
            text_embedder=text_embedder,
            image_embedder=image_embedder,
            model_cache_directory=str(self._storage_root / "embedding_models"),
        )
        self._text_embedder = registry.text
        self._image_embedder = registry.image

        self._vectors = vector_store or QdrantStore(
            self._storage_root / "qdrant"
        )
        if tesseract_cmd:
            try:
                import pytesseract

                pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
            except ImportError as exc:
                raise OCRError(
                    "pytesseract is required when RAG_TESSERACT_CMD is configured."
                ) from exc
        self._pipeline = IngestionPipeline(
            file_storage=self._files,
            metadata_store=self._metadata,
            vector_store=self._vectors,
            text_embedder=self._text_embedder,
            image_embedder=self._image_embedder,
            extractors={
                "pdf": PDFExtractor(self._files),
                "pptx": PPTXExtractor(self._files),
                "png": ImageExtractor(),
                "jpg": ImageExtractor(),
                "jpeg": ImageExtractor(),
            },
            max_file_bytes=MAX_FILE_BYTES,
            max_total_bytes=MAX_TOTAL_UPLOAD_BYTES,
            max_files=MAX_FILES_PER_UPLOAD,
            text_batch_size=text_batch_size,
            image_batch_size=image_batch_size,
            chunker=chunker,
        )
        self._retriever = Retriever(
            text_embedder=self._text_embedder,
            image_embedder=self._image_embedder,
            vector_store=self._vectors,
        )

    def ingest_documents(
        self,
        files: Sequence[tuple[str, bytes]],
    ) -> list[IngestedDocument]:
        return self._pipeline.ingest(files)

    def list_documents(self) -> list[IndexedDocument]:
        return self._metadata.list_documents()

    def delete_document(self, document_id: str) -> bool:
        if not any(
            document.id == document_id
            for document in self._metadata.list_documents()
        ):
            return False
        self._vectors.delete_document(document_id)
        deleted = self._metadata.delete_document(document_id)
        if deleted:
            self._files.delete_document(document_id)
        return deleted

    def search(self, query: str, limit: int = 5) -> list[RetrievedPassage]:
        normalized_query = " ".join(query.split())
        if not normalized_query or len(normalized_query) > 5000:
            raise ValueError("Query must contain 1 to 5,000 characters.")
        if not 1 <= limit <= 10:
            raise ValueError("Result limit must be between 1 and 10.")
        if not self._metadata.list_documents():
            return []
        return self._retriever.search_text(normalized_query, limit)

    def search_images(self, query: str, limit: int = 5) -> list[RetrievedImage]:
        normalized_query = " ".join(query.split())
        if not normalized_query or len(normalized_query) > 5000:
            raise ValueError("Query must contain 1 to 5,000 characters.")
        if not 1 <= limit <= 10:
            raise ValueError("Result limit must be between 1 and 10.")
        if not self._metadata.list_documents():
            return []
        return self._retriever.search_images(normalized_query, limit)

    def search_tables(
        self,
        *,
        identity: str | None = None,
        attribute: str | None = None,
        value: str | None = None,
        limit: int = 20,
    ) -> list[RetrievedTableRecord]:
        if identity is not None:
            identity = identity.strip() or None
        if attribute is not None:
            attribute = attribute.strip() or None
        if value is not None:
            value = value.strip() or None
        if not any((identity, attribute, value)):
            raise ValueError("At least one table search filter is required.")
        if not 1 <= limit <= 100:
            raise ValueError("Table result limit must be between 1 and 100.")
        return self._metadata.search_tables(
            identity=identity,
            attribute=attribute,
            value=value,
            limit=limit,
        )
