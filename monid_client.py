"""Monid API client for TikTok transcript / Reddit post ingestion.

Stdlib-only, following live_captions.py patterns: transport failures are
collapsed to RuntimeError with the HTTP status only (never the API key or
the response body), and callers handle user-facing Korean messages.

Discovery/inspection are free; only /run is billed (prepaid balance).
Always inspect an endpoint first and build its input from the inspected
schema — input property names vary per endpoint.
"""
from __future__ import annotations

import logging
import json
import re
from collections import deque
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_BASE = "https://api.monid.ai/v1"
_TIMEOUT = 30
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024

_TIKTOK_PROVIDER = "litescrape"
_TIKTOK_ENDPOINT = "/tiktok/transcript"
_REDDIT_PROVIDER = "litescrape"
_REDDIT_ENDPOINT = "/reddit/post"

_URL_PROPERTY_PRIORITY = (
    "url", "video_url", "videoUrl", "link", "url_or_id", "urlOrId",
    "target_url", "targetUrl", "input_url", "post_url", "postUrl",
    "video", "href", "target", "id", "video_id", "post_id",
)
_SCHEMA_KEYWORDS = {
    "type", "properties", "required", "items", "$schema", "title",
    "description", "enum", "default", "additionalProperties", "allOf",
    "anyOf", "oneOf", "$ref", "definitions", "$defs",
}
_SEGMENT_LIST_KEYS = ("segments", "cues", "captions", "subtitles", "utterances", "transcript_segments")
_CONTAINER_KEYS = ("result", "data", "output", "response", "item", "items", "results", "candidates", "endpoints")
_TEXT_KEYS = ("transcript", "text", "caption", "content", "body", "subtitle", "line", "sentence", "value")
_TIMESTAMP_KEYS = ("start", "start_time", "timestamp", "time", "offset", "begin", "t", "seconds", "start_seconds")
_SKIP_KEYS = {
    "url", "video_url", "videourl", "link", "thumbnail", "thumb", "cover",
    "image", "avatar", "id", "provider", "endpoint", "price", "cost",
    "health", "created_at", "updated_at", "published_at", "date",
}
_BAD_HEALTH = {"down", "dead", "unhealthy", "error", "failing", "offline", "unavailable", "broken"}


def _post(path: str, payload: dict, key: str):
    """POST JSON to Monid. Errors raise RuntimeError with status only; the key is never logged/echoed."""
    if not key or not str(key).strip():
        raise RuntimeError("Monid API key is not configured")
    url = API_BASE + (path if path.startswith("/") else "/" + path)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {str(key).strip()}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with urlopen(request, timeout=_TIMEOUT) as response:
            status = getattr(response, "status", 200)
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as failure:
        code = failure.code
        failure.close()
        raise RuntimeError(f"Monid API request failed (HTTP {code})") from None
    except (URLError, OSError, TimeoutError):
        raise RuntimeError("Monid API request failed") from None
    if not 200 <= int(status or 0) < 300:
        raise RuntimeError(f"Monid API request failed (HTTP {status})")
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise RuntimeError("Monid API response is too large")
    if not raw.strip():
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise RuntimeError("Monid API returned an invalid response") from None


def discover(query: str, key: str):
    return _post("/discover", {"query": query}, key)


def inspect(provider: str, endpoint: str, key: str):
    return _post("/inspect", {"provider": provider, "endpoint": endpoint}, key)


def run_endpoint(provider: str, endpoint: str, input: dict, key: str):
    return _post("/run", {"provider": provider, "endpoint": endpoint, "input": input}, key)


def probe(key: str) -> bool:
    """Free connectivity check: discover only, never a billed /run call."""
    if not key or not str(key).strip():
        return False
    try:
        discover("ping", key)
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# Input-schema handling
# ---------------------------------------------------------------------------

def _iter_dicts(node):
    """Yield every dict in node, breadth-first."""
    queue = deque([node])
    seen = set()
    while queue:
        current = queue.popleft()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            yield current
            queue.extend(current.values())
        elif isinstance(current, list):
            queue.extend(current)


def _pick_from_property_names(names) -> str | None:
    names = [str(n) for n in names]
    lowered = {name.casefold(): name for name in names}
    for candidate in _URL_PROPERTY_PRIORITY:
        if candidate.casefold() in lowered:
            return lowered[candidate.casefold()]
    for name in names:
        if "url" in name.casefold():
            return name
    for name in names:
        if "link" in name.casefold():
            return name
    for name in names:
        if name.casefold().endswith("id"):
            return name
    return None


