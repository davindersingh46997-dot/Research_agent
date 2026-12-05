import json

from langchain_tavily import TavilySearch

from backend.core.config import get_settings
from backend.core.observability import (
    current_observation,
    current_run_metrics,
    sanitize_error,
    update_observation,
)


class SearchError(RuntimeError):
    """Raised when a configured web search cannot return usable results."""


class SearchSafetyError(SearchError):
    """Raised when search results fail prompt-injection validation."""


def search_with_tavily(query: str, model: TavilySearch | None = None) -> str:
    metrics = current_run_metrics()
    parameters = {
        "max_results": 5,
        "topic": "general",
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "search_depth": "basic",
    }
    with current_observation(
        "tavily.search_request",
        as_type="tool",
        input={"query": query, "parameters": parameters},
        metadata={"provider": "Tavily", "request_type": "web_search"},
    ) as observation:
        try:
            if model is None:
                settings = get_settings()
                api_key = (
                    settings.tavily_api_key.get_secret_value()
                    if settings.tavily_api_key is not None
                    else ""
                )
                if not api_key.strip():
                    raise SearchError("TAVILY_API_KEY is not configured.")

                model = TavilySearch(
                    tavily_api_key=api_key,
                    **parameters,
                )

            if metrics is not None:
                metrics.web_search_started()
            result = model.invoke({"query": query})
            if isinstance(result, str):
                response = result
            elif not isinstance(result, dict):
                raise SearchError("Tavily returned an unsupported search result.")
            elif "error" in result:
                raise SearchError("Tavily could not complete the search.")
            else:
                response = _serialize_clean_results(result)

            result_count = _get_result_count(response)
            if metrics is not None:
                metrics.web_search_completed(result_count)
            if observation is not None:
                update_observation(
                    observation,
                    output=_parse_result(response),
                    metadata={"result_count": result_count},
                )
            return response
        except Exception as exc:
            if metrics is not None:
                metrics.web_search_failed()
            if observation is not None:
                update_observation(
                    observation,
                    level="ERROR",
                    status_message=sanitize_error(exc),
                )
            raise


def _serialize_clean_results(result: dict) -> str:
    # Strip raw_content to avoid context window bloating and truncate oversized snippets
    if "results" in result and isinstance(result["results"], list):
        cleaned_results = []
        for item in result["results"]:
            if isinstance(item, dict):
                cleaned_item = {k: v for k, v in item.items() if k != "raw_content"}
                if "content" in cleaned_item and isinstance(cleaned_item["content"], str):
                    cleaned_item["content"] = cleaned_item["content"][:2000]
                cleaned_results.append(cleaned_item)
            else:
                cleaned_results.append(item)
        result = {k: v for k, v in result.items() if k != "results"}
        result["results"] = cleaned_results

    return json.dumps(result, ensure_ascii=False)


def _parse_result(response: str):
    try:
        return json.loads(response)
    except json.JSONDecodeError:
        return response


def _get_result_count(response: str) -> int:
    parsed = _parse_result(response)
    results = parsed.get("results") if isinstance(parsed, dict) else None
    return len(results) if isinstance(results, list) else 0
