import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from fastapi.testclient import TestClient

from backend.main import app
from backend.services.rag import (
    DocumentIngestionError,
    RAGService,
)


class FakeEmbeddingModel:
    @staticmethod
    def _vector(text: str) -> list[float]:
        import hashlib
        import re

        vector = [0.0] * 64
        for token in re.findall(r"\w+", text.lower()):
            index = int(hashlib.sha256(token.encode()).hexdigest()[:8], 16) % len(
                vector
            )
            vector[index] += 1
        return vector

    def embed(self, documents):
        return [self._vector(document) for document in documents]

    def query_embed(self, query):
        if isinstance(query, str):
            return [self._vector(query)]
        return [self._vector(item) for item in query]


class FakeAnswerModel:
    def __init__(self):
        self.messages: list[BaseMessage] | None = None

    def invoke(self, messages: list[BaseMessage], config=None) -> AIMessage:
        _ = config
        self.messages = messages
        return AIMessage(content="Solar panels reduce grid electricity use [S1].")


class RAGServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.service = RAGService(
            Path(self.temporary_directory.name) / "index.sqlite3",
            embedding_model=FakeEmbeddingModel(),
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_ingests_and_hybrid_searches_multiple_files_persistently(self):
        documents = self.service.ingest_documents(
            [
                (
                    "solar-notes.txt",
                    b"Solar panels convert sunlight into electricity for homes.",
                ),
                (
                    "ocean-notes.md",
                    b"Ocean currents move heat through the climate system.",
                ),
            ]
        )

        results = self.service.search("solar electricity", limit=3)
        cross_document_results = self.service.search(
            "solar electricity and ocean currents climate",
            limit=10,
        )
        listed = self.service.list_documents()

        self.assertEqual(len(documents), 2)
        self.assertEqual(len(listed), 2)
        self.assertEqual(results[0].filename, "solar-notes.txt")
        self.assertIn("Solar panels", results[0].text)
        self.assertGreater(results[0].retrieval_score, 0)
        self.assertEqual(
            {passage.filename for passage in cross_document_results},
            {"solar-notes.txt", "ocean-notes.md"},
        )

        reopened = RAGService(
            Path(self.temporary_directory.name) / "index.sqlite3",
            embedding_model=FakeEmbeddingModel(),
        )
        self.assertEqual(len(reopened.search("solar electricity")), 2)

    def test_docx_extraction_includes_paragraphs_and_tables(self):
        document = Document()
        document.add_paragraph("Project findings are confidential.")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Metric"
        table.cell(0, 1).text = "Value"
        buffer = io.BytesIO()
        document.save(buffer)

        indexed = self.service.ingest_documents(
            [("findings.docx", buffer.getvalue())]
        )

        passages = self.service.search("Metric Value")
        self.assertEqual(indexed[0].file_type, "docx")
        self.assertTrue(any("Project findings" in item.text for item in passages))
        self.assertTrue(any("Metric | Value" in item.text for item in passages))

    def test_pdf_chunks_keep_unique_indexes_and_page_citations(self):
        pages = [
            (1, "archive details " * 250),
            (2, "Solar energy answer appears on page two."),
        ]
        with patch("backend.services.rag._extract_pdf_pages", return_value=pages):
            indexed = self.service.ingest_documents([("report.pdf", b"%PDF-test")])

        passages = self.service.search("solar page two")

        self.assertEqual(indexed[0].chunk_count, 4)
        self.assertEqual(passages[0].filename, "report.pdf")
        self.assertEqual(passages[0].page_number, 2)

    def test_rejects_bad_file_without_partially_indexing_upload(self):
        with self.assertRaises(DocumentIngestionError):
            self.service.ingest_documents(
                [
                    ("valid.txt", b"This file would otherwise be indexed."),
                    ("unsupported.exe", b"not supported"),
                ]
            )

        self.assertEqual(self.service.list_documents(), [])

    def test_delete_document_removes_its_chunks_from_search(self):
        documents = self.service.ingest_documents(
            [("solar.txt", b"Solar energy produces clean electricity.")]
        )

        self.assertTrue(self.service.delete_document(documents[0].id))
        self.assertFalse(self.service.delete_document(documents[0].id))
        self.assertEqual(self.service.search("solar energy"), [])


class RAGAPITests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.service = RAGService(
            Path(self.temporary_directory.name) / "index.sqlite3",
            embedding_model=FakeEmbeddingModel(),
        )
        self.client = TestClient(app)
        self.database_patch = patch(
            "backend.api.rag.database_is_configured", return_value=False
        )
        self.database_patch.start()
        self.addCleanup(self.database_patch.stop)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_upload_and_query_returns_grounded_answer_and_source_passages(self):
        answer_model = FakeAnswerModel()
        with patch("backend.api.rag._rag_service", self.service), patch(
            "backend.api.rag.create_chat_model", return_value=answer_model
        ):
            upload_response = self.client.post(
                "/api/rag/documents",
                files=[
                    ("files", ("solar.txt", b"Solar panels make household power.", "text/plain")),
                    ("files", ("other.md", b"Ocean currents affect climate.", "text/markdown")),
                ],
            )
            query_response = self.client.post(
                "/api/rag/query",
                json={"query": "How do solar panels help?", "top_k": 2},
            )
            list_response = self.client.get("/api/rag/documents")
            document_id = upload_response.json()["documents"][0]["id"]
            delete_response = self.client.delete(
                f"/api/rag/documents/{document_id}"
            )

        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(len(upload_response.json()["documents"]), 2)
        self.assertEqual(query_response.status_code, 200)
        result = query_response.json()
        self.assertIn("[S1]", result["answer"])
        self.assertEqual(result["sources"][0]["filename"], "solar.txt")
        self.assertEqual(result["sources"][0]["source_id"], "S1")
        self.assertIsInstance(answer_model.messages[-1], HumanMessage)
        self.assertIn("Solar panels make household power.", answer_model.messages[-1].content)
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(len(list_response.json()["documents"]), 2)
        self.assertEqual(delete_response.status_code, 200)

    def test_upload_rejects_unsupported_document_type(self):
        with patch("backend.api.rag._rag_service", self.service):
            response = self.client.post(
                "/api/rag/documents",
                files=[("files", ("payload.exe", b"not a document", "application/octet-stream"))],
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported file type", response.json()["detail"])

    def test_query_without_indexed_documents_skips_model_call(self):
        with patch("backend.api.rag._rag_service", self.service), patch(
            "backend.api.rag.create_chat_model"
        ) as mock_model:
            response = self.client.post(
                "/api/rag/query", json={"query": "Search the documents"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sources"], [])
        mock_model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
