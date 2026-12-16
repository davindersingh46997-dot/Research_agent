import tempfile
import unittest
import importlib.util
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.core.database import Base
from backend.models.rag import RagChunk
from backend.rag.ingestion.chunking.chunker import Chunker
from backend.rag.errors import ExtractionError
from backend.rag.ingestion.normalization.normalizer import Normalizer
from backend.rag.storage.file_storage import FileStorage
from backend.rag.storage.metadata_storage import (
    JsonMetadataStore,
    PostgresMetadataStore,
)
from backend.rag.types import (
    Asset,
    Element,
    ExtractionWarning,
    IRDocument,
    Relationship,
    SourceLocation,
    SourceManifest,
    VectorPoint,
)
from backend.rag.vector_store.qdrant_store import QdrantStore

HAS_QDRANT = importlib.util.find_spec("qdrant_client") is not None


def _ir_document() -> IRDocument:
    document_id = str(uuid4())
    image_asset = Asset(
        asset_id=str(uuid4()),
        asset_type="image",
        mime_type="image/png",
        path="/tmp/image.png",
        sha256="abc",
        width=100,
        height=100,
    )
    image = Element(
        element_id=str(uuid4()),
        type="image",
        order=1,
        source_location=SourceLocation(page_number=1),
        content=None,
        asset=image_asset,
        metadata={"extraction_method": "test"},
    )
    ocr = Element(
        element_id=str(uuid4()),
        type="ocr",
        order=2,
        source_location=SourceLocation(page_number=1),
        content="Solar energy diagram",
        asset=None,
        metadata={"extraction_method": "test"},
    )
    table = Element(
        element_id=str(uuid4()),
        type="table",
        order=3,
        source_location=SourceLocation(page_number=1),
        content={
            "headers": ["Product", "Year"],
            "rows": [["Solar", "2024"]],
        },
        asset=None,
        metadata={"table_index": 0},
    )
    return IRDocument(
        schema_version="rag_ir_v1",
        document_id=document_id,
        ingestion_id=str(uuid4()),
        source=SourceManifest(
            filename="sample.pdf",
            file_type="pdf",
            mime_type="application/pdf",
            size_bytes=100,
            sha256="def",
            stored_path="/tmp/sample.pdf",
        ),
        document_metadata={"page_count": 1},
        elements=(image, ocr, table),
        relationships=(
            Relationship(
                relationship_id=str(uuid4()),
                type="ocr_of",
                from_element_id=ocr.element_id,
                to_element_id=image.element_id,
            ),
        ),
        warnings=(
            ExtractionWarning(
                warning_id=str(uuid4()),
                code="TEST_WARNING",
                severity="warning",
                message="Test warning",
                source_location=SourceLocation(page_number=1),
            ),
        ),
    )


