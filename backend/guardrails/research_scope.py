import asyncio
import json
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables.config import set_config_context
from nemoguardrails import LLMRails, RailsConfig
from nemoguardrails.integrations.langchain.llm_adapter import LangChainLLMAdapter
from nemoguardrails.rails.llm.options import RailStatus, RailType

from backend.core.observability import current_observation, update_observation

_CONFIG_DIRECTORY = Path(__file__).resolve().parent
_SEARCH_CONTENT_CONFIG_DIRECTORY = _CONFIG_DIRECTORY / "search_content"
_SEARCH_CONTENT_CHUNK_SIZE = 6000
_SEARCH_CONTENT_CHUNK_STEP = 5600


def _build_guardrails(
    model: BaseChatModel, config_directory: Path = _CONFIG_DIRECTORY
) -> LLMRails:
    config = RailsConfig.from_path(str(config_directory))
    return LLMRails(config, llm=LangChainLLMAdapter(model))


@lru_cache
def _get_guardrail_model() -> BaseChatModel:
    from backend.models.chat_model import create_chat_model

    return create_chat_model()


@lru_cache
def _get_guardrails() -> LLMRails:
    return _build_guardrails(_get_guardrail_model())


@lru_cache
def _get_search_content_guardrails() -> LLMRails:
    return _build_guardrails(
        _get_guardrail_model(), _SEARCH_CONTENT_CONFIG_DIRECTORY
    )


async def is_research_question(
    message: str,
    callbacks: Sequence[BaseCallbackHandler] | None = None,
) -> bool:
    with current_observation(
        "guardrails.input_scope",
        as_type="guardrail",
        input={"message": message},
        metadata={"rail": "input_scope"},
    ) as observation:
        result = await _check_async(
            _get_guardrails(),
            [{"role": "user", "content": message}],
            callbacks=callbacks,
            rail_types=[RailType.INPUT],
        )
        is_allowed = (
            result.status is RailStatus.PASSED and result.content == message
        )
        if observation is not None:
            update_observation(
                observation,
                output={"status": result.status.value, "allowed": is_allowed}
            )
        return is_allowed


async def is_search_content_safe(
    content: str,
    callbacks: Sequence[BaseCallbackHandler] | None = None,
) -> bool:
    guardrails = _get_search_content_guardrails()
    chunks = _search_content_chunks(content)
    if not chunks:
        return True

    with current_observation(
        "guardrails.search_content",
        as_type="guardrail",
        input={"content": content},
        metadata={"chunk_count": len(chunks)},
    ) as observation:
        async def check_chunk(chunk: str) -> bool:
            serialized_chunk = json.dumps(chunk, ensure_ascii=False)
            result = await _check_async(
                guardrails,
                [{"role": "user", "content": serialized_chunk}],
                callbacks=callbacks,
                rail_types=[RailType.INPUT],
            )
            return (
                result.status is RailStatus.PASSED
                and result.content == serialized_chunk
            )

        results = await asyncio.gather(*(check_chunk(chunk) for chunk in chunks))
        is_safe = all(results)
        if observation is not None:
            update_observation(observation, output={"safe": is_safe})
        return is_safe


def is_search_content_safe_sync(
    content: str,
    callbacks: Sequence[BaseCallbackHandler] | None = None,
) -> bool:
    guardrails = _get_search_content_guardrails()
    chunks = _search_content_chunks(content)
    with current_observation(
        "guardrails.search_content",
        as_type="guardrail",
        input={"content": content},
        metadata={"chunk_count": len(chunks)},
    ) as observation:
        for chunk in chunks:
            serialized_chunk = json.dumps(chunk, ensure_ascii=False)
            result = _check_sync(
                guardrails,
                [{"role": "user", "content": serialized_chunk}],
                callbacks=callbacks,
                rail_types=[RailType.INPUT],
            )
            if (
                result.status is not RailStatus.PASSED
                or result.content != serialized_chunk
            ):
                if observation is not None:
                    update_observation(observation, output={"safe": False})
                return False
        if observation is not None:
            update_observation(observation, output={"safe": True})
        return True


async def _check_async(
    guardrails: LLMRails,
    messages: list[dict[str, str]],
    *,
    callbacks: Sequence[BaseCallbackHandler] | None,
    rail_types: list[RailType],
):
    if not callbacks:
        return await guardrails.check_async(messages, rail_types=rail_types)
    with set_config_context({"callbacks": list(callbacks)}) as context:
        task = context.run(
            asyncio.create_task,
            guardrails.check_async(messages, rail_types=rail_types),
        )
        return await task


def _check_sync(
    guardrails: LLMRails,
    messages: list[dict[str, str]],
    *,
    callbacks: Sequence[BaseCallbackHandler] | None,
    rail_types: list[RailType],
):
    if not callbacks:
        return guardrails.check(messages, rail_types=rail_types)
    with set_config_context({"callbacks": list(callbacks)}) as context:
        return context.run(
            guardrails.check, messages, rail_types=rail_types
        )


def _search_content_chunks(content: str) -> list[str]:
    if not content:
        return [content]
    return [
        content[start : start + _SEARCH_CONTENT_CHUNK_SIZE]
        for start in range(0, len(content), _SEARCH_CONTENT_CHUNK_STEP)
    ]
