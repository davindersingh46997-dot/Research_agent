import json
import math
import re
import sqlite3
import zipfile
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import RLock
from typing import Protocol
from uuid import uuid4

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from pypdf import PdfReader


MAX_FILES_PER_UPLOAD = 10
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_DOCUMENT_CHARS = 2_000_000
MAX_PDF_PAGES = 500
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
CHUNK_WORDS = 220
CHUNK_OVERLAP_WORDS = 40
_SUPPORTED_SUFFIXES = {".docx", ".md", ".pdf", ".txt"}
_TOKEN_PATTERN = re.compile(r"\w+", re.UNICODE)
_RRF_K = 60
_CANDIDATE_LIMIT = 40


class DocumentIngestionError(ValueError):
    """Raised when an uploaded document cannot be safely indexed."""


class EmbeddingModelError(RuntimeError):
    """Raised when local semantic embedding inference is unavailable."""


class _EmbeddingModel(Protocol):
    def embed(self, documents: Iterable[str]) -> Iterable[object]: ...

    def query_embed(self, query: str | Iterable[str]) -> Iterable[object]: ...


@dataclass(frozen=True)
class IngestedDocument:
    id: str
    filename: str
    file_type: str
    size_bytes: int
    chunk_count: int
    created_at: str


@dataclass(frozen=True)
class IndexedDocument:
    id: str
    filename: str
    file_type: str
    size_bytes: int
    chunk_count: int
    created_at: str


@dataclass(frozen=True)
class RetrievedPassage:
    source_id: str
    document_id: str
    filename: str
    page_number: int | None
    text: str
    retrieval_score: float


@dataclass(frozen=True)
class _PreparedDocument:
    id: str
    filename: str
    suffix: str
    size_bytes: int
    created_at: str
    chunks: list[tuple[int, int | None, str]]


@lru_cache(maxsize=1)
def _default_embedding_model(cache_directory: str) -> _EmbeddingModel:
    from fastembed import TextEmbedding

    return TextEmbedding(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=cache_directory,
    )


