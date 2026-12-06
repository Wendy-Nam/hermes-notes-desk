"""Generate a source-grounded Mermaid flowchart from a bounded diagram plan."""
from __future__ import annotations

import json
import re


def _label(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Each node needs a label.")
    label = " ".join(value.split())[:140]
    # Mermaid's character entities preserve these characters in quoted labels.
    return label.translate(str.maketrans({"#": "#35;", '"': "#quot;", "<": "#60;", ">": "#62;"}))


def _render_plan(text: str) -> str:
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text.strip(), re.S | re.I)
    plan = json.loads(fenced[1] if fenced else text)
    if not isinstance(plan, dict):
        raise ValueError("Use an object with nodes and edges.")
    nodes, edges = plan.get("nodes"), plan.get("edges")
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 12:
        raise ValueError("Use two to twelve labeled nodes.")
    if not isinstance(edges, list) or not 1 <= len(edges) <= 20:
        raise ValueError("Use one to twenty edges.")
    lines = ["flowchart TD"]
    lines.extend(f'    n{index}["{_label(label)}"]' for index, label in enumerate(nodes, 1))
    links = set()
    for edge in edges:
        if (not isinstance(edge, list) or len(edge) not in (2, 3)
                or any(type(index) is not int or not 1 <= index <= len(nodes) for index in edge[:2])):
            raise ValueError("Edges must reference existing 1-based nodes.")
        start, end = edge[:2]
        tag = _label(edge[2]) if len(edge) == 3 else ""
        link = f'    n{start} -->|"{tag}"| n{end}' if tag else f"    n{start} --> n{end}"
        if link not in links:
            lines.append(link)
            links.add(link)
    return "\n".join(lines)


def generate_source(source: str, focus: str, model: str | None, llm_chat) -> str:
    guide = (
        "Summarize the relationships or steps in the supplied note as a Mermaid flowchart plan. "
        "Use only source evidence and prioritize the focus. Use short Korean labels while preserving technical terms. "
        "Return a JSON object with nodes (2–12 label strings) and edges (1–20 entries). "
        "An edge is [source node number, target node number] with optional third label string. Count nodes from 1. "
        "Use branches and cycles only when supported by the note. Do not add facts, directives, HTML or URLs."
    )
    messages = [
        {"role": "system", "content": guide},
        {"role": "user", "content": f"<selection>\n{focus}\n</selection>\n<source>\n{source}\n</source>"},
    ]
    for attempt in range(2):
        result, _ = llm_chat(messages, model=model, max_tokens=1400, temperature=0.2)
        try:
            return _render_plan(result)
        except ValueError as error:
            if attempt == 0:
                messages.append({"role": "user", "content": "Return a valid JSON object following the node and edge schema."})
            else:
                raise ValueError("Mermaid 흐름도 구조를 만들지 못했습니다. 다시 시도해 주세요.") from error
