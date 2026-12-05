import json
import logging
import re
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Literal
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from backend.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

ObservationType = Literal["span", "agent", "tool", "guardrail"]

_current_metrics: ContextVar["RunMetrics | None"] = ContextVar(
    "research_agent_run_metrics", default=None
)
_REDACTED = "[redacted]"
_client_lock = threading.Lock()
_langfuse_client: Any | None = None
_langfuse_client_config: tuple[str, str, str | None, bool] | None = None
_langfuse_initialization_attempted = False


class RunMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_at = time.perf_counter()
        self._counts: dict[str, int | float] = {
            "incoming_user_requests": 1,
            "outgoing_llm_requests": 0,
            "llm_retries": 0,
            "incoming_llm_responses": 0,
            "failed_llm_calls": 0,
            "tool_invocations": 0,
            "failed_tool_calls": 0,
            "web_searches": 0,
            "failed_web_searches": 0,
            "web_search_results": 0,
            "outgoing_network_requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "execution_cost_usd": 0.0,
            "agent_iterations": 0,
            "failed_requests": 0,
        }
        self._has_token_usage = False
        self._has_cost = False
        self._node_path: list[str] = []
        self._transitions: list[str] = []
        self._decisions: list[str] = []
        self._previous_node: str | None = None
        self._node_by_run_id: dict[UUID, str] = {}

    def llm_request_started(self, *, retry: bool = False) -> None:
        with self._lock:
            self._counts["outgoing_llm_requests"] += 1
            self._counts["outgoing_network_requests"] += 1
            if retry:
                self._counts["llm_retries"] += 1

    def llm_response_received(self, response: LLMResult) -> None:
        usage = _extract_usage(response)
        with self._lock:
            self._counts["incoming_llm_responses"] += 1
            if usage is not None:
                self._has_token_usage = True
                self._counts["prompt_tokens"] += usage[0]
                self._counts["completion_tokens"] += usage[1]
                self._counts["total_tokens"] += usage[2]
                if usage[3] is not None:
                    self._has_cost = True
                    self._counts["execution_cost_usd"] += usage[3]

    def llm_call_failed(self) -> None:
        with self._lock:
            self._counts["failed_llm_calls"] += 1

    def tool_started(self) -> None:
        with self._lock:
            self._counts["tool_invocations"] += 1

    def tool_failed(self) -> None:
        with self._lock:
            self._counts["failed_tool_calls"] += 1

    def web_search_started(self) -> None:
        with self._lock:
            self._counts["web_searches"] += 1
            self._counts["outgoing_network_requests"] += 1

    def web_search_completed(self, result_count: int) -> None:
        with self._lock:
            self._counts["web_search_results"] += result_count

    def web_search_failed(self) -> None:
        with self._lock:
            self._counts["failed_web_searches"] += 1

    def node_started(self, run_id: UUID, node: str) -> None:
        with self._lock:
            self._node_by_run_id[run_id] = node
            self._node_path.append(node)
            if self._previous_node is not None:
                self._transitions.append(f"{self._previous_node}->{node}")
            self._previous_node = node
            if node == "assistant":
                self._counts["agent_iterations"] += 1

    def node_finished(self, run_id: UUID, outputs: Any) -> None:
        with self._lock:
            node = self._node_by_run_id.pop(run_id, None)
            if node != "assistant":
                return
            messages = outputs.get("messages") if isinstance(outputs, dict) else None
            last_message = messages[-1] if isinstance(messages, list) and messages else None
            tool_calls = getattr(last_message, "tool_calls", None) or []
            decision = "SEARCH" if any(
                call.get("name") == "web_search"
                for call in tool_calls
                if isinstance(call, dict)
            ) else "FINISH"
            self._decisions.append(decision)

    def request_failed(self) -> None:
        with self._lock:
            self._counts["failed_requests"] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            output = dict(self._counts)
            output["total_tokens"] = (
                output["total_tokens"] if self._has_token_usage else None
            )
            output["prompt_tokens"] = (
                output["prompt_tokens"] if self._has_token_usage else None
            )
            output["completion_tokens"] = (
                output["completion_tokens"] if self._has_token_usage else None
            )
            output["execution_cost_usd"] = (
                output["execution_cost_usd"] if self._has_cost else None
            )
            output["agent_node_path"] = list(self._node_path)
            output["node_transitions"] = list(self._transitions)
            output["agent_decisions"] = list(self._decisions)
            output["execution_time_ms"] = round(
                (time.perf_counter() - self._started_at) * 1000, 3
            )
            return output