class RAGComponentTests(unittest.TestCase):
    def test_chunker_preserves_table_image_and_source_provenance(self):
        document = _ir_document()

        chunks = Chunker().chunk(document)

        modalities = {chunk.modality for chunk in chunks}
        self.assertEqual(modalities, {"text", "table", "image"})
        table = next(chunk for chunk in chunks if chunk.modality == "table")
        image = next(chunk for chunk in chunks if chunk.modality == "image")
        self.assertIn("Product=Solar", table.content)
        self.assertEqual(table.page_number, 1)
        self.assertEqual(image.asset_path, "/tmp/image.png")
        self.assertIn(document.elements[1].element_id, image.element_ids)

    def test_normalizer_rejects_image_without_asset(self):
        document = _ir_document()
        invalid = document.elements[0]
        invalid = Element(
            element_id=invalid.element_id,
            type="image",
            order=invalid.order,
            source_location=invalid.source_location,
            content=None,
            asset=None,
            metadata=invalid.metadata,
        )
        from backend.rag.ingestion.extractors.base import ExtractionResult

        with self.assertRaises(ExtractionError):
            Normalizer().normalize(
                document.source,
                document.document_id,
                document.ingestion_id,
                ExtractionResult(
                    elements=(invalid,),
                    relationships=(),
                    warnings=(),
                    document_metadata={},
                ),
            )

    def test_json_metadata_roundtrip_and_table_search(self):
        with tempfile.TemporaryDirectory() as directory:
            files = FileStorage(directory)
            store = JsonMetadataStore(files)
            document = _ir_document()
            chunks = Chunker().chunk(document)

            store.save_document(
                document,
                chunks,
                status="completed",
                ingestion_id=document.ingestion_id,
                warnings=[warning.to_dict() for warning in document.warnings],
            )

            records = store.search_tables(
                identity="Solar",
                attribute="Year",
                value="2024",
                limit=10,
            )
            restored = store.get_document(document.document_id)

            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].identity_value, "Solar")
            self.assertEqual(restored.document_id, document.document_id)
            self.assertEqual(len(restored.relationships), 1)
            self.assertEqual(len(store.list_documents()), 1)

    def test_sqlalchemy_metadata_roundtrip(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        store = PostgresMetadataStore(engine)
        document = _ir_document()
        chunks = Chunker().chunk(document)

        store.save_document(
            document,
            chunks,
            status="completed",
            ingestion_id=document.ingestion_id,
            warnings=[warning.to_dict() for warning in document.warnings],
        )

        records = store.search_tables(
            identity="Solar",
            attribute="Year",
            value="2024",
            limit=10,
        )
        restored = store.get_document(document.document_id)

        self.assertEqual(len(records), 1)
        self.assertEqual(restored.document_id, document.document_id)
        self.assertEqual(len(restored.relationships), 1)
        self.assertEqual(len(store.list_documents()), 1)

    def test_sqlalchemy_metadata_strips_nul_characters(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        store = PostgresMetadataStore(engine)
        document = _ir_document()
        elements = list(document.elements)
        elements[1] = replace(
            elements[1],
            content="Solar\x00 energy diagram",
            metadata={"nested": ["metadata\x00value"]},
        )
        document = replace(
            document,
            source=replace(document.source, filename="sample\x00.pdf"),
            elements=tuple(elements),
        )
        chunks = [
            replace(chunk, content=f"{chunk.content}\x00tail")
            if chunk.modality == "text" and chunk.content is not None
            else chunk
            for chunk in Chunker().chunk(document)
        ]

        store.save_document(
            document,
            chunks,
            status="completed",
            ingestion_id=document.ingestion_id,
            warnings=[warning.to_dict() for warning in document.warnings],
        )

        restored = store.get_document(document.document_id)
        restored_element = next(
            element
            for element in restored.elements
            if element.element_id == elements[1].element_id
        )
        with Session(engine) as session:
            text_chunk = session.scalar(
                select(RagChunk).where(RagChunk.modality == "text")
            )

        self.assertEqual(restored.source.filename, "sample.pdf")
        self.assertEqual(restored_element.content, "Solar energy diagram")
        self.assertEqual(
            restored_element.metadata,
            {"nested": ["metadatavalue"]},
        )
        self.assertTrue(text_chunk.content.endswith("tail"))
        self.assertNotIn("\x00", text_chunk.content)

    @unittest.skipUnless(HAS_QDRANT, "qdrant-client is not installed")
    def test_qdrant_named_vectors_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = QdrantStore(Path(directory) / "qdrant")
            store.ensure_collection()
            store.upsert(
                [
                    VectorPoint(
                        point_id="2b12f98f-a076-4cb7-82d4-b30991b736e4",
                        vector_name="text",
                        vector=[1.0] + [0.0] * 383,
                        payload={
                            "document_id": "document",
                            "element_id": "element",
                            "chunk_id": "chunk",
                            "filename": "report.pdf",
                            "content": "Solar report",
                            "page_number": 1,
                        },
                    ),
                    VectorPoint(
                        point_id="7fe008bc-30d9-4755-88db-aa8617756f5b",
                        vector_name="image",
                        vector=[1.0] + [0.0] * 511,
                        payload={
                            "document_id": "document",
                            "element_id": "image",
                            "filename": "image.png",
                            "asset_path": "/tmp/image.png",
                        },
                    ),
                ]
            )

            text_points = store.search_text(
                [1.0] + [0.0] * 383,
                limit=1,
            )
            image_points = store.search_image(
                [1.0] + [0.0] * 511,
                limit=1,
            )

            self.assertEqual(text_points[0].payload["content"], "Solar report")
            self.assertEqual(image_points[0].payload["asset_path"], "/tmp/image.png")


if __name__ == "__main__":
    unittest.main()
