"""Transcript cleanup, corrections, speaker labels and time anchors."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any


def _correction_identity(term: str) -> str:
    return term.lower() if term.isascii() else term


def _correction_term_pattern(term: str) -> str:
    literal = re.escape(term)
    if term.isascii() and re.search(r"[a-zA-Z]", term):
        # Korean particles can attach directly to a Latin word.
        return rf"(?<![a-zA-Z0-9_])(?ai:{literal})(?![a-zA-Z0-9_])"
    return literal


@lru_cache(maxsize=8)
def _correction_pattern(wrong_terms: tuple[str, ...]) -> re.Pattern:
    return re.compile("|".join(f"(?P<c{index}>{_correction_term_pattern(term)})"
                               for index, term in enumerate(wrong_terms)))


def _apply_deterministic_corrections(text: str, corrections: dict[str, str]) -> str:
    if not text or not corrections:
        return text
    # Resolve overlapping matches longest-first. Replacement text isn't searched again.
    wrong_terms = tuple(sorted((wrong for wrong, right in corrections.items()
                                if wrong and right and wrong != right), key=len, reverse=True))
    if not wrong_terms:
        return text

    def replacement(match: re.Match) -> str:
        original = match[0]
        exact = corrections.get(original)
        if exact and exact != original:
            return exact
        return corrections[wrong_terms[int(match.lastgroup[1:])]]

    return _correction_pattern(wrong_terms).sub(
        replacement, text,
    )


_INLINE_CODE_OR_URL_RE = re.compile(r"(`+[^`]*?`+|https?://[^\s)>\]\"']+)")


def _apply_markdown_corrections(text: str, corrections: dict[str, str]) -> str:
    """Apply deterministic STT corrections to Markdown prose without altering code blocks, inline code, or URLs."""
    if not text or not corrections:
        return text
    out_lines: list[str] = []
    fence = ""
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        fence_match = re.match(r"^(`{3,}|~{3,})(.*)$", stripped.rstrip("\r\n"))
        if fence_match:
            delimiter, info = fence_match.groups()
            if not fence:
                fence = delimiter
            elif delimiter[0] == fence[0] and len(delimiter) >= len(fence) and not info.strip():
                fence = ""
            out_lines.append(line)
            continue
        if fence:
            out_lines.append(line)
            continue
        parts = _INLINE_CODE_OR_URL_RE.split(line)
        for idx in range(0, len(parts), 2):
            if parts[idx]:
                parts[idx] = _apply_deterministic_corrections(parts[idx], corrections)
        out_lines.append("".join(parts))
    return "".join(out_lines)


def _paragraph_fallback(text: str) -> str:
    """Break dense ASR blocks into 3-sentence readable paragraphs while keeping timestamps."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    out_blocks: list[str] = []
    sent_re = re.compile(r"(?<=[.?!다요죠]\s)")
    for ln in lines:
        if len(ln) <= 220:
            out_blocks.append(ln)
            continue
        ts_prefix = ""
        m = re.match(r"^(\[\d{1,2}:\d{2}(?::\d{2})?\])\s*(.+)$", ln)
        body = ln
        if m:
            ts_prefix = m.group(1) + " "
            body = m.group(2)
        parts = [p.strip() for p in sent_re.split(body) if p.strip()]
        if len(parts) <= 3:
            out_blocks.append(ln)
            continue
        for idx in range(0, len(parts), 3):
            grp = " ".join(parts[idx : idx + 3])
            out_blocks.append((ts_prefix + grp) if idx == 0 and ts_prefix else grp)
    return "\n\n".join(out_blocks)


def _tidy_timed_reply(text: str, clock: str, source: list[str] | None = None) -> str:
    """Undo the model's usual slips on timed scripts: a preamble before the first line, a time anchor
    written twice ("[00:51] **질문자** [00:51]"), and times it made up when splitting a segment by speaker.
    Only times from the source survive, each at most as often as it appears there."""
    first = re.search(rf"(?m)^(?:\*\*[^*\n]+\*\*[ \t]*)?\[{clock}\]", text)
    if first:
        text = text[first.start():]
    text = re.sub(rf"\[({clock})\][ \t]*(\*\*[^*\n]+\*\*)[ \t]*\[\1\]", r"\2 [\1]", text)
    if source is None:
        return re.sub(rf"\[({clock})\]([ \t]*\[\1\])+", r"[\1]", text)
    left = {stamp: source.count(stamp) for stamp in source}
    # A source time the model wrote bare mid-line ("… 블록체인을 15:46 금융업 …") goes back on its own line.
    for stamp in left:
        if f"[{stamp}]" not in text:
            text = re.sub(rf"(?<![\[\d:])[ \t]*{re.escape(stamp)}(?![\]\d:])[ \t]*", f"\n[{stamp}] ", text, count=1)

    def keep(match: re.Match) -> str:
        if left.get(match[1], 0) > 0:
            left[match[1]] -= 1
            return match[0]
        return ""
    text = re.sub(rf"[ \t]*\[({clock})\]", keep, text)
    return re.sub(r"(?m)^[ \t]+", "", text)


