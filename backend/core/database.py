from functools import lru_cache
from importlib import import_module
from typing import Iterator
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from backend.core.config import get_settings


class Base(DeclarativeBase):
    pass


class DatabaseNotConfiguredError(RuntimeError):
    pass


@lru_cache
def _create_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def get_engine() -> Engine | None:
    database_url = get_settings().database_url
    if database_url is None or not database_url.get_secret_value().strip():
        return None
    return _create_engine(database_url.get_secret_value())


def database_is_configured() -> bool:
    return get_engine() is not None


def get_database_session() -> Iterator[Session]:
    engine = get_engine()
    if engine is None:
        raise DatabaseNotConfiguredError(
            "Chat history is unavailable. Configure DATABASE_URL to enable it."
        )
    with Session(engine) as session:
        with session.begin():
            yield session


def initialize_database() -> None:
    engine = get_engine()
    if engine is None:
        return

    import_module("backend.models.chat_history")
    import_module("backend.models.rag")

    Base.metadata.create_all(bind=engine)