class RAGService:
    def __init__(
        self,
        database_path: str | Path,
        embedding_model: _EmbeddingModel | None = None,
    ) -> None:
        self._database_path = Path(database_path)
        self._embedding_model = embedding_model
        self._lock = RLock()

    def ingest_documents(
        self, files: Sequence[tuple[str, bytes]]
    ) -> list[IngestedDocument]:
        if not files:
            raise DocumentIngestionError("At least one file is required.")
        if len(files) > MAX_FILES_PER_UPLOAD:
            raise DocumentIngestionError(
                f"Upload no more than {MAX_FILES_PER_UPLOAD} files at once."
            )
        total_size = sum(len(content) for _, content in files)
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise DocumentIngestionError("Combined upload size exceeds 30 MB.")

        prepared = [self._prepare_document(filename, content) for filename, content in files]
        all_chunks = [
            chunk_text
            for document in prepared
            for _, _, chunk_text in document.chunks
        ]
        embeddings = self._embed_documents(all_chunks)

        with self._lock, self._connection() as connection:
            embedding_index = 0
            for document in prepared:
                connection.execute(
                    """
                    INSERT INTO rag_documents
                        (id, filename, file_type, size_bytes, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        document.id,
                        document.filename,
                        document.suffix.lstrip("."),
                        document.size_bytes,
                        document.created_at,
                    ),
                )
                for chunk_index, page_number, text in document.chunks:
                    embedding = json.dumps(embeddings[embedding_index])
                    cursor = connection.execute(
                        """
                        INSERT INTO rag_chunks
                            (document_id, chunk_index, page_number, content, embedding)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            document.id,
                            chunk_index,
                            page_number,
                            text,
                            embedding,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO rag_chunks_fts
                            (rowid, document_id, filename, page_number, content)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            cursor.lastrowid,
                            document.id,
                            document.filename,
                            str(page_number or ""),
                            text,
                        ),
                    )
                    embedding_index += 1

        return [
            IngestedDocument(
                id=document.id,
                filename=document.filename,
                file_type=document.suffix.lstrip("."),
                size_bytes=document.size_bytes,
                chunk_count=len(document.chunks),
                created_at=document.created_at,
            )
            for document in prepared
        ]

    def list_documents(self) -> list[IndexedDocument]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT d.id, d.filename, d.file_type, d.size_bytes, d.created_at,
                       COUNT(c.id) AS chunk_count
                FROM rag_documents AS d
                LEFT JOIN rag_chunks AS c ON c.document_id = d.id
                GROUP BY d.id
                ORDER BY d.created_at DESC, d.id
                """
            ).fetchall()
        return [
            IndexedDocument(
                id=row["id"],
                filename=row["filename"],
                file_type=row["file_type"],
                size_bytes=row["size_bytes"],
                chunk_count=row["chunk_count"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def delete_document(self, document_id: str) -> bool:
        with self._lock, self._connection() as connection:
            chunk_ids = connection.execute(
                "SELECT id FROM rag_chunks WHERE document_id = ?",
                (document_id,),
            ).fetchall()
            connection.executemany(
                "DELETE FROM rag_chunks_fts WHERE rowid = ?",
                [(row["id"],) for row in chunk_ids],
            )
            cursor = connection.execute(
                "DELETE FROM rag_documents WHERE id = ?", (document_id,)
            )
            return cursor.rowcount > 0

    def search(self, query: str, limit: int = 5) -> list[RetrievedPassage]:
        normalized_query = " ".join(query.split())
        if not normalized_query or len(normalized_query) > 5000:
            raise ValueError("Query must contain 1 to 5,000 characters.")
        if not 1 <= limit <= 10:
            raise ValueError("Result limit must be between 1 and 10.")

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT c.id, c.document_id, d.filename, c.page_number,
                       c.content, c.embedding
                FROM rag_chunks AS c
                JOIN rag_documents AS d ON d.id = c.document_id
                ORDER BY c.id
                """
            ).fetchall()
            if not rows:
                return []

            query_vector = self._embed_query(normalized_query)
            semantic_ranks = self._semantic_ranks(rows, query_vector)
            lexical_ranks = self._lexical_ranks(connection, normalized_query)

        combined_scores: dict[int, float] = {}
        for ranks in (semantic_ranks, lexical_ranks):
            for rank, row_id in enumerate(ranks[:_CANDIDATE_LIMIT], start=1):
                combined_scores[row_id] = combined_scores.get(row_id, 0.0) + (
                    1 / (_RRF_K + rank)
                )
        if not combined_scores:
            return []

        max_score = 2 / (_RRF_K + 1)
        ranked_rows = sorted(
            (row for row in rows if row["id"] in combined_scores),
            key=lambda row: (
                -combined_scores[row["id"]],
                row["filename"].casefold(),
                row["id"],
            ),
        )[:limit]
        return [
            RetrievedPassage(
                source_id=f"S{rank}",
                document_id=row["document_id"],
                filename=row["filename"],
                page_number=row["page_number"],
                text=row["content"],
                retrieval_score=round(combined_scores[row["id"]] / max_score, 4),
            )
            for rank, row in enumerate(ranked_rows, start=1)
        ]

    def _prepare_document(self, filename: str, content: bytes) -> _PreparedDocument:
        safe_filename = _safe_filename(filename)
        suffix = Path(safe_filename).suffix.lower()
        if suffix not in _SUPPORTED_SUFFIXES:
            supported = ", ".join(sorted(_SUPPORTED_SUFFIXES))
            raise DocumentIngestionError(
                f"Unsupported file type for {safe_filename}; supported types: {supported}."
            )
        if not content:
            raise DocumentIngestionError(f"{safe_filename} is empty.")
        if len(content) > MAX_FILE_BYTES:
            raise DocumentIngestionError(f"{safe_filename} exceeds the 15 MB limit.")

        if suffix == ".pdf":
            pages = _extract_pdf_pages(safe_filename, content)
        elif suffix == ".docx":
            pages = [(None, _extract_docx_text(safe_filename, content))]
        else:
            try:
                pages = [(None, content.decode("utf-8-sig"))]
            except UnicodeDecodeError as exc:
                raise DocumentIngestionError(
                    f"{safe_filename} must contain UTF-8 text."
                ) from exc

        if sum(len(text) for _, text in pages) > MAX_DOCUMENT_CHARS:
            raise DocumentIngestionError(
                f"Extracted text from {safe_filename} exceeds the 2 million character limit."
            )
        chunks: list[tuple[int, int | None, str]] = []
        for page_number, page_text in pages:
            for _, text in _split_into_chunks(page_text):
                chunks.append((len(chunks), page_number, text))
        if not chunks:
            raise DocumentIngestionError(
                f"No readable text was found in {safe_filename}."
            )
        now = datetime.now(timezone.utc).isoformat()
        return _PreparedDocument(
            id=str(uuid4()),
            filename=safe_filename,
            suffix=suffix,
            size_bytes=len(content),
            created_at=now,
            chunks=chunks,
        )

    def _embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._get_embedding_model()
        try:
            vectors = [_vector_values(vector) for vector in model.embed(texts)]
        except Exception as exc:
            raise EmbeddingModelError(
                "The local embedding model could not index the uploaded text."
            ) from exc
        if len(vectors) != len(texts):
            raise EmbeddingModelError(
                "The embedding model returned an incomplete document index."
            )
        return vectors

    def _embed_query(self, query: str) -> list[float]:
        model = self._get_embedding_model()
        try:
            vectors = [_vector_values(vector) for vector in model.query_embed(query)]
        except Exception as exc:
            raise EmbeddingModelError(
                "The local embedding model could not process the search query."
            ) from exc
        if len(vectors) != 1:
            raise EmbeddingModelError(
                "The embedding model returned an invalid query vector."
            )
        return vectors[0]

    def _get_embedding_model(self) -> _EmbeddingModel:
        with self._lock:
            if self._embedding_model is None:
                cache_directory = self._database_path.parent / "embedding_models"
                cache_directory.mkdir(parents=True, exist_ok=True)
                try:
                    self._embedding_model = _default_embedding_model(
                        str(cache_directory.resolve())
                    )
                except Exception as exc:
                    raise EmbeddingModelError(
                        "The local embedding model is unavailable. Check model download access."
                    ) from exc
            return self._embedding_model

    @staticmethod
    def _semantic_ranks(
        rows: Sequence[sqlite3.Row], query_vector: Sequence[float]
    ) -> list[int]:
        scores: list[tuple[float, int]] = []
        query_norm = math.sqrt(sum(value * value for value in query_vector))
        if query_norm == 0:
            raise EmbeddingModelError("The embedding model returned an empty query vector.")
        for row in rows:
            try:
                vector = _vector_values(json.loads(row["embedding"]))
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise EmbeddingModelError(
                    "The stored semantic index is invalid; re-upload the affected documents."
                ) from exc
            if len(vector) != len(query_vector):
                raise EmbeddingModelError(
                    "The stored semantic index uses an incompatible embedding model."
                )
            norm = math.sqrt(sum(value * value for value in vector))
            score = (
                sum(left * right for left, right in zip(query_vector, vector))
                / (query_norm * norm)
                if norm
                else 0.0
            )
            scores.append((score, row["id"]))
        scores.sort(key=lambda result: (-result[0], result[1]))
        return [row_id for _, row_id in scores]

    @staticmethod
    def _lexical_ranks(
        connection: sqlite3.Connection, query: str
    ) -> list[int]:
        terms = list(dict.fromkeys(_TOKEN_PATTERN.findall(query)))[:30]
        if not terms:
            return []
        match_query = " OR ".join(f'"{term}"' for term in terms)
        rows = connection.execute(
            """
            SELECT rowid
            FROM rag_chunks_fts
            WHERE rag_chunks_fts MATCH ?
            ORDER BY bm25(rag_chunks_fts) ASC
            LIMIT ?
            """,
            (match_query, _CANDIDATE_LIMIT),
        ).fetchall()
        return [row["rowid"] for row in rows]

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            self._initialize_schema(connection)
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _initialize_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_chunks (
                id INTEGER PRIMARY KEY,
                document_id TEXT NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                page_number INTEGER,
                content TEXT NOT NULL,
                embedding TEXT NOT NULL,
                UNIQUE(document_id, chunk_index)
            )
            """
        )
        connection.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts
            USING fts5(document_id UNINDEXED, filename, page_number UNINDEXED, content)
            """
        )


