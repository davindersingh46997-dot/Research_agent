from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class SourceManifest:
    filename: str
    file_type: str
    mime_type: str
    size_bytes: int
    sha256: str
    stored_path: str

    def to_dict(self) -> dict[str, object]:
        return {
            "filename": self.filename,
            "file_type": self.file_type,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "stored_path": self.stored_path,
        }


@dataclass(frozen=True)
class SourceLocation:
    page_number: int | None = None
    slide_number: int | None = None
    bounding_box: dict[str, object] | None = None
    shape_id: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "page_number": self.page_number,
            "slide_number": self.slide_number,
            "bounding_box": self.bounding_box,
            "shape_id": self.shape_id,
        }


@dataclass(frozen=True)
class Asset:
    asset_id: str
    asset_type: str
    mime_type: str
    path: str
    sha256: str
    width: int | None = None
    height: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id,
            "asset_type": self.asset_type,
            "mime_type": self.mime_type,
            "path": self.path,
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class Element:
    element_id: str
    type: str
    order: int
    source_location: SourceLocation
    content: object | None
    asset: Asset | None
    metadata: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "element_id": self.element_id,
            "type": self.type,
            "order": self.order,
            "source_location": self.source_location.to_dict(),
            "content": self.content,
            "asset": self.asset.to_dict() if self.asset else None,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class Relationship:
    relationship_id: str
    type: str
    from_element_id: str
    to_element_id: str
    metadata: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "relationship_id": self.relationship_id,
            "type": self.type,
            "from_element_id": self.from_element_id,
            "to_element_id": self.to_element_id,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class ExtractionWarning:
    warning_id: str
    code: str
    severity: str
    message: str
    source_location: SourceLocation
    recoverable: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "warning_id": self.warning_id,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "source_location": self.source_location.to_dict(),
            "recoverable": self.recoverable,
        }


@dataclass(frozen=True)
class IRDocument:
    schema_version: str
    document_id: str
    ingestion_id: str
    source: SourceManifest
    document_metadata: dict[str, object]
    elements: tuple[Element, ...]
    relationships: tuple[Relationship, ...]
    warnings: tuple[ExtractionWarning, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "document_id": self.document_id,
            "ingestion_id": self.ingestion_id,
            "source": self.source.to_dict(),
            "document_metadata": self.document_metadata,
            "elements": [element.to_dict() for element in self.elements],
            "relationships": [
                relationship.to_dict() for relationship in self.relationships
            ],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    document_id: str
    chunk_index: int
    modality: str
    content: str | None
    element_ids: tuple[str, ...]
    page_number: int | None
    slide_number: int | None
    section: str | None
    asset_path: str | None
    source_location: SourceLocation
    metadata: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "chunk_index": self.chunk_index,
            "modality": self.modality,
            "content": self.content,
            "element_ids": list(self.element_ids),
            "page_number": self.page_number,
            "slide_number": self.slide_number,
            "section": self.section,
            "asset_path": self.asset_path,
            "source_location": self.source_location.to_dict(),
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class VectorPoint:
    point_id: str
    vector_name: str
    vector: list[float]
    payload: dict[str, object]


@dataclass(frozen=True)
class RetrievedPassage:
    source_id: str
    document_id: str
    filename: str
    page_number: int | None
    text: str
    retrieval_score: float
    slide_number: int | None = None
    section: str | None = None
    chunk_id: str | None = None


@dataclass(frozen=True)
class RetrievedImage:
    source_id: str
    document_id: str
    filename: str
    asset_path: str
    page_number: int | None
    slide_number: int | None
    retrieval_score: float
    element_id: str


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
class RetrievedTableRecord:
    document_id: str
    filename: str
    page_number: int
    table_index: int
    row_index: int
    identity_column: str
    identity_value: str
    attributes: list[tuple[str, str]]


@dataclass(frozen=True)
class IngestionRecord:
    document_id: str
    ingestion_id: str
    status: str
    stage: str
    warnings: tuple[dict[str, object], ...]
    error: str | None
    created_at: datetime
    updated_at: datetime
