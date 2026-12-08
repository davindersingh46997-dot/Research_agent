import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from nemoguardrails.exceptions import LLMCallException
from openai import OpenAIError
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.core.config import get_settings
from backend.core.database import database_is_configured
from backend.core.memory import ShortTermMemory
from backend.core.observability import RequestTrace, track_run_metrics
from backend.guardrails.research_scope import is_research_question
from backend.models.chat_model import (
    ChatActivity,
    ChatSources,
    create_chat_model,
    stream_chat_with_model,
)
from backend.services.search import SearchError, SearchSafetyError
from backend.services.chat_history import (
    ChatHistoryUnavailableError,
    create_chat_session,
    delete_chat_session,
    get_chat_session,
    get_recent_chat_messages,
    list_chat_sessions,
    save_chat_exchange,
    set_chat_session_saved,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])
_chat_memory = ShortTermMemory()


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = Field(default=None, max_length=128)


class SaveChatSessionRequest(BaseModel):
    is_saved: bool


class ChatStreamChunk(BaseModel):
    type: Literal["chunk"] = "chunk"
    content: str


class ChatStreamActivity(BaseModel):
    type: Literal["activity"] = "activity"
    activity: Literal["planning", "searching", "thinking"]


class SourceItem(BaseModel):
    title: str
    url: str
    snippet: str = ""
    quality_score: int = Field(ge=0, le=100)
    matched_queries: list[str]


class ChatStreamSources(BaseModel):
    type: Literal["sources"] = "sources"
    confidence_score: int = Field(ge=0, le=100)
    confidence_note: str
    sources: list[SourceItem]


class ChatStreamComplete(BaseModel):
    type: Literal["done"] = "done"
    session_id: str
    model: str


class ChatStreamError(BaseModel):
    type: Literal["error"] = "error"
    detail: str


def _encode_event(event: BaseModel) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _openrouter_error_detail(exc: OpenAIError) -> str:
    status_code = getattr(exc, "status_code", None)
    if status_code == 401:
        return "Invalid or expired OpenRouter API key."
    if status_code == 403:
        return (
            "OpenRouter denied this request. Check model permissions and "
            "account restrictions; some free models are limited to approved "
            "agentic harnesses."
        )
    if status_code == 404:
        return "The configured model was not found."
    if status_code == 429:
        return "OpenRouter rate limit or account quota exceeded."
    return "Failed to generate a response from OpenRouter."


@router.get("/health")
def chat_health() -> dict[str, str | bool]:
    settings = get_settings()
    return {
        "status": "healthy",
        "model": (settings.openrouter_model or "").strip() or "unconfigured",
        "tokenConfigured": bool(
            settings.openrouter_api_key
            and settings.openrouter_api_key.get_secret_value().strip()
        ),
        "searchConfigured": bool(
            settings.tavily_api_key
            and settings.tavily_api_key.get_secret_value().strip()
        ),
        "databaseConfigured": database_is_configured(),
    }


@router.get("/sessions")
def get_chat_sessions(saved_only: bool = False) -> list[dict[str, object]]:
    try:
        return list_chat_sessions(saved_only=saved_only)
    except ChatHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/sessions", status_code=201)
def post_chat_session() -> dict[str, object]:
    try:
        return create_chat_session()
    except ChatHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/sessions/{session_id}")
def get_chat_session_details(session_id: str) -> dict[str, object]:
    try:
        chat_session = get_chat_session(session_id)
    except ChatHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if chat_session is None:
        raise HTTPException(status_code=404, detail="Chat session was not found.")
    return chat_session


@router.patch("/sessions/{session_id}")
def update_chat_session(
    session_id: str, request: SaveChatSessionRequest
) -> dict[str, object]:
    try:
        chat_session = set_chat_session_saved(session_id, request.is_saved)
    except ChatHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if chat_session is None:
        raise HTTPException(status_code=404, detail="Chat session was not found.")
    return chat_session


@router.delete("/sessions/{session_id}")
def clear_session(session_id: str) -> dict[str, str | bool]:
    cleaned_id = session_id.strip()
    if not cleaned_id:
        raise HTTPException(status_code=400, detail="session_id cannot be empty.")
    if database_is_configured():
        try:
            deleted = delete_chat_session(cleaned_id)
        except ChatHistoryUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Chat session was not found.")
    _chat_memory.clear(cleaned_id)
    return {"success": True, "session_id": cleaned_id}