def _property_dicts(schema) -> list[dict]:
    """Collect candidate property-name dicts from an inspected schema, in plausibility order."""
    found: list[dict] = []
    for node in _iter_dicts(schema):
        props = node.get("properties")
        if isinstance(props, dict) and props:
            found.append(props)
    # A bare properties mapping: {url: {type: string}, ...}
    if isinstance(schema, dict) and not found:
        keys = [k for k in schema if k not in _SCHEMA_KEYWORDS]
        if keys and all(isinstance(schema[k], dict) for k in keys):
            found.append({k: schema[k] for k in keys})
    for node in _iter_dicts(schema):
        for key in ("input_schema", "schema", "parameters", "params", "input"):
            value = node.get(key)
            if isinstance(value, dict) and value and value not in found:
                inner = value.get("properties")
                if isinstance(inner, dict) and inner:
                    if inner not in found:
                        found.append(inner)
                elif all(k not in _SCHEMA_KEYWORDS for k in value):
                    found.append(value)
            elif isinstance(value, list):
                names = [p.get("name") for p in value if isinstance(p, dict) and p.get("name")]
                if names:
                    found.append({name: {} for name in names})
    parameters = schema.get("parameters") if isinstance(schema, dict) else None
    if isinstance(parameters, list):
        names = [p.get("name") for p in parameters if isinstance(p, dict) and p.get("name")]
        if names:
            found.append({name: {} for name in names})
    return found


def _pick_url_property(schema) -> str | None:
    for props in _property_dicts(schema):
        picked = _pick_from_property_names(list(props.keys()))
        if picked:
            return picked
    return None


def _build_input(schema, url: str) -> dict:
    prop = _pick_url_property(schema)
    return {prop or "url": url}


def _run_with_inspect(provider: str, endpoint: str, url: str, key: str):
    schema = inspect(provider, endpoint, key)
    payload_input = _build_input(schema, url)
    return run_endpoint(provider, endpoint, payload_input, key)


# ---------------------------------------------------------------------------
# Discover-candidate handling
# ---------------------------------------------------------------------------

def _candidate_rows(result) -> list[dict]:
    rows: list[dict] = []

    def collect(node):
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    rows.append(item)
            return
        if isinstance(node, dict):
            for key in ("candidates", "endpoints", "results", "data", "items", "matches", "options"):
                if key in node:
                    collect(node[key])
                    return
            if node.get("provider") or node.get("endpoint") or node.get("path"):
                rows.append(node)
                return
            for value in node.values():
                if isinstance(value, (dict, list)):
                    collect(value)
                    if rows:
                        return

    collect(result)
    normalized = []
    for row in rows:
        item = dict(row)
        endpoint_value = item.get("endpoint") or item.get("path") or item.get("route") or item.get("name") or ""
        if isinstance(endpoint_value, dict):
            endpoint_value = endpoint_value.get("path") or endpoint_value.get("name") or ""
        item["_provider"] = str(item.get("provider") or item.get("provider_name") or "")
        item["_endpoint"] = str(endpoint_value or "")
        normalized.append(item)
    return normalized


def _health_bad(item: dict) -> bool:
    health = item.get("health")
    if isinstance(health, dict):
        health = health.get("status") or health.get("state") or ""
    if isinstance(health, bool):
        return not health
    return str(health or "").strip().casefold() in _BAD_HEALTH


def _price(item: dict) -> float:
    for key in ("price", "cost", "price_usd", "cost_usd", "per_call", "price_per_call"):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("amount") or value.get("usd") or value.get("value")
        try:
            if value is not None and str(value).strip() != "":
                return float(str(value).replace("$", "").strip())
        except (TypeError, ValueError):
            continue
    return float("inf")


def _ranked_candidates(result, needle: str, keywords: tuple[str, ...]) -> list[dict]:
    rows = _candidate_rows(result)
    relevant = [r for r in rows if needle in f"{r['_provider']} {r['_endpoint']}".casefold()]
    pool = relevant or rows

    def rank(pair):
        index, item = pair
        haystack = f"{item['_provider']} {item['_endpoint']}".casefold()
        keyword_rank = next((i for i, kw in enumerate(keywords) if kw in haystack), len(keywords))
        return (1 if _health_bad(item) else 0, keyword_rank, _price(item), index)

    ranked = [item for _, item in sorted(enumerate(pool), key=rank)]
    return [item for item in ranked if item["_provider"] and item["_endpoint"]]


# ---------------------------------------------------------------------------
# Transcript text extraction
# ---------------------------------------------------------------------------

