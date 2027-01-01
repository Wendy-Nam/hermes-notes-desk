"""Bounded note reads and deterministic text edits. Persistence stays in the engine."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path


class NoteEditError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


_EDIT_CONTEXT_MAX = 45_000
_EDIT_PASSAGE_MAX = 14_000
_EDIT_FILE_MAX = 2 * 1024 * 1024
_EDIT_PATCH_LIMIT = 20


def _note_edit_text(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(_EDIT_FILE_MAX + 1)
    if len(data) > _EDIT_FILE_MAX:
        raise NoteEditError(413, "이 노트는 AI 수정에 지원하는 파일 크기를 초과합니다.")
    return data.decode("utf-8")


def _note_edit_hash(item_id: str, view_key: str, revision: int, text: str) -> str:
    return hashlib.sha256(json.dumps([item_id, view_key, revision, text], ensure_ascii=False).encode("utf-8")).hexdigest()


def _locate_edit_text(source: str, passage: str, occurrence: int | None, message: str) -> tuple[int, int]:
    if occurrence is not None and (type(occurrence) is not int or occurrence < 0):
        raise NoteEditError(409, message)
    # Browsers normalize line endings in selections. Match against the original
    # file so that repeated passages keep their occurrence and byte-for-byte text.
    parts = re.split(r"\r\n?|\n", passage)
    pattern = r"(?:\r\n?|\n)".join(re.escape(part) for part in parts)
    matches = re.finditer(pattern, source)
    first = next(matches, None)
    if first is not None:
        if occurrence == 0 or occurrence is None and next(matches, None) is None:
            return first.span()
        if occurrence is not None:
            for index, match in enumerate(matches, start=1):
                if index == occurrence:
                    return match.span()
    elif passage.strip() and occurrence in (None, 0):
        # A quote copied from rendered Markdown can collapse line breaks or spacing.
        # An occurrence from the exact source cannot disambiguate this wider match.
        pattern = r"\s+".join(re.escape(word) for word in passage.split())
        spans = re.finditer(pattern, source)
        only = next(spans, None)
        if only is not None and next(spans, None) is None:
            return only.span()
    raise NoteEditError(409, message)


def _apply_note_edits(content: str, edits: list[dict]) -> str:
    if not isinstance(edits, list) or not 1 <= len(edits) <= _EDIT_PATCH_LIMIT:
        raise NoteEditError(400, "적용할 수정안의 개수를 확인해 주세요.")
    pieces = []
    offset = 0
    for edit in edits:
        if not isinstance(edit, dict) or edit.keys() != {"before", "after", "start", "end"}:
            raise NoteEditError(400, "수정안 형식을 확인해 주세요.")
        before, after, start, end = (edit[key] for key in ("before", "after", "start", "end"))
        if (not isinstance(before, str) or not before or not isinstance(after, str)
                or len(before) > _EDIT_PASSAGE_MAX or len(after) > _EDIT_PASSAGE_MAX
                or type(start) is not int or type(end) is not int or not offset <= start < end <= len(content)
                or before == after or "\0" in after or content[start:end] != before):
            raise NoteEditError(409, "수정안이 현재 본문과 일치하지 않습니다. 다시 만들어 주세요.")
        pieces.extend((content[offset:start], after))
        offset = end
    pieces.append(content[offset:])
    revised = "".join(pieces)
    if not revised.strip() or len(revised.encode("utf-8")) > _EDIT_FILE_MAX:
        raise NoteEditError(400, "본문이 비어 있거나 수정한 노트가 너무 큽니다.")
    return revised


def _note_visuals(content: str) -> Counter:
    from pdf_export import diagram_references

    return Counter((entry["kind"], entry.get("filename") or entry.get("source"))
                   for entry in diagram_references(content))


_QUOTE_CHARS = "'\"‘’“”「」『』"