def _safe_filename(filename: str) -> str:
    normalized = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not normalized or normalized in {".", ".."} or len(normalized) > 255:
        raise DocumentIngestionError("A valid filename of at most 255 characters is required.")
    return normalized


def _extract_pdf_pages(filename: str, content: bytes) -> list[tuple[int, str]]:
    try:
        reader = PdfReader(BytesIO(content), strict=False)
        if reader.is_encrypted:
            raise DocumentIngestionError(f"{filename} is password-protected.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DocumentIngestionError(
                f"{filename} exceeds the {MAX_PDF_PAGES}-page limit."
            )
        pages: list[tuple[int, str]] = []
        total_characters = 0
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            total_characters += len(text)
            if total_characters > MAX_DOCUMENT_CHARS:
                raise DocumentIngestionError(
                    f"Extracted text from {filename} exceeds the 2 million character limit."
                )
            pages.append((page_number, text))
        return pages
    except DocumentIngestionError:
        raise
    except Exception as exc:
        raise DocumentIngestionError(f"{filename} is not a readable PDF.") from exc


def _extract_docx_text(filename: str, content: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            uncompressed_size = sum(item.file_size for item in archive.infolist())
            if uncompressed_size > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise DocumentIngestionError(
                    f"{filename} expands beyond the 50 MB DOCX limit."
                )
            if "word/document.xml" not in archive.namelist():
                raise DocumentIngestionError(f"{filename} is not a valid DOCX file.")
        document = Document(BytesIO(content))
    except DocumentIngestionError:
        raise
    except (
        zipfile.BadZipFile,
        KeyError,
        PackageNotFoundError,
        ValueError,
        XMLSyntaxError,
    ) as exc:
        raise DocumentIngestionError(f"{filename} is not a readable DOCX file.") from exc

    parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(parts)


def _split_into_chunks(
    text: str,
) -> list[tuple[int, str]]:
    words = text.split()
    if not words:
        return []
    chunks: list[tuple[int, str]] = []
    stride = CHUNK_WORDS - CHUNK_OVERLAP_WORDS
    for chunk_index, start in enumerate(range(0, len(words), stride)):
        chunk = " ".join(words[start : start + CHUNK_WORDS]).strip()
        if chunk:
            chunks.append((chunk_index, chunk))
        if start + CHUNK_WORDS >= len(words):
            break
    return chunks


def _vector_values(vector: object) -> list[float]:
    if not isinstance(vector, Iterable):
        raise EmbeddingModelError("The embedding model returned a non-vector value.")
    values = [float(value) for value in vector]
    if not values or not all(math.isfinite(value) for value in values):
        raise EmbeddingModelError("The embedding model returned an invalid vector.")
    return values
