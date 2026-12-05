import asyncio
import json
import sys
import unittest
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from pydantic import SecretStr

from backend.core.config import Settings
from backend.core.observability import (
    MetricsCallbackHandler,
    RequestTrace,
    RunMetrics,
    _create_langfuse_client,
    current_observation,
    sanitize_error,
    track_run_metrics,
    update_observation,
)
from backend.services.search import SearchError, search_with_tavily


class ObservabilityTests(unittest.TestCase):
    def test_langfuse_content_capture_is_enabled_by_default(self):
        settings = Settings(_env_file=None)

        self.assertTrue(settings.langfuse_capture_content)

    def test_current_observation_redacts_content_when_disabled(self):
        class FakeClient:
            def __init__(self):
                self.start_args = None

            def start_as_current_observation(self, **kwargs):
                self.start_args = kwargs
                return nullcontext(None)

        client = FakeClient()
        settings = Settings(_env_file=None, langfuse_capture_content=False)
        with patch(
            "backend.core.observability.get_langfuse_client", return_value=client
        ), patch("backend.core.observability.get_settings", return_value=settings):
            with current_observation(
                "guardrails.input_scope",
                as_type="guardrail",
                input={"message": "private request"},
            ):
                pass

        self.assertEqual(client.start_args["as_type"], "guardrail")
        self.assertEqual(client.start_args["input"], "[redacted]")

    def test_update_observation_redacts_content_when_disabled(self):
        class FakeObservation:
            def __init__(self):
                self.updates = []

            def update(self, **kwargs):
                self.updates.append(kwargs)

        observation = FakeObservation()
        settings = Settings(_env_file=None, langfuse_capture_content=False)
        with patch("backend.core.observability.get_settings", return_value=settings):
            update_observation(
                observation,
                output={"results": [{"content": "private search result"}]},
                metadata={"result_count": 1},
            )

        self.assertEqual(observation.updates[0]["output"], "[redacted]")
        self.assertEqual(observation.updates[0]["metadata"], {"result_count": 1})

    def test_langchain_callback_handler_uses_active_context(self):
        class RecordingCallbackHandler:
            def __init__(self, **kwargs):
                self.init_kwargs = kwargs

        langfuse_module = ModuleType("langfuse")
        langfuse_module.__path__ = []
        langchain_module = ModuleType("langfuse.langchain")
        langchain_module.CallbackHandler = RecordingCallbackHandler
        client = SimpleNamespace(
            start_observation=lambda **kwargs: SimpleNamespace(
                id="observation-id", trace_id="trace-id"
            )
        )
        settings = Settings(
            _env_file=None,
            langfuse_public_key=SecretStr("test-public-key"),
            langfuse_secret_key=SecretStr("test-secret-key"),
        )

        with patch.dict(
            sys.modules,
            {
                "langfuse": langfuse_module,
                "langfuse.langchain": langchain_module,
            },
        ), patch(
            "backend.core.observability.get_langfuse_client", return_value=client
        ):
            trace = RequestTrace(
                message="question",
                session_id="session-1",
                model_name="provider/model",
                settings=settings,
            )
            callback = trace.callbacks[0]

        self.assertEqual(callback.init_kwargs, {"public_key": "test-public-key"})

    def test_langfuse_client_masks_callback_span_content_as_json(self):
        class FakePatch:
            def __init__(self, *, set_attributes):
                self.set_attributes = set_attributes

        class FakeMaskResult:
            def __init__(self, *, span_patches):
                self.span_patches = span_patches

        class FakeLangfuse:
            def __init__(self, **kwargs):
                self.mask_otel_spans = kwargs["mask_otel_spans"]

        langfuse_module = ModuleType("langfuse")
        langfuse_module.__path__ = []
        langfuse_module.Langfuse = FakeLangfuse
        types_module = ModuleType("langfuse.types")
        types_module.MaskOtelSpansResult = FakeMaskResult
        types_module.OtelSpanPatch = FakePatch
        settings = Settings(_env_file=None, langfuse_capture_content=False)

        with patch.dict(
            sys.modules,
            {
                "langfuse": langfuse_module,
                "langfuse.types": types_module,
            },
        ), patch("backend.core.observability._langfuse_client", None):
            client = _create_langfuse_client(settings, "public-key", "secret-key")
            result = client.mask_otel_spans(
                params=SimpleNamespace(
                    spans={
                        "span-id": SimpleNamespace(
                            attributes={
                                "langfuse.observation.input": '{"message":"private"}',
                                "langfuse.observation.output": '"private"',
                            }
                        )
                    }
                )
            )
            capturing_client = _create_langfuse_client(
                Settings(_env_file=None, langfuse_capture_content=True),
                "public-key",
                "secret-key",
            )
            captured_result = capturing_client.mask_otel_spans(
                params=SimpleNamespace(spans={})
            )

        self.assertEqual(
            result.span_patches["span-id"].set_attributes,
            {
                "langfuse.observation.input": json.dumps("[redacted]"),
                "langfuse.observation.output": json.dumps("[redacted]"),
            },
        )
        self.assertIsNone(captured_result)

    def test_metrics_callback_tracks_retries_usage_errors_and_graph_path(self):
        metrics = RunMetrics()
        callback = MetricsCallbackHandler(metrics)
        failed_call = uuid4()
        successful_call = uuid4()
        tool_call = uuid4()
        retry_parent = uuid4()

        callback.on_chat_model_start(
            {}, [[]], run_id=failed_call, parent_run_id=retry_parent
        )
        callback.on_llm_error(
            RuntimeError("provider timeout"),
            run_id=failed_call,
            parent_run_id=retry_parent,
        )
        callback.on_chat_model_start(
            {}, [[]], run_id=successful_call, parent_run_id=retry_parent
        )
        response = LLMResult(
            generations=[
                [ChatGeneration(message=AIMessage(content="done"))]
            ],
            llm_output={
                "token_usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 7,
                    "total_tokens": 19,
                    "cost": 0.0015,
                }
            },
        )
        callback.on_llm_end(response, run_id=successful_call)

        callback.on_tool_start(
            {"name": "web_search"}, '{"query":"latest"}', run_id=tool_call
        )
        callback.on_tool_error(RuntimeError("search failed"), run_id=tool_call)

        first_assistant = uuid4()
        tool_node = uuid4()
        second_assistant = uuid4()
        callback.on_chain_start(
            {}, {}, run_id=first_assistant, metadata={"langgraph_node": "assistant"}
        )
        callback.on_chain_end(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "web_search",
                                "args": {"query": "latest"},
                                "id": "tool-1",
                                "type": "tool_call",
                            }
                        ],
                    )
                ]
            },
            run_id=first_assistant,
        )
        callback.on_chain_start(
            {}, {}, run_id=tool_node, metadata={"langgraph_node": "tools"}
        )
        callback.on_chain_end({}, run_id=tool_node)
        callback.on_chain_start(
            {}, {}, run_id=second_assistant, metadata={"langgraph_node": "assistant"}
        )
        callback.on_chain_end(
            {"messages": [AIMessage(content="finished")]},
            run_id=second_assistant,
        )

        totals = metrics.snapshot()
        self.assertEqual(totals["outgoing_llm_requests"], 2)
        self.assertEqual(totals["llm_retries"], 1)
        self.assertEqual(totals["incoming_llm_responses"], 1)
        self.assertEqual(totals["failed_llm_calls"], 1)
        self.assertEqual(totals["tool_invocations"], 1)
        self.assertEqual(totals["failed_tool_calls"], 1)
        self.assertEqual(totals["prompt_tokens"], 12)
        self.assertEqual(totals["completion_tokens"], 7)
        self.assertEqual(totals["total_tokens"], 19)
        self.assertEqual(totals["execution_cost_usd"], 0.0015)
        self.assertEqual(totals["agent_iterations"], 2)
        self.assertEqual(totals["agent_node_path"], ["assistant", "tools", "assistant"])
        self.assertEqual(
            totals["node_transitions"], ["assistant->tools", "tools->assistant"]
        )
        self.assertEqual(totals["agent_decisions"], ["SEARCH", "FINISH"])

    def test_concurrent_searches_keep_counters_separate_and_record_failures(self):
        class FakeTavily:
            def invoke(self, request):
                if request["query"] == "failure":
                    raise SearchError("Tavily timeout")
                return {
                    "results": [
                        {"title": "First", "url": "https://example.com/1"},
                        {"title": "Second", "url": "https://example.com/2"},
                    ]
                }

        async def run_search(query):
            metrics = RunMetrics()
            with track_run_metrics(metrics):
                try:
                    await asyncio.to_thread(
                        search_with_tavily, query, model=FakeTavily()
                    )
                except SearchError:
                    pass
            return metrics.snapshot()

        async def run_both():
            return await asyncio.gather(
                run_search("success"),
                run_search("failure"),
            )

        with patch(
            "backend.services.search.current_observation",
            side_effect=lambda *args, **kwargs: nullcontext(None),
        ):
            success, failure = asyncio.run(run_both())

        self.assertEqual(success["web_searches"], 1)
        self.assertEqual(success["web_search_results"], 2)
        self.assertEqual(success["failed_web_searches"], 0)
        self.assertEqual(success["outgoing_network_requests"], 1)
        self.assertEqual(failure["web_searches"], 1)
        self.assertEqual(failure["web_search_results"], 0)
        self.assertEqual(failure["failed_web_searches"], 1)
        self.assertEqual(failure["outgoing_network_requests"], 1)

    def test_request_trace_redacts_content_and_finishes_once(self):
        class FakeObservation:
            id = "observation-id"
            trace_id = "trace-id"

            def __init__(self):
                self.updates = []
                self.end_count = 0

            def update(self, **kwargs):
                self.updates.append(kwargs)

            def end(self):
                self.end_count += 1

        class FakeClient:
            def __init__(self):
                self.observation = FakeObservation()
                self.start_args = None

            def start_observation(self, **kwargs):
                self.start_args = kwargs
                return self.observation

        settings = Settings(
            _env_file=None,
            langfuse_capture_content=False,
        )
        client = FakeClient()
        with patch(
            "backend.core.observability.get_langfuse_client", return_value=client
        ):
            trace = RequestTrace(
                message="private request",
                session_id="session-1",
                model_name="provider/model",
                settings=settings,
            )
            trace.finish(
                output={"final_answer": "private answer"},
                error=RuntimeError("provider failed"),
                status="failed",
            )
            trace.finish(status="success")

        self.assertEqual(client.start_args["input"], "[redacted]")
        self.assertEqual(client.observation.updates[0]["output"], "[redacted]")
        self.assertEqual(client.observation.updates[0]["metadata"]["status"], "failed")
        self.assertEqual(
            client.observation.updates[0]["metadata"]["failed_requests"], 1
        )
        self.assertEqual(
            client.observation.updates[0]["metadata"]["error_message"],
            "RuntimeError",
        )
        self.assertEqual(client.observation.end_count, 1)

    def test_request_trace_captures_message_and_response_by_default(self):
        class FakeObservation:
            id = "observation-id"
            trace_id = "trace-id"

            def __init__(self):
                self.updates = []

            def update(self, **kwargs):
                self.updates.append(kwargs)

            def end(self):
                pass

        class FakeClient:
            def __init__(self):
                self.observation = FakeObservation()
                self.start_args = None

            def start_observation(self, **kwargs):
                self.start_args = kwargs
                return self.observation

        client = FakeClient()
        with patch(
            "backend.core.observability.get_langfuse_client", return_value=client
        ):
            trace = RequestTrace(
                message="user question",
                session_id="session-1",
                model_name="provider/model",
                settings=Settings(_env_file=None),
            )
            trace.finish(output={"final_answer": "model response"})

        self.assertEqual(client.start_args["input"], {"message": "user question"})
        self.assertEqual(
            client.observation.updates[0]["output"],
            {"final_answer": "model response"},
        )

    def test_error_sanitization_removes_configured_secrets(self):
        settings = Settings(
            _env_file=None,
            openrouter_api_key=SecretStr("sensitive-openrouter-key"),
            langfuse_capture_content=True,
        )
        with patch("backend.core.observability.get_settings", return_value=settings):
            message = sanitize_error(
                RuntimeError("request failed with sensitive-openrouter-key")
            )

        self.assertNotIn("sensitive-openrouter-key", message)
        self.assertIn("[redacted]", message)


if __name__ == "__main__":
    unittest.main()
