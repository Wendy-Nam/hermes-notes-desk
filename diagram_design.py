"""Editorial SVG design briefs and static, self-contained diagram output."""

import html
import math
import unicodedata

import yaml
import re
import xml.etree.ElementTree as ET
from pathlib import Path

# Layout rules follow the diagram-design skill (SKILL.md §3 visual-type guide, 44 types;
# /opt/data/profiles/creator/skills/diagram-design/SKILL.md on the Hermes server).
# Keep a built-in brief for standalone installs; this subset is the note-relevant forms
# the local SVG renderer can lay out from a nodes/edges plan.
TYPES = {
    "architecture": (
        "구성도",
        "architecture",
        "Group components by boundary and connect only real dependencies.",
    ),
    "flowchart": (
        "의사결정 흐름도",
        "flowchart",
        "Separate decisions from actions. Label branches with their actual conditions.",
    ),
    "layers": (
        "계층도",
        "layers",
        "Stack four to six horizontal bands in hierarchy order. Emphasize just one layer.",
    ),
    "timeline": (
        "타임라인",
        "timeline",
        "Place dated events along a baseline, or label ordinal stages when times are unknown. Alternate annotations.",
    ),
    "swimlane": (
        "역할별 흐름도",
        "swimlane",
        "Use horizontal lanes for actors and orthogonal arrows for handoffs.",
    ),
    "delta": (
        "전후 비교",
        "architecture-delta",
        "Align before and after around a shared baseline. Link corresponding components and explain what changed.",
    ),
    "tree": (
        "개념 트리",
        "tree",
        "Fan from the root to two levels of grouped concepts. Draw elbows before nodes.",
    ),
    "loop": (
        "순환 구조",
        "loop",
        "Arrange a genuine feedback loop clockwise. Indicate what the last stage returns to the first.",
    ),
    "quadrant": (
        "사분면",
        "quadrant",
        "Use two explicitly named axes. Position a few labeled concepts in quadrants, based only on evidence in the note.",
    ),
    "process": (
        "과정 흐름도",
        "process",
        "Sequence end-to-end steps in strict order, one actor handoff per edge. No branching unless the source has one.",
    ),
    "sequence": (
        "순서 교환도",
        "sequence",
        "List messages in chronological exchange order between named actors. Each label names sender, receiver, and the exchange.",
    ),
    "state": (
        "상태 전이도",
        "state",
        "Name each state as a node and label every edge with its trigger or guard condition.",
    ),
    "nested": (
        "포함 구조도",
        "nested",
        "Show containment, not sequence: a parent scope holds grouped children. Depth is the column; edges go parent to child.",
    ),
    "orgchart": (
        "조직도",
        "org-chart",
        "Put the root owner at the top and fan out one level per column to teams or people with their remit.",
    ),
    "dependency": (
        "의존성 그래프",
        "dependency",
        "Draw what-depends-on-what as directed edges, including cycles a tree cannot express. Label non-obvious dependencies.",
    ),
    "fishbone": (
        "원인-결과도",
        "fishbone",
        "Group causes by category around one effect. The effect is the last node; every cause edges into it.",
    ),
    "kanban": (
        "칸반 보드",
        "kanban",
        "Group cards into status columns taken from the source; column is the state index and tag names the state.",
    ),
    "pyramid": (
        "피라미드",
        "pyramid",
        "Stack ranked bands apex-first, narrowing toward the top. Order nodes from apex to base.",
    ),
    "comparison": (
        "비교표",
        "architecture-delta",
        "Align two options side by side per criterion. Label is the criterion, detail is option A, after is option B.",
    ),
    "matrix": (
        "매트릭스 표",
        "heatmap",
        "Cross-tabulate items in a row-major grid; each cell label is the item and detail its value or score from the source.",
    ),
    "venn": (
        "집합 겹침도",
        "venn",
        "Overlap two or three sets whose shared members are the story. Each node is one set.",
    ),
    "gantt": (
        "간트 차트",
        "gantt",
        "One horizontal bar per task over time. Tag is a numeric start-end range in a single unit named in the source.",
    ),
}
ALIASES = {
    "layer-stack": "layers", "before-after": "delta", "concept-map": "tree",
    "mind-map": "tree", "org-chart": "orgchart", "state-machine": "state",
    "dependency-graph": "dependency", "funnel": "pyramid",
    "comparison-table": "comparison", "matrix-table": "matrix", "process-steps": "process",
}
SVG_NS = "http://www.w3.org/2000/svg"


