import logging
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from backend.core.database import DatabaseNotConfiguredError, get_database_session
from backend.models.chat_history import ChatMessageRecord, ChatSession, new_session_id

logger = logging.getLogger(__name__)


class ChatHistoryUnavailableError(RuntimeError):
    pass


@contextmanager
def _session_scope() -> Generator[Session, None, None]:
    try:
        yield from get_database_session()
    except DatabaseNotConfiguredError as exc:
        raise ChatHistoryUnavailableError(str(exc)) from exc
    except SQLAlchemyError as exc:
        logger.exception("Chat history database operation failed.")
        raise ChatHistoryUnavailableError(
            "Chat history database is unavailable. Check DATABASE_URL and PostgreSQL."
        ) from exc


def _timestamp(value: datetime) -> str:
    return value.isoformat()


def _session_summary(session: ChatSession) -> dict[str, Any]:
    return {
        "session_id": session.session_id,
        "title": session.title,
        "is_saved": session.is_saved,
        "created_at": _timestamp(session.created_at),
        "updated_at": _timestamp(session.updated_at),
    }


def _message_record(message: ChatMessageRecord) -> dict[str, Any]:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "model": message.model,
        "sources": message.sources,
        "document_sources": message.document_sources,
        "confidence_score": message.confidence_score,
        "confidence_note": message.confidence_note,
        "created_at": _timestamp(message.created_at),
    }


def create_chat_session() -> dict[str, Any]:
    with _session_scope() as session:
        chat_session = ChatSession(session_id=new_session_id())
        session.add(chat_session)
        session.flush()
        return _session_summary(chat_session)


def list_chat_sessions(saved_only: bool = False) -> list[dict[str, Any]]:
    with _session_scope() as session:
        query = select(ChatSession).order_by(ChatSession.updated_at.desc())
        if saved_only:
            query = query.where(ChatSession.is_saved.is_(True))
        return [_session_summary(item) for item in session.scalars(query)]


def get_chat_session(session_id: str) -> dict[str, Any] | None:
    with _session_scope() as session:
        chat_session = session.scalar(
            select(ChatSession)
            .options(selectinload(ChatSession.messages))
            .where(ChatSession.session_id == session_id)
        )
        if chat_session is None:
            return None
        return {
            **_session_summary(chat_session),
            "messages": [_message_record(item) for item in chat_session.messages],
        }


def set_chat_session_saved(
    session_id: str, is_saved: bool
) -> dict[str, Any] | None:
    with _session_scope() as session:
        chat_session = session.get(ChatSession, session_id)
        if chat_session is None:
            return None
        chat_session.is_saved = is_saved
        chat_session.updated_at = datetime.now(timezone.utc)
        session.flush()
        return _session_summary(chat_session)


def delete_chat_session(session_id: str) -> bool:
    with _session_scope() as session:
        chat_session = session.get(ChatSession, session_id)
        if chat_session is None:
            return False
        session.delete(chat_session)
        return True


def get_recent_chat_messages(
    session_id: str, limit: int = 5
) -> list[BaseMessage]:
    with _session_scope() as session:
        query = (
            select(ChatMessageRecord.role, ChatMessageRecord.content)
            .where(ChatMessageRecord.session_id == session_id)
            .order_by(ChatMessageRecord.id.desc())
            .limit(limit)
        )
        records = list(session.execute(query))

    return [
        HumanMessage(content=content) if role == "user" else AIMessage(content=content)
        for role, content in reversed(records)
    ]


def save_chat_exchange(
    session_id: str,
    user_message: str,
    assistant_message: str,
    *,
    model: str | None = None,
    sources: list[dict[str, Any]] | None = None,
    document_sources: list[dict[str, Any]] | None = None,
    confidence_score: int | None = None,
    confidence_note: str | None = None,
) -> None:
    with _session_scope() as session:
        chat_session = session.get(ChatSession, session_id)
        if chat_session is None:
            chat_session = ChatSession(session_id=session_id)
            session.add(chat_session)
            session.flush()

        if chat_session.title == "New chat":
            chat_session.title = user_message.strip()[:120] or "New chat"
        chat_session.updated_at = datetime.now(timezone.utc)
        session.add_all(
            [
                ChatMessageRecord(
                    session_id=session_id,
                    role="user",
                    content=user_message,
                ),
                ChatMessageRecord(
                    session_id=session_id,
                    role="assistant",
                    content=assistant_message,
                    model=model,
                    sources=sources,
                    document_sources=document_sources,
                    confidence_score=confidence_score,
                    confidence_note=confidence_note,
                ),
            ]
        )
