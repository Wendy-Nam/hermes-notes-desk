"""Parse and transform Markdown task text without persistence."""
from __future__ import annotations

import re


_TASK_LINE = re.compile(r"^[ \t]*[-*+]\s+\[([ xX])\][ \t]+(.+)$")


def _transform_next_steps_text(markdown: str) -> str:
    fence = ""
    in_next = False
    out: list[str] = []
    for line in markdown.split("\n"):
        delimiter_match = re.match(r"^\s*(`{3,}|~{3,})", line)
        delimiter = delimiter_match.group(1) if delimiter_match else None
        if delimiter:
            if not fence:
                fence = delimiter
            elif delimiter[0] == fence[0] and len(delimiter) >= len(fence):
                fence = ""
            out.append(line)
            continue
        if fence:
            out.append(line)
            continue
        heading = re.match(r"^\s{0,3}#{1,6}\s+(.*)$", line)
        if heading:
            in_next = bool(re.search(r"다음 단계|액션 아이템|할 일|후속 조치|next steps|action items", heading.group(1), re.I))
            out.append(line)
            continue
        if not in_next or re.match(r"^\s*[-*+]\s+\[[ xX]\]", line):
            out.append(line)
            continue
        trimmed = line.strip()
        if not trimmed:
            out.append(line)
            continue
        segments = [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=\[[^\]]{1,40}\]\s)", trimmed) if s.strip()]
        if len(segments) == 1 and not re.match(r"\[[^\]]{1,40}\]\s+\S", segments[0]):
            out.append(line)
            continue
        for seg in segments:
            clean = re.sub(r"^\s*[-*+]\s+", "", seg)
            if re.match(r"\[[^\]]{1,40}\]\s+\S", clean) and not re.match(r"\[\d", clean) and not re.match(r"\[p\.\d", clean):
                out.append(f"- [ ] {clean}")
            else:
                out.append(clean)
    return "\n".join(out)


def _task_lines(content: str):
    fence = ""
    for index, line in enumerate(content.splitlines(keepends=True)):
        stripped = line.strip()
        delimiter = re.match(r"^(`{3,}|~{3,})", stripped)
        if delimiter:
            marker = delimiter.group(1)
            if not fence:
                fence = marker
            elif marker.startswith(fence) and stripped == marker:
                fence = ""
            continue
        if not fence:
            match = _TASK_LINE.match(line)
            if match and match[2].strip():
                yield index, match


def _set_task_mark(content: str, text: str, done: bool) -> str | None:
    lines = content.splitlines(keepends=True)
    found = False
    for idx, match in _task_lines(content):
        if match[2].strip() == text:
            offset = match.start(1)
            lines[idx] = lines[idx][:offset] + ("x" if done else " ") + lines[idx][offset + 1:]
            found = True
    return "".join(lines) if found else None
