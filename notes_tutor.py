"""Format chat history and filter citations to the supplied sources."""
from __future__ import annotations

import re


def _tutor_history_messages(history: list[dict] | None) -> list[dict[str, str]]:
    messages = []
    for entry in (history[-8:] if isinstance(history, list) else []):
        if not isinstance(entry, dict) or entry.get("role") not in ("user", "assistant"):
            continue
        content = entry.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        context = entry.get("quote")
        content = content[:2400]
        if entry["role"] == "user" and isinstance(context, str) and context.strip():
            content = f"<selected_passage>\n{context[:1200]}\n</selected_passage>\n{content}"
        messages.append({"role": entry["role"], "content": content})
    return messages


def _grounded_citations(answer: str, sources: list[dict]) -> tuple[str, list[dict]]:
    available = {c["num"] for c in sources}
    cited = {}

    def check(match):
        number = match["number"]
        if number is None:
            return match[0]
        if int(number) not in available:
            return f"(근거 {number} 미확인)"
        ordinal = cited.setdefault(int(number), len(cited) + 1)
        return f"[{ordinal}]"
    # Preserve code, Markdown link labels and array subscripts.
    pattern = (
        r"```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`|"
        r"!?\[(?:[^\[\]\n]|\[[^\]\n]*\])*\]\((?:[^()\n]|\([^()\n]*\))*\)|"
        r"https?://[^\s<>]+|(?:(?<![a-zA-Z0-9_\\])|(?<=[A-Z]{2}))\[(?P<number>[0-9]{1,8})\](?![(:])"
    )
    cleaned = re.sub(pattern, check, answer)
    by_number = {c["num"]: c for c in sources}
    return cleaned, [{**by_number[n], "num": ordinal} for n, ordinal in cited.items()]


def _rag_passage_citation(hit: dict, num: int, passage: str) -> dict:
    hint = str(hit.get("section_hint") or "")
    stamp = re.fullmatch(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]", hint)
    source = str(hit.get("source_kind") or "")
    if stamp and hint not in passage:
        hint, stamp = ("스크립트" if source == "transcript" else "본문"), None
    if hit.get("view_key"):
        view = hit["view_key"]
    elif source.startswith("view:"):
        view = source.partition(":")[2]
    elif source == "transcript" or hint == "스크립트":
        view = "refined"
    elif source == "source" or hint == "원본":
        view = "raw"
    else:
        view = None
    if "timestamp" in hit:
        stamp = None
    timestamp = hit.get("timestamp") or (stamp.group(1) if stamp else "")
    return {
        "num": num, "item_id": hit["item_id"], "title": hit["title"], "category": hit["category"],
        "recorded_at": hit["recorded_at"], "section_hint": hint, "timestamp": timestamp,
        "has_audio": bool(timestamp and hit.get("has_audio")),
        "vec_score": hit["vec_score"], "match_type": hit["match_type"],
        "snippet": hit.get("citation_snippet") or passage, "view_key": view,
        **({"evidence_label": hit["evidence_label"]} if hit.get("evidence_label") else {}),
    }