def _parse_timestamp(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
            return float(text)
        parts = text.split(":")
        if 1 < len(parts) <= 3 and all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", p) for p in parts):
            total = 0.0
            for part in parts:
                total = total * 60 + float(part)
            return total
    return None


def _format_timestamp(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60:02d}:{whole % 60:02d}"


def _segments_from(node) -> list[tuple[float | None, str]]:
    if isinstance(node, str):
        text = node.strip()
        return [(None, text)] if text else []
    if isinstance(node, list):
        segments: list[tuple[float | None, str]] = []
        for item in node:
            segments.extend(_segments_from(item))
        return segments
    if isinstance(node, dict):
        for key in _SEGMENT_LIST_KEYS:
            if key in node and isinstance(node[key], (list, dict)):
                segments = _segments_from(node[key])
                if segments:
                    return segments
        timestamp = None
        for key in _TIMESTAMP_KEYS:
            if key in node:
                timestamp = _parse_timestamp(node.get(key))
                if timestamp is not None:
                    break
        for key in _TEXT_KEYS:
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return [(timestamp, value.strip())]
            if isinstance(value, list):
                segments = _segments_from(value)
                if segments:
                    return segments
        segments = []
        for key, value in node.items():
            if str(key).casefold() in _SKIP_KEYS:
                continue
            segments.extend(_segments_from(value))
        return segments
    return []


def extract_spoken_text(data) -> str:
    segments = _segments_from(data)
    deduped: list[tuple[float | None, str]] = []
    seen: set[tuple[float | None, str]] = set()
    for segment in segments:
        if segment not in seen:
            seen.add(segment)
            deduped.append(segment)
    if not deduped:
        return ""
    if any(ts is not None for ts, _ in deduped):
        lines = [f"[{_format_timestamp(ts)}] {text}" if ts is not None else text for ts, text in deduped]
        return "\n".join(lines)
    if len(deduped) == 1:
        return deduped[0][1]
    return " ".join(re.sub(r"\s+", " ", text).strip() for _, text in deduped if text.strip())


# Backwards-friendly private alias used by tests/callers in this repo.
_extract_spoken_text = extract_spoken_text


# ---------------------------------------------------------------------------
# Reddit normalization
# ---------------------------------------------------------------------------

def _find_post(data) -> dict | None:
    queue = deque([data])
    while queue:
        node = queue.popleft()
        if isinstance(node, dict):
            title = node.get("title") or node.get("post_title")
            if isinstance(title, str) and title.strip():
                return node
            queue.extend(node.values())
        elif isinstance(node, list):
            queue.extend(node)
    return None


def _first_string(node, keys: tuple[str, ...]):
    for item in _iter_dicts(node):
        for key in keys:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _author_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "username", "display_name", "author", "user"):
            inner = value.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    return ""


