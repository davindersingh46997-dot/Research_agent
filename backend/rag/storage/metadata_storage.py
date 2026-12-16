from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.models.rag import (
    RagAsset,
    RagChunk,
    RagDocument,
    RagElement,
    RagIngestionAttempt,
    RagRelationship,
    RagWarning,
)
from backend.rag.errors import MetadataStoreError
from backend.rag.storage.file_storage import FileStorage
from backend.rag.types import (
    Chunk,
    Element,
    IndexedDocument,
    IRDocument,
    Relationship,
    RetrievedTableRecord,
)


def _handle_nul_characters(value: object) -> object:
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {
            _handle_nul_characters(key): _handle_nul_characters(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_handle_nul_characters(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_handle_nul_characters(item) for item in value)
    return value


def _handle_pending_nul_characters(session: Session) -> None:
    for instance in session.new.union(session.dirty):
        for column in instance.__mapper__.column_attrs:
            value = getattr(instance, column.key)
            sanitized = _handle_nul_characters(value)
            if sanitized != value:
                setattr(instance, column.key, sanitized)


class MetadataStore(Protocol):
    def save_document(
        self,
        ir_document: IRDocument,
        chunks: Sequence[Chunk],
        status: str,
        ingestion_id: str,
        warnings: Sequence[dict[str, object]],
        error: str | None = None,
    ) -> None: ...

    def update_status(
        self,
        document_id: str,
        ingestion_id: str,
        status: str,
        stage: str,
        error: str | None = None,
    ) -> None: ...

    def record_failure(
        self,
        *,
        document_id: str,
        ingestion_id: str,
        filename: str,
        file_type: str,
        size_bytes: int,
        source_path: str,
        stage: str,
        error: str,
    ) -> None: ...

    def list_documents(self) -> list[IndexedDocument]: ...

    def get_document(self, document_id: str) -> IRDocument | None: ...

    def find_document_by_sha256(
        self,
        sha256: str,
    ) -> IndexedDocument | None: ...

    def search_tables(
        self,
        *,
        identity: str | None,
        attribute: str | None,
        value: str | None,
        limit: int,
    ) -> list[RetrievedTableRecord]: ...

    def delete_document(self, document_id: str) -> bool: ...


class JsonMetadataStore:
    def __init__(self, file_storage: FileStorage) -> None:
        self._files = file_storage

    def save_document(
        self,
        ir_document: IRDocument,
        chunks: Sequence[Chunk],
        status: str,
        ingestion_id: str,
        warnings: Sequence[dict[str, object]],
        error: str | None = None,
    ) -> None:
        directory = self._files.document_directory(ir_document.document_id)
        now = datetime.now(timezone.utc).isoformat()
        document = {
            "document": {
                "id": ir_document.document_id,
                "filename": ir_document.source.filename,
                "file_type": ir_document.source.file_type,
                "size_bytes": ir_document.source.size_bytes,
                "chunk_count": len(chunks),
                "created_at": now,
                "status": status,
                "source": ir_document.source.to_dict(),
            },
            "ingestion": {
                "id": ingestion_id,
                "status": status,
                "stage": "metadata",
                "warnings": list(warnings),
                "error": error,
                "updated_at": now,
            },
        }
        self._files.write_json(directory / "document.json", document)
        self._files.write_json(directory / "ir.json", ir_document.to_dict())
        self._files.write_json(
            directory / "chunks.json", [chunk.to_dict() for chunk in chunks]
        )

    def update_status(
        self,
        document_id: str,
        ingestion_id: str,
        status: str,
        stage: str,
        error: str | None = None,
    ) -> None:
        path = self._files.document_directory(document_id) / "document.json"
        if not path.exists():
            return
        document = self._files.read_json(path)
        if not isinstance(document, dict):
            raise MetadataStoreError("Invalid JSON metadata document.")
        document["document"]["status"] = status
        document["ingestion"].update(
            {
                "id": ingestion_id,
                "status": status,
                "stage": stage,
                "error": error,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        self._files.write_json(path, document)

    def record_failure(
        self,
        *,
        document_id: str,
        ingestion_id: str,
        filename: str,
        file_type: str,
        size_bytes: int,
        source_path: str,
        stage: str,
        error: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._files.write_json(
            self._files.document_directory(document_id) / "document.json",
            {
                "document": {
                    "id": document_id,
                    "filename": filename,
                    "file_type": file_type,
                    "size_bytes": size_bytes,
                    "chunk_count": 0,
                    "created_at": now,
                    "status": "failed",
                    "source": {
                        "filename": filename,
                        "file_type": file_type,
                        "mime_type": "application/octet-stream",
                        "size_bytes": size_bytes,
                        "sha256": "",
                        "stored_path": source_path,
                    },
                },
                "ingestion": {
                    "id": ingestion_id,
                    "status": "failed",
                    "stage": stage,
                    "warnings": [],
                    "error": error,
                    "updated_at": now,
                },
            },
        )

    def list_documents(self) -> list[IndexedDocument]:
        records: list[IndexedDocument] = []
        if not self._files.metadata.exists():
            return records
        for path in self._files.metadata.glob("*/document.json"):
            value = self._files.read_json(path)
            if not isinstance(value, dict):
                continue
            document = value.get("document")
            if not isinstance(document, dict):
                continue
            records.append(
                IndexedDocument(
                    id=str(document["id"]),
                    filename=str(document["filename"]),
                    file_type=str(document["file_type"]),
                    size_bytes=int(document["size_bytes"]),
                    chunk_count=int(document["chunk_count"]),
                    created_at=str(document["created_at"]),
                )
            )
        return sorted(records, key=lambda item: item.created_at, reverse=True)

    def get_document(self, document_id: str) -> IRDocument | None:
        path = self._files.document_directory(document_id) / "ir.json"
        if not path.exists():
            return None
        return _ir_from_dict(self._files.read_json(path))

    def find_document_by_sha256(
        self,
        sha256: str,
    ) -> IndexedDocument | None:
        for document in self.list_documents():
            path = self._files.document_directory(document.id) / "document.json"
            value = self._files.read_json(path)
            if (
                isinstance(value, dict)
                and value.get("document", {}).get("status")
                in {"completed", "partial"}
                and value.get("document", {}).get("source", {}).get("sha256")
                == sha256
            ):
                return document
        return None

    def search_tables(
        self,
        *,
        identity: str | None,
        attribute: str | None,
        value: str | None,
        limit: int,
    ) -> list[RetrievedTableRecord]:
        records: list[RetrievedTableRecord] = []
        for document in self._all_ir_documents():
            records.extend(
                _search_ir_tables(
                    document,
                    identity=identity,
                    attribute=attribute,
                    value=value,
                )
            )
            if len(records) >= limit:
                break
        return records[:limit]

    def delete_document(self, document_id: str) -> bool:
        path = self._files.document_directory(document_id) / "document.json"
        if not path.exists():
            return False
        self._files.delete_document(document_id)
        return True

    def _all_ir_documents(self) -> list[IRDocument]:
        documents: list[IRDocument] = []
        for path in self._files.metadata.glob("*/ir.json"):
            try:
                documents.append(_ir_from_dict(self._files.read_json(path)))
            except (KeyError, TypeError, ValueError):
                continue
        return documents


class PostgresMetadataStore:
    def __init__(self, engine: object) -> None:
        self._engine = engine

    def save_document(
        self,
        ir_document: IRDocument,
        chunks: Sequence[Chunk],
        status: str,
        ingestion_id: str,
        warnings: Sequence[dict[str, object]],
        error: str | None = None,
    ) -> None:
        with Session(self._engine) as session:
            document = session.get(RagDocument, ir_document.document_id)
            if document is None:
                document = RagDocument(
                    id=ir_document.document_id,
                    ingestion_id=ingestion_id,
                    filename=ir_document.source.filename,
                    file_type=ir_document.source.file_type,
                    size_bytes=ir_document.source.size_bytes,
                    sha256=ir_document.source.sha256,
                    source_path=ir_document.source.stored_path,
                    ir_path="",
                    status=status,
                    chunk_count=len(chunks),
                    warning_count=len(warnings),
                )
                session.add(document)
            else:
                document.status = status
                document.ingestion_id = ingestion_id
                document.chunk_count = len(chunks)
                document.warning_count = len(warnings)

            _handle_pending_nul_characters(session)
            session.execute(
                delete(RagElement).where(
                    RagElement.document_id == ir_document.document_id
                )
            )
            session.execute(
                delete(RagChunk).where(
                    RagChunk.document_id == ir_document.document_id
                )
            )
            session.execute(
                delete(RagAsset).where(
                    RagAsset.document_id == ir_document.document_id
                )
            )
            session.execute(
                delete(RagWarning).where(
                    RagWarning.document_id == ir_document.document_id
                )
            )
            session.execute(
                delete(RagRelationship).where(
                    RagRelationship.document_id == ir_document.document_id
                )
            )

            for element in ir_document.elements:
                session.add(
                    RagElement(
                        id=element.element_id,
                        document_id=ir_document.document_id,
                        element_type=element.type,
                        element_order=element.order,
                        source_location=element.source_location.to_dict(),
                        content=element.content,
                        asset=element.asset.to_dict() if element.asset else None,
                        metadata_=element.metadata,
                    )
                )
                if element.asset:
                    asset = element.asset
                    session.add(
                        RagAsset(
                            id=asset.asset_id,
                            document_id=ir_document.document_id,
                            asset_type=asset.asset_type,
                            mime_type=asset.mime_type,
                            path=asset.path,
                            sha256=asset.sha256,
                            width=asset.width,
                            height=asset.height,
                        )
                    )

            for chunk in chunks:
                session.add(
                    RagChunk(
                        id=chunk.chunk_id,
                        document_id=ir_document.document_id,
                        chunk_index=chunk.chunk_index,
                        modality=chunk.modality,
                        content=chunk.content,
                        element_ids=list(chunk.element_ids),
                        page_number=chunk.page_number,
                        slide_number=chunk.slide_number,
                        section=chunk.section,
                        asset_path=chunk.asset_path,
                        embedding_model=str(chunk.metadata.get("embedding_model", "")),
                        embedding_version=str(
                            chunk.metadata.get("embedding_version", "")
                        ),
                        point_id=str(chunk.metadata.get("point_id", "")),
                    )
                )

            for relationship in ir_document.relationships:
                session.add(
                    RagRelationship(
                        id=relationship.relationship_id,
                        document_id=ir_document.document_id,
                        relationship_type=relationship.type,
                        from_element_id=relationship.from_element_id,
                        to_element_id=relationship.to_element_id,
                        metadata_=relationship.metadata,
                    )
                )

            for warning in ir_document.warnings:
                session.add(
                    RagWarning(
                        id=warning.warning_id,
                        document_id=ir_document.document_id,
                        code=warning.code,
                        severity=warning.severity,
                        message=warning.message,
                        source_location=warning.source_location.to_dict(),
                        recoverable=warning.recoverable,
                    )
                )

            _handle_pending_nul_characters(session)
            attempt = session.get(RagIngestionAttempt, ingestion_id)
            if attempt is None:
                session.add(
                    RagIngestionAttempt(
                        id=ingestion_id,
                        document_id=ir_document.document_id,
                        status=status,
                        stage="metadata",
                        error=error,
                        warnings=list(warnings),
                    )
                )
            else:
                attempt.status = status
                attempt.stage = "metadata"
                attempt.error = error
                attempt.warnings = list(warnings)
            _handle_pending_nul_characters(session)
            session.commit()

    def update_status(
        self,
        document_id: str,
        ingestion_id: str,
        status: str,
        stage: str,
        error: str | None = None,
    ) -> None:
        with Session(self._engine) as session:
            document = session.get(RagDocument, document_id)
            if document is None:
                return
            document.status = status
            attempt = session.get(RagIngestionAttempt, ingestion_id)
            if attempt is not None:
                attempt.status = status
                attempt.stage = stage
                attempt.error = error
            _handle_pending_nul_characters(session)
            session.commit()

    def record_failure(
        self,
        *,
        document_id: str,
        ingestion_id: str,
        filename: str,
        file_type: str,
        size_bytes: int,
        source_path: str,
        stage: str,
        error: str,
    ) -> None:
        with Session(self._engine) as session:
            document = session.get(RagDocument, document_id)
            if document is None:
                document = RagDocument(
                    id=document_id,
                    ingestion_id=ingestion_id,
                    filename=filename,
                    file_type=file_type,
                    size_bytes=size_bytes,
                    sha256="",
                    source_path=source_path,
                    ir_path="",
                    status="failed",
                    chunk_count=0,
                    warning_count=0,
                )
                session.add(document)
            else:
                document.status = "failed"
            session.add(
                RagIngestionAttempt(
                    id=ingestion_id,
                    document_id=document_id,
                    status="failed",
                    stage=stage,
                    error=error,
                    warnings=[],
                )
            )
            _handle_pending_nul_characters(session)
            session.commit()

    def list_documents(self) -> list[IndexedDocument]:
        with Session(self._engine) as session:
            rows = session.scalars(
                select(RagDocument).order_by(RagDocument.created_at.desc())
            ).all()
            return [
                IndexedDocument(
                    id=row.id,
                    filename=row.filename,
                    file_type=row.file_type,
                    size_bytes=row.size_bytes,
                    chunk_count=row.chunk_count,
                    created_at=row.created_at.isoformat(),
                )
                for row in rows
            ]

    def get_document(self, document_id: str) -> IRDocument | None:
        with Session(self._engine) as session:
            document = session.get(RagDocument, document_id)
            if document is None:
                return None
            elements = session.scalars(
                select(RagElement).where(
                    RagElement.document_id == document_id
                )
            ).all()
            warnings = session.scalars(
                select(RagWarning).where(RagWarning.document_id == document_id)
            ).all()
            relationships = session.scalars(
                select(RagRelationship).where(
                    RagRelationship.document_id == document_id
                )
            ).all()
            return _ir_from_rows(document, elements, relationships, warnings)

    def find_document_by_sha256(
        self,
        sha256: str,
    ) -> IndexedDocument | None:
        with Session(self._engine) as session:
            document = session.scalar(
                select(RagDocument).where(
                    RagDocument.sha256 == sha256,
                    RagDocument.status.in_(("completed", "partial")),
                )
            )
            if document is None:
                return None
            return IndexedDocument(
                id=document.id,
                filename=document.filename,
                file_type=document.file_type,
                size_bytes=document.size_bytes,
                chunk_count=document.chunk_count,
                created_at=document.created_at.isoformat(),
            )

    def search_tables(
        self,
        *,
        identity: str | None,
        attribute: str | None,
        value: str | None,
        limit: int,
    ) -> list[RetrievedTableRecord]:
        records: list[RetrievedTableRecord] = []
        with Session(self._engine) as session:
            documents = session.scalars(select(RagDocument)).all()
            for document in documents:
                elements = session.scalars(
                    select(RagElement).where(
                        RagElement.document_id == document.id,
                        RagElement.element_type == "table",
                    )
                ).all()
                records.extend(
                    _search_element_tables(
                        document,
                        elements,
                        identity=identity,
                        attribute=attribute,
                        value=value,
                    )
                )
                if len(records) >= limit:
                    break
        return records[:limit]

    def delete_document(self, document_id: str) -> bool:
        with Session(self._engine) as session:
            document = session.get(RagDocument, document_id)
            if document is None:
                return False
            session.delete(document)
            session.commit()
            return True


def _search_ir_tables(
    document: IRDocument,
    *,
    identity: str | None,
    attribute: str | None,
    value: str | None,
) -> list[RetrievedTableRecord]:
    return _search_element_tables(
        document,
        document.elements,
        identity=identity,
        attribute=attribute,
        value=value,
    )


def _search_element_tables(
    document: object,
    elements: Sequence[object],
    *,
    identity: str | None,
    attribute: str | None,
    value: str | None,
) -> list[RetrievedTableRecord]:
    records: list[RetrievedTableRecord] = []
    document_id = (
        document.document_id
        if isinstance(document, IRDocument)
        else document.id
    )
    filename = (
        document.source.filename
        if isinstance(document, IRDocument)
        else document.filename
    )
    for element in elements:
        element_type = (
            element.type if isinstance(element, Element) else element.element_type
        )
        if element_type != "table":
            continue
        content = element.content
        if not isinstance(content, dict):
            continue
        headers = content.get("headers")
        rows = content.get("rows")
        if not isinstance(headers, list) or not isinstance(rows, list):
            continue
        table_index = (
            int(element.metadata.get("table_index", 0))
            if isinstance(element, Element)
            else int(element.metadata_.get("table_index", 0))
        )
        page_number = (
            element.source_location.page_number
            if isinstance(element, Element)
            else element.source_location.get("page_number")
        )
        if page_number is None and isinstance(element, Element):
            page_number = element.source_location.slide_number
        elif page_number is None:
            page_number = element.source_location.get("slide_number")
        if page_number is None:
            continue
        for row_index, row in enumerate(rows):
            if not isinstance(row, list) or not row:
                continue
            identity_column = str(headers[0]) if headers else "identity"
            identity_value = str(row[0])
            attributes = [
                (str(header), str(row_value))
                for header, row_value in zip(headers[1:], row[1:])
            ]
            if identity and identity.casefold() != identity_value.casefold():
                continue
            if attribute and not any(
                name.casefold() == attribute.casefold() for name, _ in attributes
            ):
                continue
            if value and not any(
                item.casefold() == value.casefold()
                for _, item in attributes
            ):
                continue
            records.append(
                RetrievedTableRecord(
                    document_id=document_id,
                    filename=filename,
                    page_number=int(page_number),
                    table_index=table_index,
                    row_index=row_index,
                    identity_column=identity_column,
                    identity_value=identity_value,
                    attributes=attributes,
                )
            )
    return records


def _ir_from_dict(value: object) -> IRDocument:
    if not isinstance(value, dict):
        raise MetadataStoreError("Invalid IR JSON.")
    source = value["source"]
    from backend.rag.types import (
        Asset,
        Element,
        ExtractionWarning,
        Relationship,
        SourceLocation,
        SourceManifest,
    )

    elements = []
    for item in value["elements"]:
        location = item["source_location"]
        asset = item.get("asset")
        elements.append(
            Element(
                element_id=item["element_id"],
                type=item["type"],
                order=int(item["order"]),
                source_location=SourceLocation(
                    page_number=location.get("page_number"),
                    slide_number=location.get("slide_number"),
                    bounding_box=location.get("bounding_box"),
                    shape_id=location.get("shape_id"),
                ),
                content=item.get("content"),
                asset=Asset(**asset) if asset else None,
                metadata=item.get("metadata", {}),
            )
        )
    relationships = [
        Relationship(
            relationship_id=item["relationship_id"],
            type=item["type"],
            from_element_id=item["from_element_id"],
            to_element_id=item["to_element_id"],
            metadata=item.get("metadata", {}),
        )
        for item in value.get("relationships", [])
    ]
    warnings = [
        ExtractionWarning(
            warning_id=item["warning_id"],
            code=item["code"],
            severity=item["severity"],
            message=item["message"],
            source_location=SourceLocation(
                page_number=item["source_location"].get("page_number"),
                slide_number=item["source_location"].get("slide_number"),
                bounding_box=item["source_location"].get("bounding_box"),
                shape_id=item["source_location"].get("shape_id"),
            ),
            recoverable=bool(item.get("recoverable", True)),
        )
        for item in value.get("warnings", [])
    ]
    return IRDocument(
        schema_version=value["schema_version"],
        document_id=value["document_id"],
        ingestion_id=value["ingestion_id"],
        source=SourceManifest(**source),
        document_metadata=value.get("document_metadata", {}),
        elements=tuple(elements),
        relationships=tuple(relationships),
        warnings=tuple(warnings),
    )


def _ir_from_rows(
    document: RagDocument,
    elements: Sequence[RagElement],
    relationships: Sequence[RagRelationship],
    warnings: Sequence[RagWarning],
) -> IRDocument:
    from backend.rag.types import (
        Asset,
        Element,
        ExtractionWarning,
        SourceLocation,
        SourceManifest,
    )

    return IRDocument(
        schema_version="rag_ir_v1",
        document_id=document.id,
        ingestion_id=document.ingestion_id,
        source=SourceManifest(
            filename=document.filename,
            file_type=document.file_type,
            mime_type="application/octet-stream",
            size_bytes=document.size_bytes,
            sha256=document.sha256,
            stored_path=document.source_path,
        ),
        document_metadata={},
        elements=tuple(
            Element(
                element_id=row.id,
                type=row.element_type,
                order=row.element_order,
                source_location=SourceLocation(**row.source_location),
                content=row.content,
                asset=Asset(**row.asset) if row.asset else None,
                metadata=row.metadata_,
            )
            for row in elements
        ),
        relationships=tuple(
            Relationship(
                relationship_id=row.id,
                type=row.relationship_type,
                from_element_id=row.from_element_id,
                to_element_id=row.to_element_id,
                metadata=row.metadata_,
            )
            for row in relationships
        ),
        warnings=tuple(
            ExtractionWarning(
                warning_id=row.id,
                code=row.code,
                severity=row.severity,
                message=row.message,
                source_location=SourceLocation(**row.source_location),
                recoverable=row.recoverable,
            )
            for row in warnings
        ),
    )
