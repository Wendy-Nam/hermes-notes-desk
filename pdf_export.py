"""Offline, print-first notes export using Chromium and a pinned Mermaid bundle."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from html import escape, unescape
from html.parser import HTMLParser
from itertools import accumulate
from pathlib import Path
from xml.etree import ElementTree

ASSETS = Path(__file__).resolve().parent / "assets"
MERMAID = ASSETS / "mermaid-10.9.8.min.js"
FENCE_OPEN = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
LOCAL_VISUAL = re.compile(
    r"!\[(?P<label>[^\[\]\r\n]*)\]\((?P<angle><)?(?:\./)?(?:(?P<diagram>diagrams)|images)/"
    r"(?P<name>view_[a-zA-Z0-9_.-]+\.(?(diagram)svg|(?:png|jpe?g|webp)))"
    r"(?(angle)>)(?:[ \t]+(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|\([^()\r\n]*\)))?[ \t]*\)",
    re.I,
)
INLINE_LITERAL = re.compile(r"<!--.*?-->|(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.S)
LIST_ITEM = re.compile(r"^[ ]{0,3}(?:[-*+]|[0-9]{1,9}[.)])[ \t]+")


def _fence_closes(line: str, fence: str) -> bool:
    marker = line.strip()
    return len(marker) >= len(fence) and set(marker) == {fence[0]}


def _diagram_identity(reference: dict) -> tuple:
    return (
        reference.get("kind"),
        reference.get("source") or reference.get("filename"),
        reference.get("occurrence"),
    )


def diagram_references(markdown: str) -> list[dict]:
    """Identify local Markdown diagrams and posters and their source ranges."""
    refs: list[dict] = []
    occurrences: Counter[tuple[str, str]] = Counter()
    fence, language = "", ""
    offset = fence_start = source_start = prose_start = 0
    fence_indent = list_indent = comment_end = 0
    can_start_code, indented = True, False

    def record(kind: str, field: str, value: str, start: int, end: int, *, block: bool) -> None:
        key = (kind, value)
        refs.append({"kind": kind, field: value, "occurrence": occurrences[key], "start": start, "end": end, "block": block})
        occurrences[key] += 1

    def record_mermaid(source_end: int, span_end: int) -> None:
        source = markdown[source_start:source_end].replace("\r\n", "\n").replace("\r", "\n")
        if fence_indent:
            source = re.sub(rf"(?m)^ {{1,{fence_indent}}}", "", source)
        source = source.strip()
        record("inline_mermaid", "source", source, fence_start, span_end, block=True)

    def record_assets(prose_end: int) -> None:
        prose = markdown[prose_start:prose_end]
        spans = INLINE_LITERAL.finditer(prose)
        literal = next(spans, None)
        for match in LOCAL_VISUAL.finditer(prose):
            start, end = match.span()
            while literal and literal.end() <= start:
                literal = next(spans, None)
            if literal and literal.start() <= start < literal.end():
                continue
            escape_start = start
            while escape_start and prose[escape_start - 1] == "\\":
                escape_start -= 1
            if (start - escape_start) % 2:
                continue
            kind = "inline_asset" if match["diagram"] else "inline_image"
            record(kind, "filename", match["name"], prose_start + start, prose_start + end, block=False)

    for line in markdown.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        stripped = line.strip()
        if fence:
            if _fence_closes(line, fence):
                if language == "mermaid":
                    record_mermaid(start, offset)
                fence = ""
                prose_start = offset
                can_start_code = True
            continue
        if start < comment_end:
            prose_start = offset
            continue
        leading = len(line[:len(line) - len(line.lstrip(" \t"))].expandtabs(4))
        item = LIST_ITEM.match(line)
        if item:
            list_indent = len(item[0].expandtabs(4))
        elif stripped and leading < list_indent:
            list_indent = 0
        if stripped and leading >= list_indent + 4 and (can_start_code or indented):
            record_assets(start)
            prose_start = offset
            indented = True
            continue
        if not stripped:
            can_start_code = True
            continue
        indented = False
        if leading < list_indent + 4 and line.lstrip(" \t").startswith("<!--"):
            record_assets(start)
            closing = markdown.find("-->", start)
            comment_end = len(markdown) if closing < 0 else closing + 3
            prose_start = offset
            can_start_code = True
            continue
        match = FENCE_OPEN.match(line.rstrip("\r\n"))
        if leading < list_indent + 4 and match:
            record_assets(start)
            fence, info = match.groups()
            tokens = info.lower().split(maxsplit=1)
            language = tokens[0] if tokens else ""
            fence_start, source_start, fence_indent = start, offset, leading
        can_start_code = False
    if fence and language == "mermaid":
        record_mermaid(len(markdown), len(markdown))
    elif not fence:
        record_assets(len(markdown))
    return refs


def hide_diagram_references(markdown: str, hidden: list[dict]) -> str:
    if not hidden:
        return markdown
    hidden_ids = {_diagram_identity(reference) for reference in hidden}
    sections = []
    offset = 0
    for reference in diagram_references(markdown):
        if _diagram_identity(reference) in hidden_ids:
            sections.append(markdown[offset:reference["start"]])
            if reference["block"]:
                sections.append("\n")
            offset = reference["end"]
    sections.append(markdown[offset:])
    return "".join(sections)


def mermaid_figure(source: str) -> str:
    return f'<figure class="mermaid-diagram"><pre hidden>{escape(source)}</pre></figure>'


def render_markdown(md_text: str, visual_resolver=None) -> str:
    """Self-contained clean Markdown->HTML converter for print PDF (no external runtime dependencies)."""
    source_lines = md_text.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in source_lines]
    asset_starts = {ref["start"] for ref in diagram_references(md_text) if ref["kind"] != "inline_mermaid"} if visual_resolver else set()
    offsets = [0, *accumulate(map(len, source_lines))]
    out: list[str] = []
    fence = ""
    code_lang = ""
    code_buf: list[str] = []
    list_tag = ""
    in_table = False
    quiz_open = False

    def inline(s: str) -> str:
        s = escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\[(\d{1,2}:\d{2}(?::\d{2})?|p\.\d+)\]", r'<span class="ts-badge">\1</span>', s)
        return s

    def close_list():
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = ""

    def close_table():
        nonlocal in_table
        if in_table:
            out.append("</tbody></table>")
            in_table = False

    def close_code():
        code = "\n".join(code_buf)
        if code_lang == "mermaid":
            out.append(mermaid_figure(code))
        else:
            out.append(f"<pre><code>{escape(code)}</code></pre>")

    i = 0
    while i < len(lines):
        ln = lines[i]
        if fence:
            if _fence_closes(ln, fence):
                close_code()
                fence = ""
            else:
                code_buf.append(ln)
            i += 1
            continue
        opening = FENCE_OPEN.match(ln)
        if opening:
            close_list()
            close_table()
            fence, info = opening.groups()
            code_lang = info.strip().lower().split(" ", 1)[0]
            code_buf = []
            i += 1
            continue

        s = ln.strip()
        if not s:
            close_list()
            close_table()
            i += 1
            continue
        if s == "---":
            close_list()
            close_table()
            out.append("<hr/>")
            i += 1
            continue
        quiz = re.fullmatch(r"<details(?:\s+open)?>(?:\s*<summary>(.*?)</summary>)?", s, re.I)
        heading = re.fullmatch(r"<summary>(.*?)</summary>", s, re.I) if quiz_open else None
        if quiz or heading or (quiz_open and s.lower() == "</details>"):
            close_list()
            close_table()
            if quiz:
                if quiz_open:
                    out.append("</section>")
                out.append('<section class="print-quiz">')
                quiz_open = True
                if quiz.group(1):
                    out.append(f"<h4>{inline(quiz.group(1))}</h4>")
            elif heading:
                out.append(f"<h4>{inline(heading.group(1))}</h4>")
            else:
                out.append("</section>")
                quiz_open = False
            i += 1
            continue
        if s.startswith("|") and "|" in s[1:]:
            close_list()
            cells = [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", s.strip("|"))]
            if all(re.match(r"^:?-{2,}:?$", c) for c in cells):
                i += 1
                continue
            if not in_table:
                out.append("<table><thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in cells) + "</tr></thead><tbody>")
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in cells) + "</tr>")
            i += 1
            continue
        close_table()

        local_visual = LOCAL_VISUAL.fullmatch(s)
        figure = None
        if local_visual:
            start = offsets[i] + len(ln) - len(ln.lstrip())
            if start not in asset_starts:
                local_visual = None
        else:
            figure = re.fullmatch(r"!\[([^\[\]]*)\]\((?:\./)?(images|diagrams)/([a-zA-Z0-9_.-]+)\)", s)
        if (local_visual or figure) and visual_resolver:
            close_list()
            if local_visual:
                folder = "diagrams" if local_visual["diagram"] else "images"
                image = visual_resolver(folder, local_visual["name"], local_visual["label"])
            else:
                image = visual_resolver(figure[2], figure[3], figure[1])
            out.append(f'<figure class="supplemental-visual">{image}</figure>' if image
                       else '<p class="diagram-error">시각 자료를 불러오지 못했습니다.</p>')
            i += 1
            continue

        m_h = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m_h:
            close_list()
            lvl = len(m_h.group(1))
            out.append(f"<h{lvl}>{inline(m_h.group(2))}</h{lvl}>")
            i += 1
            continue
        if s.startswith("> "):
            close_list()
            bq_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                bq_lines.append(lines[i].strip()[1:].lstrip())
                i += 1
            first = bq_lines[0] if bq_lines else ""
            cm = re.match(r"^\[!(SUMMARY|TIP|WARNING|QUOTE|NOTE)\]\s*(.*)$", first, re.I)
            if cm:
                ctype = cm.group(1).upper()
                cbody = ([cm.group(2)] if cm.group(2) else []) + bq_lines[1:]
                lbl = {"SUMMARY": "핵심 요약", "TIP": "비유 · 실무 팁", "WARNING": "주의사항", "QUOTE": "원문 핵심 발화", "NOTE": "참고"}[ctype]
                inner_html = "<br/>".join(inline(x) for x in cbody if x)
                out.append(f'<div class="callout callout-{ctype.lower()}"><div class="callout-title">{lbl}</div><div class="callout-body">{inner_html}</div></div>')
            else:
                out.append("<blockquote>" + "<br/>".join(inline(x) for x in bq_lines) + "</blockquote>")
            continue
        m_li = re.match(r"^([-*]|(\d+)\.)\s+(.+)$", s)
        if m_li:
            number = m_li.group(2)
            tag = "ol" if number else "ul"
            if list_tag != tag:
                close_list()
                out.append(f'<ol start="{number}">' if number else "<ul>")
                list_tag = tag
            item_txt = m_li.group(3)
            if item_txt.startswith("[ ] "):
                out.append(f'<li class="todo">☐ {inline(item_txt[4:])}</li>')
            elif item_txt.startswith(("[x] ", "[X] ")):
                out.append(f'<li class="todo done">☑ {inline(item_txt[4:])}</li>')
            else:
                out.append(f"<li>{inline(item_txt)}</li>")
            i += 1
            continue
        close_list()
        out.append(f"<p>{inline(s)}</p>")
        i += 1

    close_list()
    close_table()
    if fence:
        close_code()
    if quiz_open:
        out.append("</section>")
    return "\n".join(out)


class _PrintBlocks(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.html = html
        self.offsets = [0, *accumulate(map(len, html.splitlines(keepends=True)))]
        self.stack: list[str] = []
        self.blocks: list[tuple[int, int, str]] = []
        self.start = 0
        self.words: list[str] = []

    def _html_offset(self) -> int:
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "hr", "img"):
            return
        if not self.stack:
            self.start = self._html_offset()
            self.words = []
        self.stack.append(tag)

    def handle_data(self, data):
        if self.stack:
            self.words.append(data)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
            if not self.stack:
                end = self.html.index(">", self._html_offset()) + 1
                words = _passage_print_key("".join(self.words))
                if words:
                    self.blocks.append((self.start, end, words))


def _passage_print_key(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[((?:\d{1,2}:)?\d{1,2}:\d{2})\]", r"\1", text)
    return re.sub(r"[\s*_☐☑~]", "", text)


def place_passage_visuals(html: str, placements: list[tuple[dict, str]]) -> str:
    """Place visual markup around the printed block that contains the reader's selected text."""
    if not placements:
        return html
    parser = _PrintBlocks(html)
    parser.feed(html)
    insertions = {}
    for anchor, figure in placements:
        target = _passage_print_key(anchor["text"])
        offset = len(html)
        occurrence = anchor["occurrence"]
        for i, (start, end, words) in enumerate(parser.blocks):
            # The print converter emits separate paragraphs for consecutive source lines.
            # A single reader block can therefore match the concatenation of those lines.
            next_block = i + 1
            while len(words) < len(target) and target.startswith(words) and next_block < len(parser.blocks):
                _, end, follow = parser.blocks[next_block]
                next_block += 1
                words += follow
            if target and (words == target or len(anchor["text"]) == 1200 and words.startswith(target)):
                if occurrence == 0:
                    offset = start if anchor["side"] == "before" else end
                    break
                occurrence -= 1
        insertions.setdefault(offset, []).append(figure)
    for offset, figures in sorted(insertions.items(), reverse=True):
        html = html[:offset] + "\n".join(figures) + html[offset:]
    return html


