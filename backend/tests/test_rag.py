import hashlib
import io
import importlib.util
import math
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from PIL import Image

from backend.rag.errors import DocumentIngestionError
from backend.rag.storage.file_storage import FileStorage
from backend.rag.storage.metadata_storage import JsonMetadataStore
from backend.rag.types import VectorPoint
from backend.services.rag import RAGService

HAS_FITZ = importlib.util.find_spec("fitz") is not None
HAS_PPTX = importlib.util.find_spec("pptx") is not None
HAS_NEMO_GUARDRAILS = importlib.util.find_spec("nemoguardrails") is not None

if HAS_NEMO_GUARDRAILS:
    from fastapi.testclient import TestClient

    from backend.main import app


class FakeTextEmbedder:
    model_name = "fake-bge"
    model_version = "test"

    @staticmethod
    def _vector(text: str) -> list[float]:
        vector = [0.0] * 384
        for token in text.casefold().split():
            index = int(hashlib.sha256(token.encode()).hexdigest()[:8], 16) % 384
            vector[index] += 1.0
        return vector

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


class FakeImageEmbedder:
    model_name = "fake-clip"
    model_version = "test"

    @staticmethod
    def _vector(value: str) -> list[float]:
        vector = [0.0] * 512
        index = int(hashlib.sha256(value.encode()).hexdigest()[:8], 16) % 512
        vector[index] = 1.0
        return vector

    def embed_images(self, paths):
        return [self._vector(path) for path in paths]

    def embed_query(self, text):
        return self._vector(text)


class MemoryVectorStore:
    def __init__(self):
        self.points: dict[str, VectorPoint] = {}

    def ensure_collection(self):
        return None

    def upsert(self, points):
        for point in points:
            self.points[point.point_id] = point

    def search_text(self, vector, *, limit):
        return self._search(vector, "text", limit)

    def search_image(self, vector, *, limit):
        return self._search(vector, "image", limit)

    def delete_document(self, document_id):
        for point_id, point in list(self.points.items()):
            if point.payload["document_id"] == document_id:
                del self.points[point_id]

    def _search(self, vector, vector_name, limit):
        results = []
        for point in self.points.values():
            if point.vector_name != vector_name:
                continue
            score = _cosine(vector, point.vector)
            results.append(_Point(point.payload, score))
        results.sort(key=lambda item: item.score, reverse=True)
        return results[:limit]


class _Point:
    def __init__(self, payload, score):
        self.payload = payload
        self.score = score


class FakeAnswerModel:
    def __init__(self):
        self.messages: list[BaseMessage] | None = None

    def invoke(self, messages: list[BaseMessage], config=None) -> AIMessage:
        _ = config
        self.messages = messages
        return AIMessage(content="Solar panels reduce grid electricity use [S1].")


def _cosine(left, right):
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return sum(a * b for a, b in zip(left, right)) / (left_norm * right_norm)


def _pdf_bytes(text: str) -> bytes:
    import fitz

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    return buffer.getvalue()


def _image_bytes() -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGB", (120, 80), "white")
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _pptx_bytes() -> bytes:
    from pptx import Presentation

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.add_textbox(72, 72, 300, 60).text_frame.text = (
        "Solar project findings"
    )
    table = slide.shapes.add_table(
        2,
        2,
        72,
        180,
        300,
        100,
    ).table
    table.cell(0, 0).text = "Product"
    table.cell(0, 1).text = "Year"
    table.cell(1, 0).text = "Solar"
    table.cell(1, 1).text = "2024"
    slide.shapes.add_picture(io.BytesIO(_image_bytes()), 72, 320)
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _fake_pytesseract_module() -> ModuleType:
    pytesseract = ModuleType("pytesseract")
    pytesseract.Output = SimpleNamespace(DICT="dict")
    pytesseract.image_to_data = lambda *args, **kwargs: {
        "text": ["Solar", "panels", "reduce", "household", "electricity"],
        "conf": ["90", "88", "87", "86", "85"],
    }
    return pytesseract


class RAGServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.vector_store = MemoryVectorStore()
        file_storage = FileStorage(Path(self.temporary_directory.name))
        self.service = RAGService(
            storage_root=Path(self.temporary_directory.name),
            text_embedder=FakeTextEmbedder(),
            image_embedder=FakeImageEmbedder(),
            vector_store=self.vector_store,
            metadata_store=JsonMetadataStore(file_storage),
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF is not installed")
    def test_pdf_ingestion_preserves_page_and_searches_text(self):
        documents = self.service.ingest_documents(
            [
                (
                    "report.pdf",
                    _pdf_bytes(
                        "Solar panels reduce grid electricity use and preserve "
                        "the project findings."
                    ),
                )
            ]
        )

        passages = self.service.search("solar panels grid electricity", limit=3)

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].file_type, "pdf")
        self.assertEqual(passages[0].filename, "report.pdf")
        self.assertEqual(passages[0].page_number, 1)
        self.assertIn("Solar panels", passages[0].text)
        self.assertTrue(
            (Path(self.temporary_directory.name) / "uploads" / documents[0].id).exists()
        )

    @unittest.skipUnless(HAS_PPTX, "python-pptx is not installed")
    def test_pptx_ingestion_preserves_table_and_image_elements(self):
        documents = self.service.ingest_documents(
            [("presentation.pptx", _pptx_bytes())]
        )
        ir_document = self.service._metadata.get_document(documents[0].id)

        self.assertIsNotNone(ir_document)
        element_types = {element.type for element in ir_document.elements}
        self.assertIn("text", element_types)
        self.assertIn("table", element_types)
        self.assertIn("image", element_types)
        records = self.service.search_tables(
            identity="Solar",
            attribute="Year",
            value="2024",
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].page_number, 1)

    def test_standalone_image_ocr_is_linked_to_image(self):
        with patch.dict(
            sys.modules,
            {"pytesseract": _fake_pytesseract_module()},
        ):
            documents = self.service.ingest_documents(
                [("diagram.png", _image_bytes())]
            )

        ir_document = self.service._metadata.get_document(documents[0].id)
        image_results = self.service.search_images("solar diagram", limit=2)

        self.assertEqual(
            {element.type for element in ir_document.elements},
            {"image", "ocr"},
        )
        self.assertTrue(
            any(
                relationship.type == "ocr_of"
                for relationship in ir_document.relationships
            )
        )
        self.assertEqual(image_results[0].filename, "diagram.png")

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF is not installed")
    def test_duplicate_ingestion_is_idempotent(self):
        content = _pdf_bytes(
            "The project uses a local retrieval pipeline for document analysis."
        )

        first = self.service.ingest_documents([("report.pdf", content)])
        second = self.service.ingest_documents([("report.pdf", content)])

        self.assertEqual(first[0].id, second[0].id)
        self.assertEqual(len(self.service.list_documents()), 1)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF is not installed")
    def test_rejects_invalid_file_without_indexing(self):
        with self.assertRaises(DocumentIngestionError):
            self.service.ingest_documents(
                [("payload.pdf", b"not-a-pdf")]
            )

        self.assertEqual(self.service.list_documents(), [])

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF is not installed")
    def test_delete_removes_metadata_vectors_and_assets(self):
        documents = self.service.ingest_documents(
            [("report.pdf", _pdf_bytes("Local retrieval preserves source citations."))]
        )

        self.assertTrue(self.service.delete_document(documents[0].id))
        self.assertFalse(self.service.delete_document(documents[0].id))
        self.assertEqual(self.service.list_documents(), [])
        self.assertEqual(self.service.search("local retrieval"), [])


@unittest.skipUnless(HAS_NEMO_GUARDRAILS, "NeMo Guardrails is not installed")
class RAGAPITests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        file_storage = FileStorage(Path(self.temporary_directory.name))
        self.service = RAGService(
            storage_root=Path(self.temporary_directory.name),
            text_embedder=FakeTextEmbedder(),
            image_embedder=FakeImageEmbedder(),
            vector_store=MemoryVectorStore(),
            metadata_store=JsonMetadataStore(file_storage),
        )
        self.client = TestClient(app)
        self.database_patch = patch(
            "backend.api.rag.database_is_configured",
            return_value=False,
        )
        self.database_patch.start()
        self.addCleanup(self.database_patch.stop)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_upload_query_list_and_delete(self):
        answer_model = FakeAnswerModel()
        with patch("backend.api.rag._rag_service", self.service), patch(
            "backend.api.rag.create_chat_model",
            return_value=answer_model,
        ), patch.dict(
            sys.modules,
            {"pytesseract": _fake_pytesseract_module()},
        ):
            upload = self.client.post(
                "/api/rag/documents",
                files=[
                    (
                        "files",
                        (
                            "solar.png",
                            _image_bytes(),
                            "image/png",
                        ),
                    )
                ],
            )
            query = self.client.post(
                "/api/rag/query",
                json={"query": "How do solar panels help?", "top_k": 2},
            )
            listed = self.client.get("/api/rag/documents")
            document_id = upload.json()["documents"][0]["id"]
            deleted = self.client.delete(f"/api/rag/documents/{document_id}")

        self.assertEqual(upload.status_code, 201)
        self.assertEqual(query.status_code, 200)
        self.assertIn("[S1]", query.json()["answer"])
        self.assertEqual(query.json()["sources"][0]["filename"], "solar.png")
        self.assertIsInstance(answer_model.messages[-1], HumanMessage)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(deleted.status_code, 200)

    def test_image_query_endpoint_returns_asset_reference(self):
        with patch("backend.api.rag._rag_service", self.service):
            self.client.post(
                "/api/rag/documents",
                files=[
                    (
                        "files",
                        ("diagram.png", _image_bytes(), "image/png"),
                    )
                ],
            )
            response = self.client.post(
                "/api/rag/images/query",
                json={"query": "architecture diagram", "top_k": 2},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sources"][0]["filename"], "diagram.png")
        self.assertTrue(response.json()["sources"][0]["asset_path"])

    def test_upload_rejects_unsupported_document_type(self):
        with patch("backend.api.rag._rag_service", self.service):
            response = self.client.post(
                "/api/rag/documents",
                files=[
                    (
                        "files",
                        ("payload.exe", b"not supported", "application/octet-stream"),
                    )
                ],
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported file type", response.json()["detail"])

    def test_query_without_indexed_documents_skips_answer_model(self):
        with patch("backend.api.rag._rag_service", self.service), patch(
            "backend.api.rag.create_chat_model"
        ) as model:
            response = self.client.post(
                "/api/rag/query",
                json={"query": "Search the documents"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sources"], [])
        model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