class MetricsCallbackHandler(BaseCallbackHandler):
    def __init__(self, metrics: RunMetrics) -> None:
        self._metrics = metrics
        self._node_by_run_id: dict[UUID, str] = {}
        self._node_instances: set[tuple[Any, Any]] = set()
        self._failed_llm_parents: set[UUID] = set()
        self._lock = threading.Lock()

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[Any]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._start_llm_request(parent_run_id)

    def on_llm_start(
        self,
        serialized: dict[str, Any] | None,
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._start_llm_request(parent_run_id)

    def _start_llm_request(self, parent_run_id: UUID | None) -> None:
        retry = False
        if parent_run_id is not None:
            with self._lock:
                retry = parent_run_id in self._failed_llm_parents
                self._failed_llm_parents.discard(parent_run_id)
        self._metrics.llm_request_started(retry=retry)

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._metrics.llm_response_received(response)

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._metrics.llm_call_failed()
        if parent_run_id is not None:
            with self._lock:
                self._failed_llm_parents.add(parent_run_id)

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._metrics.tool_started()

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._metrics.tool_failed()

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        node = (metadata or {}).get("langgraph_node")
        if not isinstance(node, str) or node in {"__start__", "__end__"}:
            return
        node_instance = (
            (metadata or {}).get("langgraph_step"),
            (metadata or {}).get("langgraph_checkpoint_ns"),
        )
        with self._lock:
            if node_instance != (None, None) and node_instance in self._node_instances:
                return
            if node_instance != (None, None):
                self._node_instances.add(node_instance)
            self._node_by_run_id[run_id] = node
        self._metrics.node_started(run_id, node)

    def on_chain_end(
        self,
        outputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        with self._lock:
            is_node_run = run_id in self._node_by_run_id
        if is_node_run:
            self._metrics.node_finished(run_id, outputs)
            with self._lock:
                self._node_by_run_id.pop(run_id, None)


def _extract_usage(response: LLMResult) -> tuple[int, int, int, float | None] | None:
    usage: Any = None
    if isinstance(response.llm_output, dict):
        usage = response.llm_output.get("token_usage") or response.llm_output.get(
            "usage"
        )
    if not isinstance(usage, dict):
        for generation_list in response.generations:
            for generation in generation_list:
                message_usage = getattr(
                    getattr(generation, "message", None), "usage_metadata", None
                )
                if isinstance(message_usage, dict):
                    usage = message_usage
                    break
            if isinstance(usage, dict):
                break
    if not isinstance(usage, dict):
        return None

    prompt = _first_int(usage, "prompt_tokens", "input_tokens")
    completion = _first_int(usage, "completion_tokens", "output_tokens")
    total = _first_int(usage, "total_tokens")
    if total is None and prompt is None and completion is None:
        return None
    prompt = prompt or 0
    completion = completion or 0
    total = total if total is not None else prompt + completion
    cost = _first_number(usage, "cost", "estimated_cost", "cost_usd", "total_cost")
    return prompt, completion, total, cost


def _first_int(values: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = values.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _first_number(values: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = values.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


@contextmanager
def track_run_metrics(metrics: RunMetrics) -> Generator[None, None, None]:
    token: Token[RunMetrics | None] = _current_metrics.set(metrics)
    try:
        yield
    finally:
        _current_metrics.reset(token)


def current_run_metrics() -> RunMetrics | None:
    return _current_metrics.get()


def update_observation(observation: Any | None, **kwargs: Any) -> None:
    if observation is None:
        return
    if not get_settings().langfuse_capture_content:
        for key in ("input", "output"):
            if key in kwargs:
                kwargs[key] = _REDACTED
    try:
        observation.update(**kwargs)
    except Exception:
        logger.exception("Failed to update a Langfuse observation.")


def get_langfuse_client(settings: Settings | None = None) -> Any | None:
    global _langfuse_client, _langfuse_client_config
    global _langfuse_initialization_attempted

    settings = settings or get_settings()
    public_key = _secret_value(settings.langfuse_public_key)
    secret_key = _secret_value(settings.langfuse_secret_key)
    if not public_key and not secret_key:
        return None
    if not public_key or not secret_key:
        logger.warning(
            "Langfuse tracing is disabled; configure both LANGFUSE_PUBLIC_KEY "
            "and LANGFUSE_SECRET_KEY."
        )
        return None

    config = (
        public_key,
        secret_key,
        settings.langfuse_base_url or None,
        settings.langfuse_capture_content,
    )
    with _client_lock:
        if _langfuse_client is not None:
            return _langfuse_client
        if _langfuse_initialization_attempted and _langfuse_client_config == config:
            return None

        _langfuse_client_config = config
        _langfuse_initialization_attempted = True
        return _create_langfuse_client(settings, public_key, secret_key)


def _create_langfuse_client(
    settings: Settings, public_key: str, secret_key: str
) -> Any | None:
    global _langfuse_client
    try:
        from langfuse import Langfuse
        from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

        def mask_otel_spans(*, params: Any) -> Any:
            if settings.langfuse_capture_content:
                return None
            patches: dict[str, Any] = {}
            for identifier, span in params.spans.items():
                redactions = {
                    key: json.dumps(_REDACTED)
                    for key in (
                        "langfuse.observation.input",
                        "langfuse.observation.output",
                    )
                    if key in span.attributes
                }
                if redactions:
                    patches[identifier] = OtelSpanPatch(set_attributes=redactions)
            return MaskOtelSpansResult(span_patches=patches) if patches else None

        _langfuse_client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=settings.langfuse_base_url or None,
            mask_otel_spans=mask_otel_spans,
        )
        return _langfuse_client
    except Exception:
        logger.exception("Unable to initialize Langfuse; tracing is disabled.")
        return None


def initialize_langfuse() -> None:
    get_langfuse_client()


def shutdown_langfuse() -> None:
    client = get_langfuse_client()
    if client is None:
        return
    try:
        client.shutdown()
    except Exception:
        logger.exception("Failed to flush and shut down Langfuse.")


class RequestTrace:
    def __init__(
        self,
        *,
        message: str,
        session_id: str,
        model_name: str,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_id = session_id
        self.metrics = RunMetrics()
        self._metrics_callback = MetricsCallbackHandler(self.metrics)
        self._callbacks: list[BaseCallbackHandler] | None = None
        self._client = get_langfuse_client(self.settings)
        self._lock = threading.Lock()
        self._finished = False
        self._root: Any | None = None

        if self._client is None:
            return
        try:
            self._root = self._client.start_observation(
                name="research-agent.request",
                as_type="span",
                input=self._content({"message": message}),
                metadata={
                    "session_id": session_id,
                    "model_name": model_name,
                    "model_provider": "OpenRouter",
                    "agent": "langgraph-research-agent",
                },
            )
        except Exception:
            logger.exception("Unable to start Langfuse request trace.")

    def _content(self, value: Any) -> Any:
        return value if self.settings.langfuse_capture_content else _REDACTED

    @contextmanager
    def observation(
        self,
        name: str,
        *,
        input: Any = None,
        metadata: dict[str, Any] | None = None,
        as_type: ObservationType = "span",
    ) -> Generator[Any | None, None, None]:
        if self._client is None or self._root is None:
            yield None
            return

        manager: Any | None = None
        propagation: Any | None = None
        span: Any | None = None
        try:
            from langfuse import propagate_attributes

            propagation = propagate_attributes(
                trace_name="research-agent.request",
                session_id=self.session_id,
                tags=["research-agent"],
            )
            propagation.__enter__()
            manager = self._client.start_as_current_observation(
                name=name,
                as_type=as_type,
                trace_context={
                    "trace_id": self._root.trace_id,
                    "parent_span_id": self._root.id,
                },
                input=self._content(input),
                metadata=metadata,
            )
            span = manager.__enter__()
        except Exception:
            logger.exception("Unable to create Langfuse observation '%s'.", name)
            _safe_context_exit(manager, propagation, None, self.settings)
            yield None
            return

        try:
            yield span
        except BaseException as exc:
            _safe_context_exit(manager, propagation, exc, self.settings)
            raise
        else:
            _safe_context_exit(manager, propagation, None, self.settings)

    @property
    def callbacks(self) -> list[BaseCallbackHandler]:
        if self._callbacks is not None:
            return self._callbacks
        if self._client is None or self._root is None:
            self._callbacks = []
            return self._callbacks

        try:
            from langfuse.langchain import CallbackHandler

            settings = self.settings

            class SanitizingCallbackHandler(CallbackHandler):
                def on_llm_error(self, error: BaseException, **kwargs: Any) -> Any:
                    return super().on_llm_error(_safe_error(error, settings), **kwargs)

                def on_tool_error(self, error: BaseException, **kwargs: Any) -> Any:
                    return super().on_tool_error(_safe_error(error, settings), **kwargs)

                def on_chain_error(self, error: BaseException, **kwargs: Any) -> Any:
                    return super().on_chain_error(_safe_error(error, settings), **kwargs)

            self._callbacks = [
                SanitizingCallbackHandler(
                    public_key=_secret_value(self.settings.langfuse_public_key)
                ),
                self._metrics_callback,
            ]
        except Exception:
            logger.exception("Unable to create Langfuse callback handler.")
            self._callbacks = [self._metrics_callback]
        return self._callbacks

    def finish(
        self,
        *,
        output: Any = None,
        error: BaseException | None = None,
        status: str = "success",
    ) -> None:
        with self._lock:
            if self._finished:
                return
            self._finished = True

        if error is not None:
            self.metrics.request_failed()
        if self._root is None:
            return

        try:
            self._root.update(
                output=self._content(output),
                metadata={
                    **self.metrics.snapshot(),
                    "status": status,
                    "error_type": type(error).__name__ if error is not None else None,
                    "error_message": (
                        sanitize_error(error, self.settings)
                        if error is not None
                        else None
                    ),
                },
                level="ERROR" if error is not None else None,
                status_message=(
                    sanitize_error(error, self.settings) if error is not None else None
                ),
            )
        except Exception:
            logger.exception("Unable to update Langfuse request trace.")
        try:
            self._root.end()
        except Exception:
            logger.exception("Unable to close Langfuse request trace.")


def _safe_context_exit(
    observation_manager: Any | None,
    propagation_manager: Any | None,
    error: BaseException | None,
    settings: Settings | None = None,
) -> None:
    if error is None:
        error_info = (None, None, None)
    else:
        safe_error = _safe_error(error, settings)
        error_info = (type(safe_error), safe_error, safe_error.__traceback__)
    if observation_manager is not None:
        try:
            observation_manager.__exit__(*error_info)
        except Exception:
            logger.exception("Failed to close a Langfuse observation.")
    if propagation_manager is not None:
        try:
            propagation_manager.__exit__(*error_info)
        except Exception:
            logger.exception("Failed to restore Langfuse trace attributes.")


def _secret_value(value: Any) -> str:
    return value.get_secret_value().strip() if value is not None else ""


def _safe_error(
    error: BaseException, settings: Settings | None = None
) -> RuntimeError:
    settings = settings or get_settings()
    if not settings.langfuse_capture_content:
        return RuntimeError(type(error).__name__)

    message = f"{type(error).__name__}: {error}"
    for secret in (
        settings.openrouter_api_key,
        settings.tavily_api_key,
        settings.langfuse_secret_key,
    ):
        secret_value = _secret_value(secret)
        if secret_value:
            message = message.replace(secret_value, _REDACTED)
    message = re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)\S+", rf"\1{_REDACTED}", message)
    return RuntimeError(message)


def sanitize_error(error: BaseException, settings: Settings | None = None) -> str:
    return str(_safe_error(error, settings))


@contextmanager
def current_observation(
    name: str,
    *,
    input: Any = None,
    metadata: dict[str, Any] | None = None,
    as_type: ObservationType = "span",
) -> Generator[Any | None, None, None]:
    client = get_langfuse_client()
    if client is None:
        yield None
        return
    manager: Any | None = None
    span: Any | None = None
    settings = get_settings()
    try:
        manager = client.start_as_current_observation(
            name=name,
            as_type=as_type,
            input=input if settings.langfuse_capture_content else _REDACTED,
            metadata=metadata,
        )
        span = manager.__enter__()
    except Exception:
        logger.exception("Unable to create Langfuse observation '%s'.", name)
        _safe_context_exit(manager, None, None, settings)
        yield None
        return

    try:
        yield span
    except BaseException as exc:
        _safe_context_exit(manager, None, exc, settings)
        raise
    else:
        _safe_context_exit(manager, None, None, settings)
