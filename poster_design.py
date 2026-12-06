"""Learning objectives and page compositions for Notes Desk's illustrated posters."""
from __future__ import annotations

import json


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
        "Return only JSON with keys template (one eligible key) and briefing (a short art direction). "
        "Specify what to draw, the relationships between objects, an exact short Korean title and up to four short Korean labels. "
        "Write the exact visible Korean labels in quotation marks. Check every label against the source, preserving mechanisms, causal verbs, terminology and units. If evidence is thin, illustrate the one supported idea simply. "
        "For an analogy, label it explicitly. Eligible layouts:\n" + choices
    )


def create_poster_prompt(mode: str, brief: str) -> tuple[str, str]:
    """Keep the rendering instructions even when a text model returns a plain briefing."""
    text = brief.strip()
    if text.startswith("```"):
        text = "\n".join(text.splitlines()[1:]).removesuffix("```").strip()
    try:
        plan = json.loads(text)
    except (ValueError, TypeError):
        plan = {}
    if not isinstance(plan, dict):
        plan = {}
    suggested = plan.get("template")
    key = mode if mode != "auto" else suggested if isinstance(suggested, str) and suggested in POSTER_TEMPLATES else "concept"
    name, _, composition = POSTER_TEMPLATES[key]
    direction = plan.get("briefing")
    if not isinstance(direction, str) or not direction.strip():
        direction = text
    prompt = (
        f"Create a Korean educational wall poster in the {name} format. {composition}\n"
        "Use a flat, hand-drawn editorial illustration on warm white paper. Give the main illustration most of the canvas. "
        "Use bold ink outlines, one strong accent and one secondary color. Keep high contrast, generous margins and a clear reading order. "
        "Draw purposeful visual relationships rather than decorative icons. No photorealism, camera effects, 3D product shots, stock people or brand logos. "
        "Typeset the approved headline and correctly spelled Korean labels verbatim in large type. Do not paraphrase or add a second explanatory sentence. Preserve Latin technical terms where appropriate. "
        "No microtext, filler copy, invented statistics or footer. The viewer should be able to explain the concept from this one image.\n"
        f"Source-based content brief:\n{direction.strip()[:2400]}"
    )
    return key, prompt
