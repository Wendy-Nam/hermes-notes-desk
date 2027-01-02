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

    if template_key == "easy":
        # Easy is about prior knowledge, not brevity. Reserve room for the full arc.
        tokens = {"short": 1200 if chars < 800 else 2000, "medium": 4200,
                  "long": 7600, "very_long": 12000}[scale]
        guidance = ("짧은 자료는 없는 내용을 붙이거나 같은 말을 되풀이하지 마." if chars < 1500 else
                    "원문 처음부터 끝까지 주요 주제와 설명을 모두 살려. 복잡한 부분은 줄이지 말고 풀어서 써.")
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


def _easy_sections(source: str) -> list[str]:
    """Give every part of a long source a place in the same model request."""
    if len(source) <= 16000:
        return [source]
    count = min(12, (len(source) + 15999) // 16000)
    # Captions can switch language (and character density) mid-talk. Use turns rather
    # than bytes when most lines are short timestamped utterances.
    turns = [m.start() for m in _SCRIPT_TURN_HEADER.finditer(source) if m['inline_time'] or m['speaker_time']]
    cuts = [0]
    for i in range(1, count):
        target = len(source) * i // count
        if len(turns) >= 20 * count and len(turns) * 2 >= source.count('\n'):
            pos = turns[len(turns) * i // count]
        else:
            pos = target
            for delimiter in ('\n\n', '\n', ' '):
                end = source.find(delimiter, target, target + 800)
                if end >= 0:
                    pos = end + len(delimiter)
                    break
        cuts.append(pos)
    cuts.append(len(source))
    return [source[a:b] for a, b in zip(cuts, cuts[1:]) if source[a:b].strip()] or [source]


# This example teaches a change in point of view, not just a change in verb endings.
_EASY_VOICE = """[작성 예시 · 말투와 전개만 참고하고 소재와 문장은 본문에 넣지 마]
## 반납은 편해졌는데, 왜 책은 안 돌아올까?

도서관이 문을 닫아도 책을 반납할 수 있게 입구에 반납함을 뒀어. 야근하고 집에 가는 길에 책을 넣고 나면 빌린 사람 입장에선 할 일이 끝났지. 그런데 다음 날 아침에 그 책을 빌리러 간 사람은 여전히 빈 책장 앞에 서 있어.

책이 어디 있긴, 반납함에 있지. 직원이 꺼내서 반납 처리를 하고 제자리에 꽂아야 다음 사람이 빌려 갈 수 있잖아. **책을 돌려줄 수 있는 시간은 늘었는데, 책을 다시 빌릴 수 있는 시간은 그대로였던 거야.**

[원문 해설 작성]
방송을 중계하는 문장 대신 위 글처럼 바로 상황 안에서 설명해. 제목은 입으로 할 법한 짧은 한마디. 첫 문단부터 원문에서 독자가 자기 일처럼 떠올릴 수 있는 장면이나 문제로 들어가. 장면 뒤에는 그 일의 의미를 독자가 이해할 만큼 풀어 줘. 자료에 맞는 말로 쓰고 예시 구조를 매번 반복하지 마.
전문 용어를 몰라도 왜 그런지 따라갈 수 있어야 해. 한 문장에 낯선 개념이 몰리면 원인과 결과를 풀어 쓰고, 생각이 달라지는 곳에서 문단을 나눠. 논쟁에선 양쪽이 각각 뭘 걱정하는지 보여 줘. 앞에서 생긴 궁금증을 다음 문단이 자연스럽게 풀게 해.
마지막 문단까지 편한 반말로. 발언을 중계하는 문장(‘~을 조명해, ~라고 진단해’), 딱딱한 기사체(‘~이다, ~한다’), 직역한 관용구, 거창한 결론은 걷어내. 한 사람이 한 말은 주장으로, ‘만약’은 가정으로 남겨. 수치를 쓰면 무엇의 수치인지와 조건을 원문에서 다시 확인해. 제목과 해설 본문만 보내."""


def _easy_caption_source(sections: list[str]) -> tuple[list[str], dict[str, str]]:
    """Reflow dense, plain captions for this request only. Keep every utterance.

    Each short group has a section-local citation. The original time, including
    hour notation and leading zeros, comes from the first line in the group.
    Don't reflow speaker turns, formatted notes or mixed sources.
    """
    if len(sections) < 2:
        return sections, {}
    packed, anchors = [], {}
    for number, section in enumerate(sections, 1):
        lines = [line for line in section.splitlines() if line.strip()]
        if len(lines) < 20 or re.search(r'\[S\d+-\d+\]|```|~~~', section, re.I):
            return sections, {}
        groups = []
        start = turns = 0
        previous = -1
        for line in lines:
            match = re.fullmatch(rf'\[({_SCRIPT_TIME})\][ \t]*(.+)', line)
            if not match or len(match[2]) > 400 or not match[2].strip():
                return sections, {}
            seconds = 0
            for component in match[1].split(':'):
                seconds = seconds * 60 + int(component)
            if seconds < previous:
                return sections, {}
            previous = seconds
            if not groups or seconds - start >= 20 or len(groups[-1]) >= 480 or turns >= 12:
                start, turns = seconds, 0
                key = f'S{number}-{len(groups) + 1}'
                anchors[key] = match[1]
                groups.append(f'[{key}]')
            groups[-1] += ' ' + match[2]
            turns += 1
        packed.append('\n'.join(groups))
    return packed, anchors


def _easy_request_parts(sections: list[str]) -> tuple[str, str, dict[str, str]]:
    if len(sections) == 1:
        return sections[0], _EASY_VOICE, {}
    count = len(sections)
    source, anchors = _easy_caption_source(sections)
    marked = '\n\n'.join(f'<<<원문 구간 {i}/{count}>>>\n{part}' for i, part in enumerate(source, 1))
    instruction = (
        f'\n\n[긴 자료] 원문 {count}개 구간에 각각 같은 번호로 `## 1. 짧은 제목`부터 `## {count}. 짧은 제목`까지 써. '
        '번호는 전체를 빠뜨리지 않기 위한 표시야. 각 구간의 제목은 그 안에서 가장 흥미로운 질문이나 장면 하나로 잡아. '
        '여러 주제를 한 제목에 나열하지 말고, 그 구간의 다른 주요 주제도 별도 문단이나 ### 소제목으로 충분히 설명해. '
        '자료 제목의 쟁점과 각 구간 초반·중반·끝의 주요 내용을 모두 챙겨. 인사나 광고는 짧게 넘겨. '
        '그림 표시가 필요하면 문단 뒤 독립된 줄에만 둬.'
    )
    if anchors:
        instruction += (
            '\n[근거] [S번호-번호]는 바로 뒤 자막 묶음의 출처야. 구간마다 그 구간 본문에서 설명한 대목의 '
            '출처를 적어도 하나 그대로 복사해 문단 끝에 붙여. 대괄호 하나에 번호 하나씩, 같은 구간 번호만 써. '
            '직접 시간을 쓰거나 번호를 계산하지 마. 앱이 재생 시각으로 바꿔 줘.'
        )
    else:
        windows = []
        for i, part in enumerate(sections, 1):
            times = _lecture_source_times(part)
            if times:
                windows.append(f'{i}번: {times[0]}~{times[-1]}')
        if windows:
            instruction += ('\n[구간별 시각 범위] ' + '; '.join(windows) +
                            '\n시각이 있는 구간마다 직접 근거가 있는 시각을 하나 이상 문단 끝에 그대로 남겨.')
    return marked, _EASY_VOICE + instruction, anchors


def _easy_preview(text: str) -> str:
    """Don't show temporary citation keys, including a token split by streaming."""
    return re.sub(r'[ \t]*\[S(?:\d+(?:-\d*)?)?(?:\]|$)', '', text, flags=re.I)


def _check_easy_coverage(content: str, sections: list[str], anchors: dict[str, str] | None = None) -> str:
    """Reject structurally incomplete drafts before any render, file or index change."""
    if len(sections) == 1:
        return content
    error = '전체 해설에 일부 구간의 내용이나 근거가 부족해서 저장하지 않았어요. 기존 노트는 그대로예요.'
    headings = list(re.finditer(r'(?m)^##[ \t]+(\d{1,2})[.)][ \t]+\S[^\n]*', content))
    if len(headings) != len(sections):
        raise ValueError(error)
    blocks, cleaned = [], []
    for i, (heading, part) in enumerate(zip(headings, sections)):
        if int(heading[1]) != i + 1:
            raise ValueError(error)
        end = headings[i + 1].start() if i + 1 < len(headings) else len(content)
        block = content[heading.start():end].strip()
        times = _lecture_source_times(part)
        if times:
            # Match the source's exact clock spelling even when a model drops the leading zero.
            by_clock = {} if anchors else {tuple(map(int, t.split(':'))): t for t in times}
            refs = set()

            def clock(match):
                space, label = match.groups()
                if anchors:
                    key = label.upper()
                    stamp = anchors.get(key) if key.startswith(f'S{i + 1}-') else None
                elif ':' in label:
                    stamp = by_clock.get(tuple(map(int, label.replace(' ', '').split(':'))))
                else:
                    return match[0]
                if stamp:
                    refs.add(stamp)
                    return f'{space}[{stamp}]'
                return ''

            parts = re.split(r'(?ms)(^```[^\n]*\n.*?^```[ \t]*$|^~~~[^\n]*\n.*?^~~~[ \t]*$)', block)
            for n in range(0, len(parts), 2):
                parts[n] = re.sub(r'([ \t]*)\[(S\d+-\d+|\d{1,2}(?:: *\d\d){1,2})\](?!\()',
                                  clock, parts[n], flags=re.I)
            block = ''.join(parts)
            if (anchors or len(times) >= 20) and not refs:
                raise ValueError(f'전체 해설 {i + 1}번 구간의 자막 근거를 확인하지 못해 저장하지 않았어요. 기존 노트는 그대로예요.')
        if anchors and re.search(r'\[S\d+[-–:]', block, re.I):
            raise ValueError(error)
        body = block.partition('\n')[2]
        prose = re.sub(r'(?m)^#+ .*|\[\[VISUAL:.*?\]\]|\[[\d: ]+\]|\s+', '', body)
        if len(prose) < 45 or prose in blocks:
            raise ValueError(error)
        blocks.append(prose)
        cleaned.append(block.strip())
    if sum(map(len, blocks)) < 150 * len(blocks):
        raise ValueError(error)
    return "\n\n".join(cleaned)
