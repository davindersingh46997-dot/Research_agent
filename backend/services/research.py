import ipaddress
import json
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_MAX_FOLLOW_UP_QUERIES = 2
_MIN_RESEARCH_QUESTIONS = 2
_MAX_RESEARCH_QUESTIONS = 5
_MAX_SOURCES = 12
_TRUSTED_PUBLISHERS = {
    "apnews.com",
    "bbc.com",
    "nature.com",
    "nejm.org",
    "reuters.com",
    "science.org",
    "who.int",
}
_TRACKING_PARAMETERS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
}
CONFIDENCE_NOTE = (
    "Heuristic based on source URL/domain signals, source details, distinct "
    "domains, and search-query coverage; it is not an authenticity or "
    "factuality guarantee."
)


def parse_follow_up_queries(response: object, original_query: str) -> list[str]:
    queries = _parse_query_list(response, original_query, "queries")
    queries = queries[:_MAX_FOLLOW_UP_QUERIES]
    if not queries:
        raise ValueError("The research model did not provide a usable follow-up query.")
    return queries


def parse_research_questions(response: object, original_query: str) -> list[str]:
    questions = _parse_query_list(response, original_query, "questions")
    if not _MIN_RESEARCH_QUESTIONS <= len(questions) <= _MAX_RESEARCH_QUESTIONS:
        raise ValueError("The research plan must contain two to five questions.")
    return questions


def _parse_query_list(
    response: object, original_query: str, field_name: str
) -> list[str]:
    content = getattr(response, "content", response)
    if not isinstance(content, str):
        raise TypeError("The research model returned non-text search queries.")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("The research model returned malformed search queries.") from exc
    if isinstance(parsed, dict):
        parsed = parsed.get(field_name)
    if not isinstance(parsed, list):
        raise ValueError(f"The research model must return a JSON array of {field_name}.")

    seen = {_normalize_query(original_query)}
    queries: list[str] = []
    for candidate in parsed:
        if not isinstance(candidate, str):
            continue
        query = " ".join(candidate.split())
        normalized = _normalize_query(query)
        if len(query) < 4 or len(query) > 200 or normalized in seen:
            continue
        seen.add(normalized)
        queries.append(query)
    return queries


def follow_up_evidence(response: str) -> list[dict[str, str]]:
    evidence: list[dict[str, str]] = []
    for item in _extract_results(response)[:5]:
        safe_url = _safe_public_url(item.get("url"))
        if safe_url is None:
            continue
        evidence.append(
            {
                "title": _text(item.get("title"))[:200],
                "url": safe_url,
                "snippet": _text(item.get("content"))[:400],
            }
        )
    return evidence


def build_research_report(
    search_results: Sequence[tuple[str, str]],
) -> dict[str, object]:
    queries = list(dict.fromkeys(query for query, _ in search_results))
    sources_by_url: dict[str, dict[str, object]] = {}

    for query, response in search_results:
        for item in _extract_results(response):
            source_url = _safe_public_url(item.get("url"))
            if source_url is None:
                continue
            canonical_url = _canonical_url(source_url)
            source = sources_by_url.get(canonical_url)
            if source is None:
                source = {
                    "title": _text(item.get("title")),
                    "url": source_url,
                    "snippet": _text(item.get("content"))[:600],
                    "quality_score": _source_quality_score(
                        source_url,
                        _text(item.get("title")),
                        _text(item.get("content")),
                    ),
                    "matched_queries": [],
                }
                sources_by_url[canonical_url] = source
            matched_queries = source["matched_queries"]
            if isinstance(matched_queries, list) and query not in matched_queries:
                matched_queries.append(query)

    sources = list(sources_by_url.values())[:_MAX_SOURCES]
    unique_domains = {
        _hostname(str(source["url"]))
        for source in sources
    }
    queries_with_results = {
        query
        for source in sources
        for query in source["matched_queries"]
    }
    if sources:
        average_quality = sum(
            int(source["quality_score"]) for source in sources
        ) / len(sources)
        domain_coverage = min(len(unique_domains), 3) / 3
        query_coverage = min(len(queries_with_results), 3) / 3
        confidence_score = round(
            average_quality * 0.65
            + domain_coverage * 20
            + query_coverage * 15
        )
        confidence_score = min(confidence_score, 95)
    else:
        confidence_score = 0

    return {
        "queries": queries,
        "results": sources,
        "confidence_score": confidence_score,
        "confidence_note": CONFIDENCE_NOTE,
        "independent_domains": len(unique_domains),
    }


def _extract_results(response: str) -> list[dict[str, object]]:
    try:
        parsed = json.loads(response)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, dict):
        parsed = parsed.get("results", [])
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _safe_public_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value.strip())
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not hostname
        or parsed.username
        or parsed.password
        or hostname.lower() == "localhost"
        or hostname.lower().endswith((".localhost", ".local"))
    ):
        return None
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        return None
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, parsed.path, parsed.query, "")
    )


def _canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").lower().removeprefix("www.")
    port = f":{parsed.port}" if parsed.port is not None else ""
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in _TRACKING_PARAMETERS
            and not key.lower().startswith("utm_")
        ]
    )
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit(
        (parsed.scheme.lower(), f"{hostname}{port}", path, query, "")
    )


def _source_quality_score(url: str, title: str, snippet: str) -> int:
    hostname = _hostname(url)
    score = 35
    if urlsplit(url).scheme.lower() == "https":
        score += 15
    if title.strip():
        score += 10
    if snippet.strip():
        score += 10
    if hostname.endswith((".gov", ".edu")):
        score += 25
    elif hostname.endswith(".org"):
        score += 8
    elif any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in _TRUSTED_PUBLISHERS
    ):
        score += 20
    return min(score, 95)


def _hostname(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _normalize_query(query: str) -> str:
    return " ".join(query.casefold().split())


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""