def _drop_context_echo(text: str, before: str, chunk: str) -> str:
    """The model sometimes writes out the previous chunk's tail it was only given for context.
    Drop paragraphs whose words come from that tail and not from this chunk."""
    flat = lambda t: re.sub(r"\*\*[^*\n]+\*\*|\[\d{1,2}:\d{2}(?::\d{2})?\]|[\s\W]", "", t)
    prev, own = flat(before), flat(chunk)
    kept = []
    for para in re.split(r"\n{2,}", text):
        body = flat(para)
        probe = body[:24]
        if len(probe) >= 16 and probe in prev and probe not in own:
            continue
        kept.append(para)
    return "\n\n".join(kept)


def _stamps_kept(source: list[str], output: list[str], *, strict: bool) -> bool:
    """Time anchors in a refined chunk: never invented or reordered. Timed scripts may merge a few (80% kept)."""
    if strict or not source:
        return output == source
    it = iter(source)
    in_order = all(stamp in it for stamp in output)
    return in_order and len(output) >= 0.8 * len(source)


def _clean_speaker_labels(hints: list[str] | None) -> list[str]:
    """'화자1(면접관)' → '면접관', '지원자(GTM 엔지니어)' → '지원자'. One plain name per speaker."""
    out: list[str] = []
    for hint in hints or []:
        text = str(hint).replace("*", "").replace("`", "").strip()
        inner = re.match(r"^(?:화자|speaker)\s*\d*\s*[\(（](.+?)[\)）]\s*$", text, re.I)
        name = inner[1] if inner else re.sub(r"\s*[\(（].*$", "", text)
        name = re.split(r"[/,]", name)[0].strip()[:20]
        if name and name not in out:
            out.append(name)
    return out


_META_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:-{3,}|\*{3,}|\*\*Next Action:?\*\*.*|Next Action:.*|`?git [a-z]+`?.*"
    r"|(?:\d+\.\s*)?[^\n]{0,20}(?:교정|정제|검토)[^\n]{0,15}완료[.!]?)[ \t]*\n?")

_QA_LABEL = r"[QA]\.[ \t]+(?=[A-Za-z0-9]*[가-힣])"
_WHISPER_QA_PREFIX = re.compile(r"^[ \t]*" + _QA_LABEL)
_REFINED_QA_LABEL = re.compile(
    r"(?m)(^[ \t]*(?:(?:\*\*[^*\n]+\*\*|\[\d{1,2}:\d{2}(?::\d{2})?\])[ \t]*)*"
    r"|(?<=[.!?…。！？])(?<![A-Za-z]\.)[ \t]+)" + _QA_LABEL
)


def _is_unlabeled_whisper_segment(segment: Any) -> bool:
    return (
        isinstance(segment, dict) and not segment.get("speaker")
        and isinstance(segment.get("avg_logprob"), (int, float))
        and isinstance(segment.get("no_speech_prob"), (int, float))
    )


def _without_whisper_qa_labels(segments: list) -> list:
    # Whisper can label a turn "Q." or "A." before any speaker refinement.
    # Require a recurring question label so isolated initials stay intact.
    labels = {
        index: match
        for index, segment in enumerate(segments)
        if _is_unlabeled_whisper_segment(segment) and isinstance(segment.get("text"), str)
        if (match := _WHISPER_QA_PREFIX.match(segment["text"]))
    }
    if sum(match.group().lstrip().startswith("Q.") for match in labels.values()) < 2:
        return segments
    return [
        {**segment, "text": segment["text"][labels[index].end():]} if index in labels else segment
        for index, segment in enumerate(segments)
    ]


def _normalize_speakers(text: str, labels: list[str]) -> str:
    """Make every speaker header one of the agreed names: drop backticks, numbers and notes in brackets."""
    text = _META_LINE_RE.sub("", text)
    text = re.sub(r"`(\*\*[^*\n]+\*\*)`", r"\1", text)
    if not labels:
        return text

    def fix(match: re.Match) -> str:
        name = match[1].strip()
        if name in labels:
            return match[0]
        hits = [label for label in labels if label in name]
        if not hits:  # model glitches like '지원者': match on the first letter when only one name fits
            hits = [label for label in labels if name[:1] == label[:1] and len(name) == len(label)]
        return f"**{hits[0]}**" if len(hits) == 1 else match[0]
    return re.sub(r"\*\*([^*\n]{1,40})\*\*", fix, text)


_SCRIPT_TIME = r"\d{1,2}:[0-5]\d(?::[0-5]\d)?"


_SCRIPT_TURN_HEADER = re.compile(
    rf"^(?:\*\*[^\n*]{{1,36}}\*\*(?:[ \t]+\[?(?P<speaker_time>{_SCRIPT_TIME})\]?)?"
    rf"(?:[ \t]*[:：][ \t]*(?P<speaker_body>.*))?|"
    rf"\[(?P<inline_time>{_SCRIPT_TIME})\][ \t]*(?P<inline_body>.*))$", re.M,
)
