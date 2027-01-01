"""Study length budgets, lesson sections and source-grounded timestamps."""
from __future__ import annotations

import re
from typing import Any

from notes_glossary import _contextual_glossary_rows, _glossary_mention
from notes_jev import choose_note_scale
from notes_transcript import _SCRIPT_TIME, _SCRIPT_TURN_HEADER


_DEEP_SCALE_TEMPLATES = {
    "detailed", "lecture", "study_guide", "video_summary", "paper_report", "meeting",
}
_BRIEF_SCALE_TEMPLATES = {"brief", "executive"}


def _duration_minutes(duration: str) -> float:
    text = str(duration or "").strip()
    if not text:
        return 0.0
    hms = re.fullmatch(r"(\d{1,3}):(\d{1,2}):(\d{1,2})", text)
    if hms:
        return int(hms[1]) * 60 + int(hms[2]) + int(hms[3]) / 60.0
    ms = re.fullmatch(r"(\d{1,4}):(\d{1,2})", text)
    if ms:
        return int(ms[1]) + int(ms[2]) / 60.0
    mins = re.search(r"(\d+(?:\.\d+)?)\s*분", text)
    if mins:
        return float(mins.group(1))
    return 0.0


def _heuristic_source_scale(source_text: str, meta: dict[str, Any] | None = None) -> str:
    chars = len(source_text.strip())
    info = meta or {}
    mins = _duration_minutes(str(info.get("duration") or ""))
    try:
        pages = int(info.get("pages_count") or 0)
    except (TypeError, ValueError):
        pages = 0
    if chars >= 22000 or mins >= 50 or pages >= 35:
        return "very_long"
    if chars >= 8000 or mins >= 20 or pages >= 15:
        return "long"
    if chars >= 1500 or mins >= 5 or pages >= 4:
        return "medium"
    return "short"


def _length_guidance(template_key: str, source_text: str, meta: dict[str, Any] | None = None) -> tuple[str, int, str]:
    chars = len(source_text.strip())
    if chars < 800:
        scale = "short"
    elif chars >= 22000:
        scale = "very_long"
    elif template_key in _BRIEF_SCALE_TEMPLATES:
        scale = _heuristic_source_scale(source_text, meta)
    else:
        heuristic = _heuristic_source_scale(source_text, meta)
        scale = choose_note_scale(template_key, heuristic, source_text, meta)
        if chars < 2200 and scale in ("long", "very_long"):
            scale = "medium"
    prefix = f"원문 분량 약 {chars:,}자. "
    if template_key in _BRIEF_SCALE_TEMPLATES:
        brief_map = {
            "short": ("짧은 원문이다. 핵심 주장과 결론만 150~350자(1문단)로 압축하고 불필요한 배경·반복을 생략하라.", 1200 if chars < 800 else 1800),
            "medium": ("중간 분량 원문이다. 첫 문단에 주제·결론·이유, 둘째 문단에 대표 사례와 조건·한계를 담아 350~650자로 작성하라.", 2400),
            "long": ("분량이 긴 원문이다. 핵심 논지, 주요 근거 수치, 적용 조건과 한계를 균형 있게 추려 500~850자로 정리하라.", 3200),
            "very_long": ("장편 원문이다. 전체 흐름에서 빠지는 주제가 없도록 핵심 결정·근거·제약을 650~1,000자로 압축 정리하라.", 3800),
        }
        guidance, tokens = brief_map[scale]
        return prefix + guidance, tokens, scale

    if template_key == "easy" and chars >= 800:
        # The easy note picks what matters; long sources should not turn it into a second detailed note.
        easy_map = {
            "short": ("짧은 자료다. 핵심 2~3개만 쉬운 말로 600~1,200자 안팎으로 설명하라.", 2000),
            "medium": ("중간 분량 자료다. 꼭 알아야 할 핵심 3~5개를 골라 1,200~2,500자로 쉽게 설명하라.", 3600),
            "long": ("긴 자료다. 전체를 복원하지 말고 핵심 5~7개만 골라 2,000~3,500자로 쉽게 설명하라.", 4800),
            "very_long": ("장편 자료다. 전체를 복원하지 말고 핵심 5~7개만 골라 2,500~4,000자로 쉽게 설명하라.", 5600),
        }
        guidance, tokens = easy_map[scale]
        return prefix + guidance, tokens, scale

    is_deep_tpl = template_key in _DEEP_SCALE_TEMPLATES
    short_entry = (
        "매우 짧은 자료(약 800자 미만)다. 원문 분량보다 길게 부풀리지 말고, 확인된 사실·결론·약속만 150~400자(핵심 2~4줄 또는 1개 섹션)로 아주 간결하게 정리하라. 원문에 없는 섹션·배경·억지 분석·빈 체크리스트를 만들지 마라.",
        1200,
    ) if chars < 800 else (
        "짧은 자료(약 5분 미만 또는 1,500자 미만)다. 억지로 섹션이나 항목 수를 늘리지 말고 확인된 핵심 2~4개 포인트로 350~800자 안팎으로 간결하게 정리하라. 근거가 없는 항목은 생략하고 원문에 없는 내용은 채우지 마라.",
        2000,
    )
    deep_map = {
        "short": short_entry,
        "medium": (
            "중간 분량 자료(약 5~20분 또는 1,500~8,000자)다. 피상적 1줄 요약으로 뭉개지 말고 핵심 4~7개 주제마다 원리·이유·구체 사례·수치·적용 조건을 충실히 연결해 1,800~3,500자 분량으로 작성하라.",
            6000 if is_deep_tpl else 4800,
        ),
        "long": (
            "긴 자료(약 20~50분 또는 8,000~22,000자)다. 6~10개 핵심 포인트 또는 주요 전환점마다 근거·수치·실습 절차·질의응답을 빠짐없이 보존해 3,500~6,800자 분량으로 충실히 작성하라.",
            9500 if is_deep_tpl else 7500,
        ),
        "very_long": (
            "장편 자료(약 50분 이상 또는 22,000자 이상)다. 후반부를 성급히 줄이지 말고 전 구간의 핵심 개념·절차·예외·사례·시점/쪽수 근거를 충실히 복원해 5,500~9,500자 이상으로 작성하라.",
            12000 if is_deep_tpl else 9000,
        ),
    }
    guidance, tokens = deep_map[scale]
    return prefix + guidance, tokens, scale


