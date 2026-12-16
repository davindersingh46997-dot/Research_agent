from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from threading import RLock
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.rag.embeddings.base import ImageEmbedder, TextEmbedder
from backend.rag.errors import (
    DocumentIngestionError,
    EmbeddingModelError,
    ExtractionError,
    MetadataStoreError,
    VectorStoreError,
)
from backend.rag.ingestion.chunking.chunker import Chunker
from backend.rag.ingestion.extractors.base import Extractor
from backend.rag.ingestion.normalization.normalizer import Normalizer
from backend.rag.storage.file_storage import (
    FileStorage,
    file_type_for_name,
    safe_filename,
    validate_file_signature,
)
from backend.rag.storage.metadata_storage import MetadataStore
from backend.rag.types import Chunk, IngestedDocument, VectorPoint
from backend.rag.vector_store.base import VectorStore


class IngestionPipeline:
    def __init__(
        self,
        *,
        file_storage: FileStorage,
        metadata_store: MetadataStore,
        vector_store: VectorStore,
        text_embedder: TextEmbedder,
        image_embedder: ImageEmbedder,
        extractors: dict[str, Extractor],
        normalizer: Normalizer | None = None,
        chunker: Chunker | None = None,
        max_file_bytes: int = 15 * 1024 * 1024,
        max_total_bytes: int = 30 * 1024 * 1024,
        max_files: int = 10,
        text_batch_size: int = 16,
        image_batch_size: int = 4,
    ) -> None:
        self._files = file_storage
        self._metadata = metadata_store
        self._vectors = vector_store
        self._text_embedder = text_embedder
        self._image_embedder = image_embedder
        self._extractors = extractors
        self._normalizer = normalizer or Normalizer()
        self._chunker = chunker or Chunker()
        self._max_file_bytes = max_file_bytes
        self._max_total_bytes = max_total_bytes
        self._max_files = max_files
        self._text_batch_size = text_batch_size
        self._image_batch_size = image_batch_size
        self._lock = RLock()

    def ingest(
        self,
        files: Sequence[tuple[str, bytes]],
    ) -> list[IngestedDocument]:
        if not files:
            raise DocumentIngestionError("At least one file is required.")
        if len(files) > self._max_files:
            raise DocumentIngestionError(
                f"Upload no more than {self._max_files} files at once."
            )
        total_size = sum(len(content) for _, content in files)
        if total_size > self._max_total_bytes:
            raise DocumentIngestionError("Combined upload size exceeds 30 MB.")

        for filename, content in files:
            safe_name = safe_filename(filename)
            file_type_for_name(safe_name)
            if not content:
                raise DocumentIngestionError(f"{safe_name} is empty.")
            if len(content) > self._max_file_bytes:
                raise DocumentIngestionError(
                    f"{safe_name} exceeds the 15 MB limit."
                )
            validate_file_signature(safe_name, content)

        results = []
        with self._lock:
            self._vectors.ensure_collection()
            for filename, content in files:
                results.append(self._ingest_one(filename, content))
        return results

    def _ingest_one(
        self,
        filename: str,
        content: bytes,
    ) -> IngestedDocument:
        document_id = str(uuid4())
        ingestion_id = str(uuid4())
        source_hash = hashlib.sha256(content).hexdigest()
        existing = self._metadata.find_document_by_sha256(source_hash)
        if existing is not None:
            return IngestedDocument(
                id=existing.id,
                filename=existing.filename,
                file_type=existing.file_type,
                size_bytes=existing.size_bytes,
                chunk_count=existing.chunk_count,
                created_at=existing.created_at,
            )
        source = self._files.prepare_source(filename, content, document_id)
        extractor = self._extractors[source.file_type]
        try:
            extraction = extractor.extract(
                source,
                document_id,
                ingestion_id,
            )
            ir_document = self._normalizer.normalize(
                source,
                document_id,
                ingestion_id,
                extraction,
            )
            chunks = self._chunker.chunk(ir_document)
            chunks = [
                replace(
                    chunk,
                    metadata={
                        **chunk.metadata,
                        "filename": ir_document.source.filename,
                        "file_type": ir_document.source.file_type,
                    },
                )
                for chunk in chunks
            ]
            if not chunks:
                raise ExtractionError(
                    f"No searchable content was found in {source.filename}."
                )

            self._metadata.save_document(
                ir_document,
                chunks,
                status="processing",
                ingestion_id=ingestion_id,
                warnings=[
                    warning.to_dict() for warning in ir_document.warnings
                ],
            )
            text_chunks = [chunk for chunk in chunks if chunk.modality in {"text", "table"}]
            image_chunks = [chunk for chunk in chunks if chunk.modality == "image"]

            text_points = self._embed_text_chunks(text_chunks)
            self._vectors.upsert(text_points)

            partial = False
            try:
                image_points = self._embed_image_chunks(image_chunks)
                self._vectors.upsert(image_points)
            except EmbeddingModelError as exc:
                partial = True
                image_failure = str(exc)
            except VectorStoreError as exc:
                partial = True
                image_failure = str(exc)
            else:
                image_failure = None

            final_chunks = [
                replace(
                    chunk,
                    metadata={
                        **chunk.metadata,
                        "embedding_model": (
                            self._text_embedder.model_name
                            if chunk.modality in {"text", "table"}
                            else self._image_embedder.model_name
                        ),
                        "embedding_version": (
                            self._text_embedder.model_version
                            if chunk.modality in {"text", "table"}
                            else self._image_embedder.model_version
                        ),
                        "point_id": str(
                            uuid5(
                                NAMESPACE_URL,
                                f"{document_id}:{chunk.chunk_id}",
                            )
                        ),
                    },
                )
                for chunk in chunks
            ]
            status = "partial" if partial else "completed"
            self._metadata.save_document(
                ir_document,
                final_chunks,
                status=status,
                ingestion_id=ingestion_id,
                warnings=[
                    *(warning.to_dict() for warning in ir_document.warnings),
                    *(
                        [{
                            "warning_id": str(uuid4()),
                            "code": "IMAGE_INDEXING_FAILED",
                            "severity": "warning",
                            "message": image_failure,
                            "source_location": {},
                            "recoverable": True,
                        }]
                        if partial
                        else []
                    ),
                ],
                error=image_failure if partial else None,
            )
            self._metadata.update_status(
                document_id,
                ingestion_id,
                status,
                "completed",
                error=image_failure if partial else None,
            )
            return IngestedDocument(
                id=document_id,
                filename=source.filename,
                file_type=source.file_type,
                size_bytes=source.size_bytes,
                chunk_count=len(chunks),
                created_at=datetime.now(timezone.utc).isoformat(),
            )
        except (
            DocumentIngestionError,
            ExtractionError,
            EmbeddingModelError,
            VectorStoreError,
            MetadataStoreError,
        ) as exc:
            try:
                self._metadata.record_failure(
                    document_id=document_id,
                    ingestion_id=ingestion_id,
                    filename=source.filename,
                    file_type=source.file_type,
                    size_bytes=source.size_bytes,
                    source_path=source.stored_path,
                    stage="ingestion",
                    error=str(exc),
                )
            except MetadataStoreError:
                pass
            raise

    def _embed_text_chunks(self, chunks: Sequence[Chunk]) -> list[VectorPoint]:
        points: list[VectorPoint] = []
        for start in range(0, len(chunks), self._text_batch_size):
            batch = chunks[start : start + self._text_batch_size]
            texts = [chunk.content or "" for chunk in batch]
            vectors = self._text_embedder.embed_documents(texts)
            if len(vectors) != len(batch):
                raise EmbeddingModelError(
                    "The text embedding model returned an incomplete result."
                )
            for chunk, vector in zip(batch, vectors):
                points.append(
                    self._vector_point(
                        chunk,
                        vector_name="text",
                        vector=vector,
                        model_name=self._text_embedder.model_name,
                        model_version=self._text_embedder.model_version,
                    )
                )
        return points

    def _embed_image_chunks(self, chunks: Sequence[Chunk]) -> list[VectorPoint]:
        if not chunks:
            return []
        points: list[VectorPoint] = []
        for start in range(0, len(chunks), self._image_batch_size):
            batch = chunks[start : start + self._image_batch_size]
            paths = [chunk.asset_path for chunk in batch]
            if any(path is None for path in paths):
                raise EmbeddingModelError(
                    "An image chunk is missing its asset path."
                )
            vectors = self._image_embedder.embed_images(
                [Path(path).as_posix() for path in paths if path]
            )
            if len(vectors) != len(batch):
                raise EmbeddingModelError(
                    "The image embedding model returned an incomplete result."
                )
            for chunk, vector in zip(batch, vectors):
                points.append(
                    self._vector_point(
                        chunk,
                        vector_name="image",
                        vector=vector,
                        model_name=self._image_embedder.model_name,
                        model_version=self._image_embedder.model_version,
                    )
                )
        return points

    @staticmethod
    def _vector_point(
        chunk: Chunk,
        *,
        vector_name: str,
        vector: list[float],
        model_name: str,
        model_version: str,
    ) -> VectorPoint:
        point_id = str(uuid5(NAMESPACE_URL, f"{chunk.document_id}:{chunk.chunk_id}"))
        payload = {
            "document_id": chunk.document_id,
            "filename": chunk.metadata.get("filename"),
            "file_type": chunk.metadata.get("file_type"),
            "element_id": chunk.element_ids[0],
            "chunk_id": chunk.chunk_id,
            "modality": chunk.modality,
            "page_number": chunk.page_number,
            "slide_number": chunk.slide_number,
            "section": chunk.section,
            "asset_path": chunk.asset_path,
            "content": chunk.content,
            "embedding_model": model_name,
            "embedding_version": model_version,
            "chunk_index": chunk.chunk_index,
            "source_location": chunk.source_location.to_dict(),
        }
        return VectorPoint(
            point_id=point_id,
            vector_name=vector_name,
            vector=vector,
            payload=payload,
        )