def design_brief(
    requested: str, data_root: Path, skill_path: str, profile: Path
) -> str:
    key = ALIASES.get(requested.lower().replace(" ", "-"), requested.lower())
    brief = "\n".join(f"{k} ({name}): {rule}" for k, (name, _, rule) in TYPES.items())
    if key in TYPES:
        name, ref_name, rule = TYPES[key]
        brief = f"Required layout: {name}. {rule}"
        roots = [Path(skill_path)] if skill_path else []
        roots += [
            data_root / "skills/diagram-design",
            *sorted(data_root.glob("profiles/*/skills/diagram-design")),
        ]
        for root in roots:
            ref = root / "references" / f"type-{ref_name}.md"
            if ref.is_file():
                brief += "\nLayout guide:\n" + ref.read_text(encoding="utf-8")[:4500]
                break
    elif key != "auto":
        brief += f"\nRequested visual type: {requested[:80]}."
    else:
        brief += (
            "\nChoose the layout whose spatial relationships best explain this source."
        )
    if profile.is_file():
        brief += (
            "\nProject design tokens:\n" + profile.read_text(encoding="utf-8")[:1600]
        )
    return brief


def _lines(value: str, max_width: float, size: int, count: int) -> list[str]:
    lines, line, used = [], "", 0.0
    for char in " ".join(str(value).split()):
        unit = size * (
            1.0 if unicodedata.east_asian_width(char) in ("W", "F") else 0.66
        )
        if used + unit > max_width and line:
            lines.append(line.rstrip())
            line, used = "", 0.0
            if len(lines) == count:
                lines[-1] = lines[-1][:-1] + "…"
                return lines
        line += char
        used += unit
    return lines + ([line.rstrip()] if line else [])