_LECTURE_SECTION_CHARS = 7500
# Lower bounds of the detailed-note length guidance above, by source scale.
_DETAILED_MIN_CHARS = {"long": 3500, "very_long": 5500}


def _lecture_glossary_hint(glossary: dict, evidence: str, title: str) -> str:
    """Share known spellings for this source only, without importing unrelated memory."""
    hint = f"{title}\n{evidence}"
    rows = glossary.get("settings", {})
    corrections = _contextual_glossary_rows(
        [row for row in rows.get("corrections", []) if not row.get("hidden")], hint, ("wrong", "right"), 12,
    )
    spellings = [f"{row['wrong']} → {row['right']}" for row in corrections if row.get("wrong") and row.get("right")]
    for section, field in (("people", "name"), ("organizations", "name"), ("terms", "term")):
        matches = _contextual_glossary_rows(
            [row for row in rows.get(section, []) if not row.get("hidden")], hint, (field,), 6,
        )
        for row in matches:
            target = str(row.get(field) or "").strip()
            if not target:
                continue
            if section in ("people", "organizations"):
                for alias in row.get("aliases") or []:
                    alias_s = str(alias or "").strip()
                    if len(alias_s) >= 2 and alias_s != target and _glossary_mention(alias_s).search(hint):
                        spellings.append(f"{alias_s} → {target}")
            spellings.append(target)
    picked = []
    remaining = 900
    for spelling in dict.fromkeys(re.sub(r"\s+", " ", value).strip() for value in spellings):
        if not spelling or len(spelling) > 160 or len(spelling) + 2 > remaining:
            continue
        picked.append(spelling)
        remaining -= len(spelling) + 2
    if not picked:
        return ""
    return (
        "\n[이 원문에 나온 용어·인물·조직의 등록 표기]\n"
        "아래 원문에 해당 대상이 등장할 때는 화살표 오른쪽의 등록 표기를 우선 사용하고, 관련 없는 이름이나 용어를 추가하지 않는다.\n"
        + "- " + "\n- ".join(picked)
    )


def _lecture_source_times(source: str) -> list[str]:
    # Both refined speaker turns and Google Meet's Markdown time headings are supported.
    times = [(m.start(), m["speaker_time"] or m["inline_time"])
             for m in _SCRIPT_TURN_HEADER.finditer(source) if m["speaker_time"] or m["inline_time"]]
    times.extend((m.start(), m[1]) for m in re.finditer(rf"^###[ \t]+({_SCRIPT_TIME})[ \t]*$", source, re.M))
    return list(dict.fromkeys(time for _, time in sorted(times)))


def _ground_lecture_times(markdown: str, times: list[str]) -> str:
    allowed = set(times)
    timestamp = rf"{_SCRIPT_TIME}(?:[ \t]*[~–-][ \t]*{_SCRIPT_TIME})?"
    pattern = rf"\[({timestamp}(?:[ \t]*[,/][ \t]*{timestamp})*)\]"
    lines = re.split(r"(?ms)(^```[^\n]*\n.*?^```[ \t]*$|^~~~[^\n]*\n.*?^~~~[ \t]*$)", markdown)
    for i in range(0, len(lines), 2):
        lines[i] = re.sub(pattern, lambda m: m[0] if set(re.findall(_SCRIPT_TIME, m[1])) <= allowed else "", lines[i])
    return "".join(lines)


def _split_lecture_source(source: str, section_chars: int) -> list[str]:
    sections = []
    start = 0
    while len(source) - start > section_chars:
        end = start + section_chars
        earliest = start + section_chars // 2
        paragraph = source.rfind("\n\n", earliest, end)
        line = source.rfind("\n", earliest, end) if paragraph < 0 else -1
        cut = paragraph + 2 if paragraph >= 0 else line + 1 if line >= 0 else end
        if source[start:cut].strip():
            sections.append(source[start:cut])
        start = cut
    if source[start:].strip():
        sections.append(source[start:])
    return sections