def _comment_rows(node, out: list[dict], skip_id: int | None = None, as_comment: bool = False):
    if isinstance(node, dict):
        if skip_id is not None and id(node) == skip_id:
            # The post itself is never a comment row; only search inside it.
            for key in ("comments", "comment_list", "replies"):
                if key in node:
                    _comment_rows(node[key], out, skip_id, as_comment=True)
                    return
            for value in node.values():
                _comment_rows(value, out, skip_id)
            return
        # A comment-like dict carries its own text under body/text/content.
        text = ""
        for key in ("body", "text", "content", "comment", "selftext"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
        has_author = any(k in node for k in ("author", "username", "author_name", "user"))
        if text and (as_comment or has_author or "score" in node or "upvotes" in node):
            author = ""
            for key in ("author", "username", "author_name", "user"):
                if key in node:
                    author = _author_text(node.get(key))
                    if author:
                        break
            score = None
            for key in ("score", "upvotes", "points", "likes", "vote_count"):
                if isinstance(node.get(key), (int, float)) and not isinstance(node.get(key), bool):
                    score = node[key]
                    break
            out.append({"author": author, "score": score, "text": text})
            for key in ("replies", "children", "comments"):
                if key in node:
                    _comment_rows(node[key], out, skip_id, as_comment=True)
            return
        for key in ("comments", "comment_list", "replies"):
            if key in node:
                _comment_rows(node[key], out, skip_id, as_comment=True)
                return
        for value in node.values():
            _comment_rows(value, out, skip_id)
    elif isinstance(node, list):
        for item in node:
            _comment_rows(item, out, skip_id, as_comment=as_comment)
    elif isinstance(node, str) and as_comment and node.strip():
        out.append({"author": "", "score": None, "text": node.strip()})


def extract_reddit_markdown(data, url: str = "") -> str:
    post = _find_post(data)
    root = post if post is not None else data
    title = ""
    if isinstance(root, dict):
        for key in ("title", "post_title"):
            if isinstance(root.get(key), str) and root[key].strip():
                title = root[key].strip()
                break
    if not title:
        title = _first_string(data, ("title", "post_title")) or "Reddit post"
    body = ""
    if isinstance(root, dict):
        for key in ("selftext", "body", "content", "post_body", "text", "description"):
            value = root.get(key)
            if isinstance(value, str) and value.strip():
                body = value.strip()
                break
    if not body and post is None:
        body = _first_string(data, ("selftext", "post_body"))
    comments: list[dict] = []
    _comment_rows(root, comments, skip_id=id(root) if isinstance(root, dict) else None)
    # If the post-root search missed a comments container elsewhere, retry wide.
    if not comments and post is not None:
        _comment_rows(data, comments, skip_id=id(post))
        # Drop a row that is actually the post body itself.
        comments = [c for c in comments if c["text"] != body]

    lines = [f"# {title}"]
    if url:
        lines += ["", f"Source: {url}"]
    if body:
        lines += ["", body]
    if comments:
        lines += ["", "## Comments", ""]
        for comment in comments:
            meta = []
            if comment["author"]:
                meta.append(f"**{comment['author']}**")
            if comment["score"] is not None:
                score = comment["score"]
                meta.append(f"{int(score) if float(score).is_integer() else score} points")
            prefix = " ".join(meta)
            lines.append(f"- {prefix}: {comment['text']}" if prefix else f"- {comment['text']}")
    return "\n".join(lines).strip()


_reddit_markdown = extract_reddit_markdown


# ---------------------------------------------------------------------------
# Fetchers
# ---------------------------------------------------------------------------

def _fetch_via_candidates(kind: str, url: str, key: str, preferred_provider: str, preferred_endpoint: str,
                          keywords: tuple[str, ...]) -> object:
    try:
        result = _run_with_inspect(preferred_provider, preferred_endpoint, url, key)
        if kind == "tiktok" and extract_spoken_text(result):
            return result
        if kind == "reddit":
            return result
        if kind == "tiktok":
            raise RuntimeError("Monid returned no TikTok transcript text")
    except Exception as exc:
        logging.getLogger(__name__).debug("_fetch_via_candidates fallback (%s)", type(exc).__name__)
    query = "tiktok transcript" if kind == "tiktok" else "reddit post"
    needle = kind
    candidates = _ranked_candidates(discover(query, key), needle, keywords)
    last_error: Exception | None = None
    for candidate in candidates[:3]:
        provider, endpoint = candidate["_provider"], candidate["_endpoint"]
        if provider == preferred_provider and endpoint == preferred_endpoint:
            continue
        try:
            result = _run_with_inspect(provider, endpoint, url, key)
        except Exception as error:  # try the next candidate
            last_error = error
            continue
        if kind == "tiktok" and not extract_spoken_text(result):
            continue
        return result
    if last_error is not None:
        raise RuntimeError("Monid endpoint failed") from None
    raise RuntimeError("Monid returned no usable endpoint") from None


def fetch_tiktok_transcript(url: str, key: str) -> str:
    """Return spoken transcript text for a TikTok URL (timed segments as [mm:ss] lines)."""
    try:
        result = _fetch_via_candidates(
            "tiktok", url, key, _TIKTOK_PROVIDER, _TIKTOK_ENDPOINT,
            ("transcript", "caption", "subtitle", "tiktok"),
        )
    except Exception:
        raise RuntimeError("TikTok 자막을 가져오지 못했습니다.") from None
    text = extract_spoken_text(result)
    if not text:
        raise RuntimeError("TikTok 자막을 가져오지 못했습니다.")
    return text


def fetch_reddit_post(url: str, key: str) -> str:
    """Return a Reddit post (title/body/comments) as markdown."""
    try:
        result = _fetch_via_candidates(
            "reddit", url, key, _REDDIT_PROVIDER, _REDDIT_ENDPOINT,
            ("post", "reddit"),
        )
    except Exception:
        raise RuntimeError("Reddit 게시물을 가져오지 못했습니다.") from None
    markdown = extract_reddit_markdown(result, url)
    if not markdown.strip() or markdown.strip() == "# Reddit post":
        raise RuntimeError("Reddit 게시물을 가져오지 못했습니다.")
    return markdown
