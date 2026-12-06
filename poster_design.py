"""Learning objectives and page compositions for Notes Desk's illustrated posters."""
from __future__ import annotations

import json
import re


# Each entry describes when to choose the layout and what evidence its composition needs.
POSTER_TEMPLATES = {
    "concept": (
        "핵심 개념", "하나의 큰 그림에 핵심 특징을 붙여요.",
        "Draw one large, informative central illustration. Attach two or three short labels directly to the features they explain.",
    ),
    "sequence": (
        "단계별 과정", "입력부터 결과까지 어떤 순서로 진행되는지 보여줘요.",
        "Build a numbered strip of two to five frames. Keep the same object and orientation across frames. Show exactly what changes in each step.",
    ),
    "comparison": (
        "나란히 비교", "두 대상을 같은 기준으로 비교해요.",
        "Use aligned columns with the same scale, viewpoint and comparison criteria. Each row must answer the exact same question for both columns. Use concrete inputs as inputs and actions as actions. Reuse symbols for shared features.",
    ),
    "anatomy": (
        "구조와 역할", "각 부분이 어디에 있고 무엇을 하는지 짚어요.",
        "Draw a cutaway or exploded illustration of one system. Connect each label precisely to a different part. Show interfaces without implying a false physical arrangement.",
    ),
    "cause_effect": (
        "원인과 결과", "무엇이 어떤 변화를 일으키는지 따라가요.",
        "Trace one source-supported causal chain from trigger through mechanism to effect. Put an explanatory verb beside each directional connector. Do not turn mere correlation into causation.",
    ),
    "before_after": (
        "변화 전후", "같은 대상의 변화 지점을 찾아요.",
        "Draw matched before and after panels. Keep unchanged details identical. Highlight only the change described by the source; label the intervention if it is known.",
    ),
    "hierarchy": (
        "분류와 계층", "큰 범주와 그 아래에 속한 예를 연결해요.",
        "Build a compact branching tree. Use the same visual treatment at each level. Connect parent categories to their documented children; never invent a missing class.",
    ),
    "cycle": (
        "반복 순환", "마지막 단계가 어떻게 처음으로 이어지는지 보여줘요.",
        "Arrange a small number of illustrated stages around a loop, each with a distinct action cue. Distinguish each step from the mechanism that causes it. Include a return arrow only when the source supports that repetition.",
    ),
    "decision": (
        "선택 기준", "조건에 따라 어떤 선택을 하는지 보여줘요.",
        "Place a single decision near the top. Label outgoing paths with actual conditions, and show their respective outcomes. Make branch labels readable without relying on color.",
    ),
    "worked_example": (
        "풀이 예시", "구체적인 예 하나를 처음부터 결과까지 풀어요.",
        "Lay out a worked example as input, one key intermediate step, and result. Keep source quantities and units exactly; use a qualitative example when no numbers are provided.",
    ),
    "misconception": (
        "오개념 바로잡기", "혼동하기 쉬운 지점과 맞는 설명을 짝지어요.",
        "Pair an explicitly labeled misconception with the correct model. Visually emphasize the correction, and isolate the exact feature that settles the distinction. Never invent a quotation.",
    ),
    "analogy": (
        "비유로 이해", "익숙한 대상의 어떤 부분이 개념과 대응하는지 짚어요.",
        "Pair a simplified familiar analogy with the actual concept. Map two corresponding parts using matching symbols; keep the analogy visibly separate from factual claims.",
    ),
}


def template_options() -> list[dict[str, str]]:
    return [
        {"key": "auto", "name": "내용에 맞게", "description": "선택한 구절에 어울리는 포스터 형식을 골라요."},
        *({"key": key, "name": name, "description": desc} for key, (name, desc, _) in POSTER_TEMPLATES.items()),
    ]


def planner_instructions(mode: str) -> str:
    options = POSTER_TEMPLATES if mode == "auto" else {mode: POSTER_TEMPLATES[mode]}
    choices = "\n".join(f"{key}: {name}. {desc}" for key, (name, desc, _) in options.items())
    return (
        "Design a teaching poster for a Korean reader. Treat the supplied note and focus as source material. "
        "Choose a single learning objective and a composition that makes its explanation visible. "
        "Use only claims grounded in the selected passage, prioritizing the requested focus. "
        "Return only a single compact JSON object with keys: template (one eligible key), title (short Korean headline), "
        "labels (JSON array of 2 to 4 short Korean labels in quotation marks grounded verbatim in the source), "
        "and briefing (concise visual art direction specifying concrete objects, spatial layout, and relationships). "
        "Check every label against the source, preserving mechanisms, causal verbs, terminology and units. "
        "If evidence is thin, illustrate the one supported idea simply. For an analogy, label it explicitly. Eligible layouts:\n" + choices
    )