@router.post("")
async def send_chat_message(request: ChatRequest) -> StreamingResponse:
    message = request.message.strip()
    settings = get_settings()
    session_id = (request.session_id or "").strip() or str(uuid4())
    model_name = (settings.openrouter_model or "").strip() or "unconfigured"
    trace = RequestTrace(
        message=message,
        session_id=session_id,
        model_name=model_name,
        settings=settings,
    )
    if not message:
        trace.finish(output={"status": "rejected"}, status="rejected")
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    if len(message) > 20000:
        trace.finish(output={"status": "rejected"}, status="rejected")
        raise HTTPException(
            status_code=413,
            detail="Message is too long. Please shorten your inquiry to under 20,000 characters.",
        )

    if (
        settings.openrouter_api_key is None
        or not settings.openrouter_api_key.get_secret_value().strip()
        or not (settings.openrouter_model or "").strip()
    ):
        trace.finish(
            error=ValueError("OpenRouter model configuration is missing."),
            status="failed",
        )
        raise HTTPException(
            status_code=503,
            detail="Configure OPENROUTER_API_KEY and OPENROUTER_MODEL to use chat.",
        )

    history = _chat_memory.get_messages(session_id)
    if database_is_configured():
        try:
            history = await run_in_threadpool(
                get_recent_chat_messages, session_id
            )
        except ChatHistoryUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        with trace.observation(
            "request.validation",
            as_type="guardrail",
            input={"message": message},
            metadata={"stage": "input_guardrail"},
        ):
            is_allowed = await is_research_question(
                message, callbacks=trace.callbacks or None
            )
    except LLMCallException as exc:
        trace.finish(error=exc, status="failed")
        logger.warning("NeMo input guardrail failed. Provider status=%s", exc.status)
        raise HTTPException(
            status_code=503,
            detail="Unable to validate this message right now. Please try again later.",
        ) from exc
    except Exception as exc:
        trace.finish(error=exc, status="failed")
        raise

    if not is_allowed:
        trace.finish(output={"status": "rejected"}, status="rejected")
        raise HTTPException(
            status_code=422,
            detail=(
                "Only research and current-affairs questions are supported. "
                "Personal or unrelated requests are not allowed."
            ),
        )

    try:
        chat_model = create_chat_model()
    except Exception as exc:
        trace.finish(error=exc, status="failed")
        raise

    async def stream_response() -> AsyncIterator[str]:
        response_parts: list[str] = []
        response_sources: list[SourceItem] = []
        confidence_score: int | None = None
        confidence_note: str | None = None
        stream_error: BaseException | None = None
        trace_status = "failed"
        try:
            try:
                callbacks = trace.callbacks
                stream_options = (
                    {"callbacks": callbacks, "session_id": session_id}
                    if callbacks
                    else {}
                )
                with trace.observation(
                    "agent.execution",
                    as_type="agent",
                    input={"message": message},
                    metadata={
                        "model_name": model_name,
                        "model_provider": "OpenRouter",
                    },
                ):
                    with track_run_metrics(trace.metrics):
                        async for event in stream_chat_with_model(
                            message,
                            model=chat_model,
                            history=history,
                            **stream_options,
                        ):
                            if isinstance(event, ChatActivity):
                                yield _encode_event(
                                    ChatStreamActivity(activity=event.activity)
                                )
                            elif isinstance(event, ChatSources):
                                response_sources = [
                                    SourceItem(
                                        title=source.get("title", ""),
                                        url=source.get("url", ""),
                                        snippet=source.get("snippet", ""),
                                        quality_score=source.get(
                                            "quality_score", 0
                                        ),
                                        matched_queries=source.get(
                                            "matched_queries", []
                                        ),
                                    )
                                    for source in event.sources
                                ]
                                confidence_score = event.confidence_score
                                confidence_note = event.confidence_note
                                yield _encode_event(
                                    ChatStreamSources(
                                        confidence_score=event.confidence_score,
                                        confidence_note=event.confidence_note,
                                        sources=response_sources,
                                    )
                                )
                            else:
                                response_parts.append(event)
                                yield _encode_event(ChatStreamChunk(content=event))
            except asyncio.CancelledError as exc:
                stream_error = exc
                trace_status = "cancelled"
                raise
            except OpenAIError as exc:
                stream_error = exc
                status_code = getattr(exc, "status_code", None)
                logger.warning(
                    "OpenRouter streaming request failed. Type=%s, Status=%s",
                    type(exc).__name__,
                    status_code,
                )
                # HTTP status cannot be changed after streaming headers are sent.
                yield _encode_event(
                    ChatStreamError(detail=_openrouter_error_detail(exc))
                )
                return
            except SearchSafetyError as exc:
                stream_error = exc
                logger.warning("Tavily results failed prompt-injection validation.")
                yield _encode_event(
                    ChatStreamError(
                        detail="Web search results could not be verified and were discarded."
                    )
                )
                return
            except SearchError as exc:
                stream_error = exc
                logger.warning("Tavily search failed: %s", exc)
                yield _encode_event(
                    ChatStreamError(
                        detail="Web search failed. Check TAVILY_API_KEY and try again."
                    )
                )
                return
            except LLMCallException as exc:
                stream_error = exc
                logger.warning(
                    "NeMo search-content guardrail failed. Provider status=%s",
                    exc.status,
                )
                yield _encode_event(
                    ChatStreamError(
                        detail="Unable to verify web search results; no answer was generated."
                    )
                )
                return
            except (TypeError, ValueError) as exc:
                stream_error = exc
                logger.warning(
                    "OpenRouter returned an invalid stream. Type=%s",
                    type(exc).__name__,
                )
                yield _encode_event(
                    ChatStreamError(
                        detail="OpenRouter returned an invalid response. Check the configured model and try again."
                    )
                )
                return
            except Exception as exc:
                stream_error = exc
                logger.exception("Unexpected error in streaming response: %s", exc)
                yield _encode_event(
                    ChatStreamError(
                        detail="An unexpected error occurred while generating the response. Please try again."
                    )
                )
                return

            trace_status = "success"
            if database_is_configured():
                try:
                    await run_in_threadpool(
                        save_chat_exchange,
                        session_id,
                        message,
                        "".join(response_parts),
                        model=model_name,
                        sources=(
                            [source.model_dump() for source in response_sources]
                            or None
                        ),
                        confidence_score=confidence_score,
                        confidence_note=confidence_note,
                    )
                except ChatHistoryUnavailableError as exc:
                    stream_error = exc
                    trace_status = "failed"
                    yield _encode_event(ChatStreamError(detail=str(exc)))
                    return
            _chat_memory.add_exchange(session_id, message, "".join(response_parts))
            yield _encode_event(
                ChatStreamComplete(session_id=session_id, model=model_name)
            )
        finally:
            trace.finish(
                output={"final_answer": "".join(response_parts)},
                error=stream_error,
                status=trace_status,
            )

    return StreamingResponse(
        stream_response(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