def render_plan(plan: dict, requested: str, profile: Path | None = None) -> str:
    kind = ALIASES.get(requested, requested)
    if kind not in TYPES:
        kind = ALIASES.get(str(plan.get("type", "")), str(plan.get("type", "")))
    nodes = plan.get("nodes")
    if kind not in TYPES or not isinstance(nodes, list) or not 2 <= len(nodes) <= 8:
        raise ValueError("도해에 필요한 유형 또는 항목이 부족합니다.")
    if any(
        not isinstance(n, dict)
        or not isinstance(n.get("label"), str)
        or not n["label"].strip()
        for n in nodes
    ):
        raise ValueError("도해 항목에 이름이 필요합니다.")
    title = str(plan.get("title") or "").strip()
    if not title:
        raise ValueError("도해 제목이 필요합니다.")
    palette = {
        "paper": "#faf9f6",
        "ink": "#252b35",
        "muted": "#536070",
        "accent": "#bf4b29",
        "rule_solid": "#c9cfd0",
    }
    if profile and profile.is_file():
        config = yaml.safe_load(profile.read_text(encoding="utf-8"))
        tokens = config.get("tokens") if isinstance(config, dict) else None
        tokens = tokens if isinstance(tokens, dict) else {}
        for key in palette:
            if re.fullmatch(r"#[a-fA-F0-9]{6}", str(tokens.get(key, ""))):
                palette[key] = tokens[key]
    paper, ink, muted, accent, rule = (
        palette[k] for k in ("paper", "ink", "muted", "accent", "rule_solid")
    )
    root = ET.Element(
        "svg",
        {
            "xmlns": SVG_NS,
            "width": "100%",
            "role": "img",
            "aria-labelledby": "heading description",
            "font-family": "Pretendard, Noto Sans CJK KR, sans-serif",
        },
    )
    ET.SubElement(root, "title", id="heading").text = title
    ET.SubElement(root, "desc", id="description").text = str(plan.get("takeaway") or "")

    def elem(tag, **attrs):
        return ET.SubElement(
            root, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()}
        )

    def text(
        x, y, value, width, size=18, weight=450, color=ink, rows=2, anchor="start"
    ):
        t = elem(
            "text",
            x=x,
            y=y,
            font_size=size,
            font_weight=weight,
            fill=color,
            text_anchor=anchor,
        )
        for i, line in enumerate(_lines(value, width, size, rows)):
            ET.SubElement(
                t, "tspan", x=str(x), dy=str(round(size * 1.38) if i else 0)
            ).text = line

    def rect(x, y, w, h, fill, stroke="none", rx=0):
        return elem(
            "rect", x=x, y=y, width=w, height=h, fill=fill, stroke=stroke, rx=rx
        )

    def line(x1, y1, x2, y2, color=rule, thick=1):
        elem("line", x1=x1, y1=y1, x2=x2, y2=y2, stroke=color, stroke_width=thick)

    backdrop = rect(0, 0, 960, 1, paper)
    text(44, 39, TYPES[kind][0], 880, 15, 650, accent, 1)
    text(44, 86, title, 872, 31, 700, rows=2)
    y0 = 164
    line(44, y0 - 17, 916, y0 - 17)
    total = len(nodes)
    if kind in ("delta", "comparison"):
        before = str(plan.get("before_label") or "이전")
        after = str(plan.get("after_label") or "이후")
        text(261, y0 + 26, before, 290, 19, 700, muted, 1)
        text(595, y0 + 26, after, 286, 19, 700, accent, 1)
        y0 += 46
        for i, n in enumerate(nodes):
            if not n.get("after"):
                raise ValueError("비교 도해에는 전후 설명이 필요합니다.")
            y = y0 + 95 * i
            rect(575, y, 341, 95, "#f7eae1")
            text(48, y + 33, n["label"], 178, 18, 650)
            text(261, y + 30, n.get("detail", ""), 292, 16, rows=3)
            text(595, y + 30, n["after"], 294, 16, rows=3)
            line(44, y + 95, 916, y + 95)
        end = y0 + 95 * total
    elif kind == "swimlane":
        actors = [str(n.get("tag") or "").strip() for n in nodes]
        if not all(actors):
            raise ValueError("역할별 흐름도에는 각 단계의 담당 역할(tag)이 필요합니다.")
        lanes = list(dict.fromkeys(actors))
        cell = 730 / total
        card = cell - 20
        for j, actor in enumerate(lanes):
            y = y0 + j * 98
            rect(44, y, 872, 96, "#f3f0e9" if j % 2 == 0 else "#fff", rule)
            text(57, y + 41, actor, 107, 16, 650)
        centers = [
            (176 + cell * (i + 0.5), y0 + 48 + lanes.index(actor) * 98)
            for i, actor in enumerate(actors)
        ]
        for (x1, y1), (x2, y2) in zip(centers, centers[1:]):
            left, right = x1 + card / 2, x2 - card / 2
            elem(
                "path",
                d=f"M{left} {y1} H{left + 10} V{y2} H{right} m-5 -3 l5 3 -5 3",
                fill="none",
                stroke=muted,
                stroke_width=2,
            )
        for i, (n, (x, y)) in enumerate(zip(nodes, centers)):
            rect(x - card / 2, y - 29, card, 58, "#fff", accent if i == 0 else muted, 5)
            text(x, y - 2, n["label"], card - 10, 15, 620, rows=2, anchor="middle")
        end = y0 + len(lanes) * 98
    elif kind == "pyramid":
        for i, n in enumerate(nodes):
            frac = 0.34 + 0.66 * (i / (total - 1) if total > 1 else 1)
            w = 872 * frac
            x = 480 - w / 2
            y = y0 + i * 84
            rect(x, y, w, 80, "#f7eae1" if i == 0 else "#fff", accent if i == 0 else rule, 3)
            text(480, y + 36, n["label"], w - 24, 20, 650, anchor="middle")
            text(480, y + 62, n.get("detail", ""), w - 24, 15, 450, muted, 1, "middle")
        end = y0 + total * 84
    elif kind == "matrix":
        cols = 3 if total >= 6 else 2
        rows = (total + cols - 1) // cols
        cell_w, cell_h = 872 / cols, 110
        for i, n in enumerate(nodes):
            x = 44 + (i % cols) * cell_w
            y = y0 + (i // cols) * cell_h
            rect(x + 3, y + 3, cell_w - 6, cell_h - 6, "#fff", rule, 4)
            text(x + 22, y + 42, n["label"], cell_w - 44, 19, 650)
            text(x + 22, y + 76, n.get("detail", ""), cell_w - 44, 16, 450, muted, 2)
        end = y0 + rows * cell_h
    elif kind == "venn":
        if total not in (2, 3):
            raise ValueError("집합 겹침도에는 2~3개 집합이 필요합니다.")
        cy = y0 + 170
        centers = [(365, cy), (595, cy)] if total == 2 else [
            (480, cy - 85), (365, cy + 75), (595, cy + 75)
        ]
        for cx, cy0 in centers:
            elem(
                "circle", cx=cx, cy=cy0, r=175, fill="none",
                stroke=accent, stroke_width=2,
            )
        offsets = [(-95, -20), (95, -20)] if total == 2 else [(-48, -120), (-95, 85), (95, 85)]
        for n, (cx, cy0), (dx, dy) in zip(nodes, centers, offsets):
            text(cx + dx, cy0 + dy, n["label"], 170, 19, 650, anchor="middle")
            text(cx + dx, cy0 + dy + 30, n.get("detail", ""), 170, 14, 450, muted, 2, "middle")
        end = cy + 190
    elif kind == "gantt":
        spans = []
        for n in nodes:
            nums = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", str(n.get("tag") or ""))]
            spans.append((nums[0], nums[1]) if len(nums) >= 2 else None)
        max_end = max((s[1] for s in spans if s), default=None)
        for i, n in enumerate(nodes):
            y = y0 + i * 84
            text(44, y + 36, n["label"], 196, 18, 650)
            line(260, y + 32, 916, y + 32)
            if spans[i] and max_end:
                start, stop = spans[i]
                bx = 260 + 656 * max(0.0, min(start, max_end)) / max_end
                bw = max(24.0, 656 * max(0.0, stop - start) / max_end)
            else:
                bx = 260 + 656 * (i * 0.12 % 0.5)
                bw = 656 * 0.4
            rect(bx, y + 16, min(bw, 916 - bx), 34, "#f0ede6" if i % 2 else "#faece4", rule, 4)
            text(260, y + 72, n.get("detail", ""), 388, 15, 450, muted, 1)
        end = y0 + total * 84
    elif kind in ("layers", "timeline"):
        for i, n in enumerate(nodes):
            y = y0 + i * 84
            if kind == "timeline":
                line(67, y, 67, y + 84)
                elem("circle", cx=67, cy=y + 32, r=7, fill=accent if i == 0 else ink)
                text(92, y + 37, n.get("tag") or f"{i + 1:02}", 140, 16, 600, muted)
            else:
                rect(44, y, 872, 80, ("#f0ede6" if i % 2 == 0 else "#fff"), rule, 3)
                text(
                    63,
                    y + 36,
                    n.get("tag") or f"{i + 1:02}",
                    143,
                    16,
                    650,
                    accent if i == 0 else muted,
                )
            text(240, y + 34, n["label"], 224, 21, 650)
            text(496, y + 30, n.get("detail", ""), 388, 17, rows=2)
        end = y0 + total * 84
    elif kind == "quadrant":
        if total != 4:
            raise ValueError("사분면에는 네 가지 항목이 필요합니다.")
        x_caption = str(plan.get("x_axis") or "")
        y_caption = str(plan.get("y_axis") or "")
        if not x_caption or not y_caption:
            raise ValueError("사분면의 두 축이 필요합니다.")
        text(64, y0 + 20, y_caption, 700, 16, 650, muted, 1)
        y0 += 40
        for i, n in enumerate(nodes):
            x = 64 + i % 2 * 423
            y = y0 + i // 2 * 142
            rect(x, y, 422, 141, "#f7eae1" if i == 1 else "#fff", rule)
            text(x + 22, y + 46, n["label"], 379, 23, 650)
            text(x + 22, y + 87, n.get("detail", ""), 379, 17)
        end = y0 + 320
        text(907, end - 8, x_caption, 790, 16, 650, muted, 1, "end")
    elif kind == "loop":
        # Stations follow the cycle clockwise. The gaps between arcs indicate direction.
        cx, cy = 480, y0 + 160
        for i, n in enumerate(nodes):
            a = -math.pi / 2 + 2 * math.pi * i / total
            nx = cx + 310 * math.cos(a)
            ny = cy + 129 * math.sin(a)
            if i == 0:
                elem(
                    "ellipse",
                    cx=cx,
                    cy=cy,
                    rx=310,
                    ry=129,
                    fill="none",
                    stroke=rule,
                    stroke_width=3,
                )
            # Short tangent arrow halfway between successive stations.
            mid = a + math.pi / total
            mx = cx + 310 * math.cos(mid)
            my = cy + 129 * math.sin(mid)
            angle = math.degrees(math.atan2(129 * math.cos(mid), -310 * math.sin(mid)))
            elem(
                "path",
                d="M -7 -4 L 3 0 L -7 4",
                fill="none",
                stroke=muted,
                stroke_width=2,
                transform=f"translate({mx:.2f} {my:.2f}) rotate({angle:.2f})",
            )
            rect(nx - 91, ny - 25, 182, 54, "#faece4" if i == 0 else "#fff", rule, 6)
            text(nx, ny - 1, n["label"], 164, 16, 650, rows=2, anchor="middle")
        end = cy + 185
    else:
        # Graph columns are assigned by the model from the source relationships.
        groups = [[] for _ in range(3)]
        for i, n in enumerate(nodes):
            try:
                col = int(n.get("column", i * 3 // total))
            except (ValueError, TypeError):
                col = i * 3 // total
            groups[max(0, min(2, col))].append(i)
        groups = [g for g in groups if g]
        rows = max(map(len, groups))
        height = max(170, rows * 112)
        positions = {}
        col_width = 872 / len(groups)
        box_w = min(248, col_width - 40)
        for col, g in enumerate(groups):
            for row, idx in enumerate(g):
                positions[idx] = (
                    44 + col_width * (col + 0.5),
                    y0 + (row + 0.5) * height / len(g),
                )
        if kind == "architecture":
            for col, group in enumerate(groups):
                rect(
                    48 + col * col_width,
                    y0 + 2,
                    col_width - 8,
                    height - 4,
                    "#f1efea",
                    rule,
                    7,
                )
        edges = plan.get("edges") or []
        if not isinstance(edges, list):
            raise ValueError("연결 목록(edges)은 배열이어야 합니다.")
        decisions = set()
        origins = [
            e[0]
            for e in edges
            if isinstance(e, list) and len(e) >= 2 and type(e[0]) == int
        ]
        for edge in edges:
            if (
                not isinstance(edge, list)
                or len(edge) not in (2, 3)
                or any(type(i) != int or i not in positions for i in edge[:2])
            ):
                continue
            src, dst = edge[:2]
            if origins.count(src) > 1:
                decisions.add(src)
            if src == dst:
                continue
            x1, y1 = positions[src]
            x2, y2 = positions[dst]
            if x2 == x1:
                continue
            sign = 1 if x2 > x1 else -1
            x1 += sign * box_w / 2
            x2 -= sign * box_w / 2
            mid = (x1 + x2) / 2
            elem(
                "path",
                d=f"M{x1} {y1} H{mid} V{y2} H{x2}",
                fill="none",
                stroke=muted,
                stroke_width=2,
            )
            elem(
                "path",
                d=f"M{x2 - 8 * sign} {y2 - 4} L{x2} {y2} L{x2 - 8 * sign} {y2 + 4}",
                fill="none",
                stroke=muted,
                stroke_width=2,
            )
            if len(edge) == 3 and str(edge[2]).strip():
                ey = (y1 + y2) / 2 - 7
                rect(mid - 28, ey - 13, 56, 18, paper)
                text(mid, ey, edge[2], 54, 12, 550, muted, 1, "middle")
        for i, n in enumerate(nodes):
            x, y = positions[i]
            if kind == "flowchart" and (n.get("decision") is True or i in decisions):
                elem(
                    "polygon",
                    points=f"{x - box_w / 2},{y} {x},{y - 52} {x + box_w / 2},{y} {x},{y + 52}",
                    fill="#faece4",
                    stroke=accent,
                )
                text(
                    x, y - 3, n["label"], box_w * 0.60, 16, 650, rows=2, anchor="middle"
                )
                continue
            rect(
                x - box_w / 2,
                y - 46,
                box_w,
                92,
                "#faece4" if i == 0 else "#fff",
                accent if i == 0 else rule,
                7,
            )
            text(x, y - 14, n["label"], box_w - 22, 18, 660, rows=1, anchor="middle")
            text(
                x, y + 13, n.get("detail", ""), box_w - 22, 14, 450, muted, 2, "middle"
            )
        end = y0 + height
    takeaway = str(plan.get("takeaway") or "").strip()
    if takeaway:
        line(44, end + 16, 916, end + 16)
        text(48, end + 46, takeaway, 858, 17, 550, rows=2)
    h = int(end + (94 if takeaway else 28))
    root.set("viewBox", f"0 0 960 {h}")
    backdrop.set("height", str(h))
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>"
        + html.escape(title)
        + "</title><style>body{margin:0;background:#faf9f6}svg{display:block;width:100%;height:auto}</style>"
        "</head><body>" + ET.tostring(root, encoding="unicode") + "</body></html>"
    )