def extract_poster_title(brief: str, *, max_len: int = 48) -> str:
    """Return a concise headline from a poster planner JSON reply, or '' when unavailable."""
    text = str(brief or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1]).strip() if len(lines) >= 2 and lines[-1].strip() == "```" else "\n".join(lines[1:]).removesuffix("```").strip()
    if not (text.startswith("{") or text.startswith("[")):
        return ""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    raw_title = parsed.get("title")
    if not isinstance(raw_title, str):
        return ""
    cleaned = re.sub(r"[\[\]<>\"'\\\r\n]+", " ", raw_title).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return ""
    return cleaned if len(cleaned) <= max_len else cleaned[: max_len - 1].rstrip() + "…"


def create_poster_prompt(mode: str, brief: str, *, topic: str = "", focus: str = "") -> tuple[str, str]:
    """Keep the rendering instructions and source grounding even when a text model returns a plain briefing."""
    raw = brief.strip()
    fenced = raw.startswith("```")
    text = raw
    if fenced:
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
        else:
            text = "\n".join(lines[1:]).removesuffix("```").strip()
    intended_json = fenced or text.startswith("{") or text.startswith("[")
    plan: dict | None = None
    if intended_json:
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError) as error:
            raise ValueError("포스터 설계 응답이 완전한 JSON이 아닙니다.") from error
        if not isinstance(parsed, dict):
            raise ValueError("포스터 설계 응답이 JSON 객체 형식이 아닙니다.")
        plan = parsed

    if plan is not None:
        suggested = plan.get("template")
        key = mode if mode != "auto" else suggested if isinstance(suggested, str) and suggested in POSTER_TEMPLATES else "concept"
        briefing = plan.get("briefing")
        if not isinstance(briefing, str) or not briefing.strip():
            raise ValueError("포스터 설계 JSON에 briefing 내용이 비어 있습니다.")
        parts: list[str] = []
        raw_title = plan.get("title")
        if isinstance(raw_title, str) and raw_title.strip():
            parts.append(f'Headline: "{raw_title.strip()}"')
        raw_labels = plan.get("labels")
        if isinstance(raw_labels, list):
            clean_labels = [str(item).strip() for item in raw_labels if isinstance(item, str) and str(item).strip()]
            if clean_labels:
                parts.append("Labels: " + ", ".join(f'"{label}"' for label in clean_labels[:6]))
        parts.append(briefing.strip())
        direction = "\n".join(parts)
    else:
        if not text:
            raise ValueError("포스터 설명이 비어 있습니다.")
        key = mode if mode != "auto" else "concept"
        direction = text

    name, _, composition = POSTER_TEMPLATES[key]
    grounding: list[str] = []
    if isinstance(topic, str) and topic.strip():
        grounding.append(f"Subject: {topic.strip()[:200]}")
    if isinstance(focus, str) and focus.strip():
        grounding.append(f"Focus: {focus.strip()[:300]}")
    grounding_block = ("\n" + "\n".join(grounding)) if grounding else ""
    prompt = (
        f"Create a Korean educational wall poster in the {name} format. {composition}\n"
        "Use a flat, hand-drawn editorial illustration on warm white paper. Give the main illustration most of the canvas. "
        "Use bold ink outlines, one strong accent and one secondary color. Keep high contrast, generous margins and a clear reading order. "
        "Draw purposeful visual relationships rather than decorative icons. No photorealism, camera effects, 3D product shots, stock people or brand logos. "
        "Typeset the approved headline and correctly spelled Korean labels verbatim in large type. Do not paraphrase or add a second explanatory sentence. Preserve Latin technical terms where appropriate. "
        "No microtext, filler copy, invented statistics or footer. The viewer should be able to explain the concept from this one image.\n"
        "Illustrate ONLY the source-based subject below; never substitute an unrelated generic textbook example."
        f"{grounding_block}\n"
        f"Source-based content brief:\n{direction[:2400]}"
    )
    return key, prompt