class _SvgSections(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.html = html
        self.line_offsets = [0, *accumulate(map(len, html.splitlines(keepends=True)))]
        self.sections: list[str] = []
        self.depth = 0
        self.start = 0

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag == "svg":
            if not self.depth:
                self.start = self._offset()
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == "svg" and self.depth:
            self.depth -= 1
            if not self.depth:
                end = self.html.index(">", self._offset())
                self.sections.append(self.html[self.start : end + 1])

    def handle_startendtag(self, tag, attrs):
        pass


def _svg_images(diagram: Path) -> list[str]:
    source = diagram.read_text(encoding="utf-8")
    parser = _SvgSections(source)
    parser.feed(source)
    images = []
    for svg in parser.sections:
        if re.search(r"<!\s*(?:doctype|entity)\b", svg, re.IGNORECASE):
            continue
        # Older generated HTML sometimes contains HTML entities or bare ampersands in labels.
        svg = re.sub(
            r"&(?!amp;|lt;|gt;|quot;|apos;|#(?:\d+|x[0-9a-fA-F]+);)([A-Za-z][A-Za-z0-9]*;)?",
            lambda match: escape(unescape(match.group())), svg,
        )
        try:
            root = ElementTree.fromstring(svg)
        except ElementTree.ParseError:
            continue
        if root.tag == "svg":
            svg = svg[:4] + ' xmlns="http://www.w3.org/2000/svg"' + svg[4:]
        elif root.tag != "{http://www.w3.org/2000/svg}svg":
            continue
        # Images render in SVG's restricted image mode, isolated from the print document.
        images.append(_image(svg.encode("utf-8"), "image/svg+xml", "노트 도해"))
    return images


def _image(content: bytes, media_type: str, label: str) -> str:
    data = base64.b64encode(content).decode("ascii")
    return f'<img src="data:{media_type};base64,{data}" alt="{escape(label)}">'


def raster_media_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def inline_visual(directory: Path, folder: str, filename: str, label: str, prefix: str) -> str | None:
    if folder not in ("images", "diagrams") or not filename.startswith(prefix):
        return None
    asset_dir = (directory / folder).resolve()
    path = (asset_dir / filename).resolve()
    if path.parent != asset_dir or not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if folder == "images":
        media_type = raster_media_type(data)
        return _image(data, media_type, label) if media_type else None
    if path.suffix.lower() != ".svg" or re.search(rb"<!\s*(?:doctype|entity)\b", data, re.I):
        return None
    try:
        svg = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    return _image(data, "image/svg+xml", label) if svg.tag == "{http://www.w3.org/2000/svg}svg" else None


def supplemental_visuals(diagrams: list[Path], images: list[Path]) -> str:
    unavailable = '<p class="diagram-error">이 시각 자료를 인쇄하지 못했습니다.</p>'
    figures = []
    for diagram in diagrams:
        try:
            svg_images = _svg_images(diagram)
        except (OSError, UnicodeError, ValueError):
            svg_images = []
        figures.extend(f'<figure class="supplemental-visual">{image}</figure>' for image in svg_images)
        if not svg_images:
            figures.append(unavailable)
    for image in images:
        try:
            data = image.read_bytes()
        except OSError:
            figures.append(unavailable)
        else:
            media_type = raster_media_type(data)
            figures.append(f'<figure class="supplemental-visual">{_image(data, media_type, "노트 이미지")}</figure>'
                           if media_type else unavailable)
    if not figures:
        return ""
    return '<section><h2>시각 자료</h2>' + "\n".join(figures) + "</section>"


def pinned_questions(questions: list[dict]) -> str:
    if not questions:
        return ""
    cards = []
    for question in questions:
        quote = question.get("quote")
        excerpt = f"<blockquote>{escape(quote)}</blockquote>" if quote else ""
        cards.append(
            '<div class="qa-card">'
            f'<p class="qa-question">{escape(question.get("question", ""))}</p>'
            + excerpt + render_markdown(question.get("answer", "")) + "</div>"
        )
    return '<section><h2>질문과 답변</h2>' + "\n".join(cards) + "</section>"


def _chromium() -> str:
    configured = os.environ.get("NOTES_DESK_CHROMIUM")
    if configured:
        binary = shutil.which(configured)
    else:
        binary = next(
            (path for name in (
                "chromium", "chromium-browser", "google-chrome",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ) if (path := shutil.which(name))),
            None,
        )
    if not binary:
        raise RuntimeError("PDF 내보내기에 Chromium이 필요합니다. Chromium을 설치하거나 NOTES_DESK_CHROMIUM을 설정하세요.")
    return binary


def _print_source(title: str, category: str, details: list[str], content: str) -> str:
    scripts = [(ASSETS / "render-mermaid.js").read_text(encoding="utf-8")]
    if 'class="mermaid-diagram"' in content:
        scripts.insert(0, MERMAID.read_text(encoding="utf-8"))
    digests = [base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii") for script in scripts]
    script_sources = " ".join(f"'sha256-{digest}'" for digest in digests)
    policy = (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        f"script-src {script_sources}; base-uri 'none'; form-action 'none'"
    )
    category_html = f'<p class="category">{escape(category)}</p>' if category else ""
    metadata_html = f'<p class="meta">{escape(" · ".join(details))}</p>' if details else ""
    style = (ASSETS / "pdf-export.css").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>{escape(title)}</title>
<style>{style}</style>
</head>
<body data-print-state="pending">
<header>{category_html}<h1>{escape(title)}</h1>{metadata_html}</header>
<main>{content}</main>
{''.join(f'<script>{script}</script>' for script in scripts)}
</body>
</html>"""


def write_pdf(path: Path, *, title: str, category: str, details: list[str], content: str) -> int:
    """Write a finished PDF atomically, returning the count of unavailable visuals."""
    browser = _chromium()
    with tempfile.TemporaryDirectory(prefix=".print-", dir=path.parent) as tmp:
        folder = Path(tmp)
        page = folder / "notes.html"
        pending = folder / "notes.pdf"
        chromium = [
            browser, "--headless", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
            "--no-first-run", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND", f"--user-data-dir={folder / 'profile'}",
        ]
        page.write_text(_print_source(title, category, details, content), encoding="utf-8")
        first = subprocess.run(
            [*chromium, "--virtual-time-budget=5000", "--dump-dom", page.as_uri()],
            capture_output=True, text=True, encoding="utf-8", timeout=45,
        )
        body = re.search(r'<body\b[^>]*data-print-state="ready"[^>]*>', first.stdout)
        if first.returncode or not body:
            raise RuntimeError("PDF의 글꼴이나 도표 준비를 마치지 못했습니다.")
        page.write_text(first.stdout, encoding="utf-8")
        result = subprocess.run(
            [*chromium, "--no-pdf-header-footer", f"--print-to-pdf={pending}", page.as_uri()],
            capture_output=True, timeout=45,
        )
        if result.returncode or not pending.is_file():
            raise RuntimeError("Chromium에서 PDF 파일을 만들지 못했습니다.")
        with pending.open("rb") as pdf:
            if pdf.read(5) != b"%PDF-":
                raise RuntimeError("Chromium에서 유효한 PDF 파일을 만들지 못했습니다.")
        pending.replace(path)
        failed = re.search(r'data-diagram-failures="(\d+)"', body.group())
        return int(failed.group(1)) if failed else 0
