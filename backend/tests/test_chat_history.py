import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from backend.core.database import Base
from backend.main import app
from backend.services.chat_history import (
    create_chat_session,
    delete_chat_session,
    get_chat_session,
    get_recent_chat_messages,
    list_chat_sessions,
    save_chat_exchange,
    set_chat_session_saved,
)


class ChatHistoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.engine_patch = patch(
            "backend.core.database.get_engine", return_value=self.engine
        )
        self.engine_patch.start()

    def tearDown(self):
        self.engine_patch.stop()
        self.engine.dispose()

    def test_create_save_load_and_update_chat_session(self):
        session = create_chat_session()
        save_chat_exchange(
            session["session_id"],
            "What is new in climate research?",
            "A research summary.",
            model="test-model",
            sources=[{"title": "Example", "url": "https://example.com"}],
            confidence_score=80,
            confidence_note="Strong evidence.",
        )

        details = get_chat_session(session["session_id"])
        self.assertIsNotNone(details)
        self.assertEqual(details["title"], "What is new in climate research?")
        self.assertEqual(
            [message["role"] for message in details["messages"]],
            ["user", "assistant"],
        )
        self.assertEqual(details["messages"][1]["model"], "test-model")
        self.assertEqual(details["messages"][1]["sources"][0]["title"], "Example")
        self.assertEqual(details["messages"][1]["confidence_score"], 80)

        saved = set_chat_session_saved(session["session_id"], True)
        self.assertTrue(saved["is_saved"])
        self.assertEqual(len(list_chat_sessions(saved_only=True)), 1)

    def test_recent_messages_preserve_turn_order_and_delete_removes_transcript(self):
        session = create_chat_session()
        save_chat_exchange(session["session_id"], "Question", "Answer")

        history = get_recent_chat_messages(session["session_id"])
        self.assertIsInstance(history[0], HumanMessage)
        self.assertEqual(history[0].content, "Question")
        self.assertIsInstance(history[1], AIMessage)
        self.assertEqual(history[1].content, "Answer")

        self.assertTrue(delete_chat_session(session["session_id"]))
        self.assertIsNone(get_chat_session(session["session_id"]))
        self.assertEqual(
            get_recent_chat_messages(session["session_id"]),
            [],
        )

    def test_save_exchange_creates_session_for_existing_chat_api_clients(self):
        session_id = "legacy-client-session"
        save_chat_exchange(session_id, "Question", "Answer")

        details = get_chat_session(session_id)
        self.assertEqual(details["session_id"], session_id)
        self.assertEqual(len(details["messages"]), 2)

    def test_chat_session_crud_routes(self):
        client = TestClient(app)
        with patch("backend.api.chat.database_is_configured", return_value=True):
            created = client.post("/api/chat/sessions")
            session_id = created.json()["session_id"]
            listed = client.get("/api/chat/sessions")
            saved = client.patch(
                f"/api/chat/sessions/{session_id}",
                json={"is_saved": True},
            )
            details = client.get(f"/api/chat/sessions/{session_id}")
            deleted = client.delete(f"/api/chat/sessions/{session_id}")
            missing = client.delete(f"/api/chat/sessions/{session_id}")

        self.assertEqual(created.status_code, 201)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()[0]["session_id"], session_id)
        self.assertTrue(saved.json()["is_saved"])
        self.assertEqual(details.json()["messages"], [])
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(missing.status_code, 404)
        self.assertIsNone(get_chat_session(session_id))


if __name__ == "__main__":
    unittest.main()
