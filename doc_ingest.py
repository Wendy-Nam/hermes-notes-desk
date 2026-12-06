#!/usr/bin/env python3
"""doc_ingest.py — Universal study material ingestor for notes-desk.

Supports:
  - PDF (pypdf/pdftotext + pdftoppm slide rendering + Vision diagram/table extraction)
  - PPTX (python-pptx slides, notes, tables)
  - DOCX (python-docx paragraphs, tables)
  - MD / TXT
  - YouTube URL (yt-dlp subtitles or audio -> Groq Whisper verbose_json)
  - GitHub repo URL (shallow clone -> README, tree, .ipynb cells, key code files)
  - Web article URL (HTML text & title extraction)

100% env-configurable and free of hardcoded personal data.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html as _html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

APP_DIR = Path(os.environ.get("NOTES_DESK_APP_DIR") or Path(__file__).resolve().parent)
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import notes_engine as ne  # noqa: E402


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9가-힣_-]+", "-", name).strip("-")
    return s[:70] or "study"


def _describe_page_image(png_path: Path, page_num: int, text_hint: str = "") -> str:
    b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
    prompt = (
        f"이 이미지는 문서/슬라이드의 {page_num}페이지다. "
        "도표, 아키텍처 그림, 차트, 수식, 표에 담긴 정보와 핵심 요지를 누락 없이 한국어로 설명하라. "
        "이미 텍스트로 추출된 내용과 겹치는 단순 장식은 생략하고 시각 정보 위주로 작성하라."
    )
    if text_hint.strip():
        prompt += f"\n(기존 추출 텍스트 참고: {text_hint[:400]})"
    try:
        out, _ = ne.llm_chat(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                }
            ],
            model=ne.VISION_MODEL,
            max_tokens=1000,
            temperature=0.1,
            timeout=90,
        )
        return out.strip()
    except Exception:
        return ""


def extract_pdf(file_path: Path, item_id: str, *, vision_cap: int = 12, preview_cap: int = 24) -> tuple[str, dict[str, Any]]:
    import pypdf

    reader = pypdf.PdfReader(str(file_path))
    total_pages = len(reader.pages)
    page_texts: list[str] = []
    for i, pg in enumerate(reader.pages, 1):
        try:
            txt = (pg.extract_text() or "").strip()
        except Exception:
            txt = ""
        page_texts.append(txt)

    # Render preview PNGs via pdftoppm for Split View & Vision fallback
    pages_dir = ne.item_dir(item_id) / "pages"
    if shutil.which("pdftoppm") and total_pages > 0:
        max_render = min(total_pages, preview_cap)
        try:
            subprocess.run(
                [
                    "pdftoppm", "-png", "-r", "130",
                    "-f", "1", "-l", str(max_render),
                    str(file_path), str(pages_dir / "page"),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
            )
        except Exception:
            pass

    rendered = sorted(pages_dir.glob("page*.png"))
    vision_used = 0
    enriched_blocks: list[str] = []
    for idx in range(1, total_pages + 1):
        txt = page_texts[idx - 1]
        vision_note = ""
        # Hybrid vision pass for low-text / slide-heavy pages
        if len(txt) < 180 and vision_used < vision_cap and idx <= len(rendered):
            png = rendered[idx - 1]
            vdesc = _describe_page_image(png, idx, txt)
            if vdesc:
                vision_note = f"\n[슬라이드/도표 시각 해설]\n{vdesc}"
                vision_used += 1
        block = f"## [p.{idx}]\n{txt}{vision_note}".strip()
        enriched_blocks.append(block)

    return "\n\n".join(enriched_blocks), {"pages": total_pages, "vision_pages": vision_used, "source_type": "pdf"}


def extract_pptx(file_path: Path) -> tuple[str, dict[str, Any]]:
    from pptx import Presentation

    prs = Presentation(str(file_path))
    blocks: list[str] = []
    for idx, slide in enumerate(prs.slides, 1):
        lines: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                t = shape.text_frame.text.strip()
                if t:
                    lines.append(t)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    lines.append(" | ".join(cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append(f"[발표자 노트] {notes}")
        blocks.append(f"## [p.{idx}]\n" + "\n".join(lines))
    return "\n\n".join(blocks), {"pages": len(prs.slides), "source_type": "pptx"}


def extract_docx(file_path: Path) -> tuple[str, dict[str, Any]]:
    from docx import Document

    doc = Document(str(file_path))
    blocks: list[str] = []
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        style = (para.style.name or "").lower()
        if "heading 1" in style:
            blocks.append(f"## {t}")
        elif "heading 2" in style:
            blocks.append(f"### {t}")
        else:
            blocks.append(t)
    for tbl in doc.tables:
        t_rows = []
        for r in tbl.rows:
            t_rows.append(" | ".join(c.text.strip().replace("\n", " ") for c in r.cells))
        if t_rows:
            blocks.append("\n".join(t_rows))
    return "\n\n".join(blocks), {"source_type": "docx"}


def _parse_vtt_srt(text: str) -> str:
    blocks: list[str] = []
    cur_ts = ""
    last_line = ""
    ts_pat = re.compile(r"(\d{2}:)?(\d{2}:\d{2})[.,]\d+\s*-->")
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")) or s.isdigit():
            continue
        m = ts_pat.match(s)
        if m:
            cur_ts = (m.group(1) or "") + m.group(2)
            continue
        clean = re.sub(r"<[^>]+>", "", s).strip()
        if clean and clean != last_line:
            blocks.append(f"[{cur_ts}] {clean}" if cur_ts else clean)
            last_line = clean
    return "\n".join(blocks)


def extract_youtube(url: str, *, transcribe_audio: bool = True) -> tuple[str, str, dict[str, Any]]:
    yt_bin = shutil.which("yt-dlp") or "/opt/hermes/.venv/bin/yt-dlp"
    if not os.path.exists(yt_bin):
        raise RuntimeError("yt-dlp not found")
    tmp_dir = tempfile.mkdtemp(prefix="yt_ingest_")
    try:
        # 1. Fetch metadata
        meta_res = subprocess.run(
            [yt_bin, "--dump-single-json", "--no-warnings", "--skip-download", url],
            capture_output=True, text=True, check=True, timeout=60,
        )
        info = json.loads(meta_res.stdout)
        title = str(info.get("title") or "YouTube Video").strip()
        dur_s = int(info.get("duration") or 0)
        dur_str = ne.format_mmss(dur_s) if dur_s else ""

        # 2. Try subtitles first
        subprocess.run(
            [
                yt_bin, "--skip-download", "--write-subs", "--write-auto-subs",
                "--sub-langs", "ko,en", "--sub-format", "vtt/srt/best",
                "-o", os.path.join(tmp_dir, "sub.%(ext)s"), url,
            ],
            capture_output=True, text=True, timeout=90,
        )
        sub_files = sorted(Path(tmp_dir).glob("sub*.vtt")) + sorted(Path(tmp_dir).glob("sub*.srt"))
        if sub_files:
            # Prefer Korean subtitle if available
            ko = [p for p in sub_files if ".ko." in p.name]
            chosen = ko[0] if ko else sub_files[0]
            txt = _parse_vtt_srt(chosen.read_text(encoding="utf-8", errors="ignore"))
            if len(txt) > 100:
                return title, txt, {"source_type": "youtube", "duration": dur_str, "method": "subtitles"}

        if not transcribe_audio:
            raise ValueError("가져올 자막이 없습니다. 자막 파일을 추가하거나 AI 교재 생성을 선택하세요.")

        # 3. Fallback to audio download + Groq Whisper v2
        audio_out = os.path.join(tmp_dir, "audio.mp3")
        subprocess.run(
            [yt_bin, "-x", "--audio-format", "mp3", "--audio-quality", "5", "-o", audio_out, url],
            check=True, capture_output=True, timeout=300,
        )
        from scripts.plaud_sync import transcribe_file
        key = ne.get_groq_key()
        transcript, _segs = transcribe_file(audio_out, key)
        return title, transcript, {"source_type": "youtube", "duration": dur_str, "method": "whisper"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def extract_github(url: str) -> tuple[str, str, dict[str, Any]]:
    clean_url = url.strip().rstrip("/")
    m = re.match(r"https?://github\.com/([^/]+/[^/]+?)(?:\.git|/tree/.*|/blob/.*)?$", clean_url)
    repo_slug = m.group(1) if m else clean_url
    clone_url = f"https://github.com/{repo_slug}.git" if m else clean_url

    tmp_dir = tempfile.mkdtemp(prefix="gh_ingest_")
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", "--quiet", clone_url, tmp_dir],
            check=True, timeout=120,
        )
        root = Path(tmp_dir)
        tree_lines: list[str] = []
        collected: list[str] = []
        budget = 110000

        all_files = sorted(
            p for p in root.rglob("*")
            if p.is_file() and ".git/" not in str(p) and "node_modules/" not in str(p)
        )
        for p in all_files[:200]:
            tree_lines.append(str(p.relative_to(root)))

        # Prioritize README, notebooks, docs, then key source files
        def priority(p: Path) -> tuple[int, str]:
            rel = str(p.relative_to(root)).lower()
            if rel.startswith("readme"):
                return (0, rel)
            if p.suffix == ".ipynb":
                return (1, rel)
            if p.suffix in (".md", ".txt") and "license" not in rel:
                return (2, rel)
            if p.suffix in (".py", ".ts", ".js", ".yaml", ".yml", ".json"):
                return (3, rel)
            return (9, rel)

        for p in sorted(all_files, key=priority):
            if sum(len(x) for x in collected) >= budget:
                break
            rel = str(p.relative_to(root))
            if p.suffix == ".ipynb":
                try:
                    nb = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                    cell_txts: list[str] = [f"## [노트북: {rel}]"]
                    for ci, cell in enumerate(nb.get("cells") or [], 1):
                        ctype = cell.get("cell_type")
                        src = "".join(cell.get("source") or []).strip()
                        if not src:
                            continue
                        if ctype == "markdown":
                            cell_txts.append(src)
                        elif ctype == "code":
                            cell_txts.append(f"```python\n# cell {ci}\n{src[:1800]}\n```")
                    collected.append("\n\n".join(cell_txts))
                except Exception:
                    pass
            elif p.suffix in (".md", ".txt", ".py", ".ts", ".js", ".yaml", ".yml"):
                if p.stat().st_size > 120000:
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore").strip()
                if txt:
                    collected.append(f"## [파일: {rel}]\n{txt[:12000]}")

        full = f"## [저장소 구조: {repo_slug}]\n```\n" + "\n".join(tree_lines[:120]) + "\n```\n\n" + "\n\n".join(collected)
        return repo_slug, full[:130000], {"source_type": "github", "files": len(all_files)}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def extract_web_article(url: str) -> tuple[str, str, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; NotesDeskIngestor/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw_html = r.read().decode("utf-8", "ignore")
    m_t = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = _html.unescape(re.sub(r"\s+", " ", m_t.group(1)).strip()) if m_t else url
    # Strip scripts, styles, nav/footer, then tags
    cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"<(br|p|div|h[1-6]|li|tr)[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = _html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    text = "\n\n".join(ln for ln in lines if len(ln) > 2)
    return title[:80], text[:120000], {"source_type": "web"}


# ---------------------------------------------------------------------------
# Unified Ingest Entrypoints
# ---------------------------------------------------------------------------

def ingest_file(
    file_path: str | Path,
    *,
    title: str = "",
    series: str = "",
    difficulty: str = "standard",
    templates: tuple[str, ...] = ("study_guide", "executive"),
) -> dict[str, Any]:
    ne.ensure_dirs()
    src = Path(file_path)
    if not src.is_file():
        raise FileNotFoundError(str(src))

    digest = hashlib.sha1(f"{src.name}:{src.stat().st_size}:{time.time()}".encode()).hexdigest()[:8]
    item_id = f"study_{digest}"
    ext = src.suffix.lower()
    meta_extra: dict[str, Any] = {}

    if ext == ".pdf":
        raw_text, meta_extra = extract_pdf(src, item_id, vision_cap=12 if templates else 0)
    elif ext == ".pptx":
        raw_text, meta_extra = extract_pptx(src)
    elif ext == ".docx":
        raw_text, meta_extra = extract_docx(src)
    else:
        raw_text = src.read_text(encoding="utf-8", errors="ignore")
        meta_extra = {"source_type": ext.lstrip(".") or "text"}

    return _finalize_study_item(
        item_id=item_id,
        title=title or src.stem,
        raw_text=raw_text,
        source_ref=src.name,
        series=series,
        difficulty=difficulty,
        templates=templates,
        extra=meta_extra,
    )


def ingest_url(
    url: str,
    *,
    title: str = "",
    series: str = "",
    difficulty: str = "standard",
    templates: tuple[str, ...] = ("study_guide", "executive"),
) -> dict[str, Any]:
    ne.ensure_dirs()
    u = url.strip()
    digest = hashlib.sha1(u.encode()).hexdigest()[:8]
    item_id = f"study_{digest}"

    if re.search(r"(youtube\.com|youtu\.be)/", u, re.I):
        detected_title, raw_text, extra = extract_youtube(u, transcribe_audio=bool(templates))
    elif re.match(r"https?://github\.com/[^/]+/[^/]+", u, re.I):
        detected_title, raw_text, extra = extract_github(u)
    else:
        detected_title, raw_text, extra = extract_web_article(u)

    return _finalize_study_item(
        item_id=item_id,
        title=title or detected_title,
        raw_text=raw_text,
        source_ref=u,
        series=series,
        difficulty=difficulty,
        templates=templates,
        extra=extra,
    )


def _finalize_study_item(
    *,
    item_id: str,
    title: str,
    raw_text: str,
    source_ref: str,
    series: str,
    difficulty: str,
    templates: tuple[str, ...],
    extra: dict[str, Any],
) -> dict[str, Any]:
    if not raw_text.strip():
        raise RuntimeError("No readable text extracted from source")

    d = ne.item_dir(item_id)
    (d / "raw.txt").write_text(raw_text, encoding="utf-8")

    day = datetime.now(ne.KST).strftime("%Y-%m-%d")
    stamp = datetime.now(ne.KST).strftime("%Y-%m-%d %H:%M KST")
    md_path = ne.STUDY_DIR / f"{day}_{_slugify(title)}_{item_id[-6:]}.md"

    meta = ne.load_meta(item_id)
    meta.update(
        {
            "kind": "study",
            "category": "study",
            "title": title,
            "series": series,
            "recorded_at": stamp,
            "duration": extra.get("duration", ""),
            "chars": len(raw_text),
            "source_ref": source_ref,
            "source_type": extra.get("source_type", "document"),
            "pages_count": extra.get("pages", 0),
            "md_path": str(md_path),
        }
    )
    ne.save_meta(item_id, meta)

    # Write initial canonical markdown file in Obsidian study-library
    fields = {
        "item_id": item_id, "title": title, "kind": "study", "category": "study",
        "source_type": meta["source_type"], "source_ref": source_ref, "created": stamp,
    }
    if series:
        fields["series"] = series
    header = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items())
    md_path.write_text(f"---\n{header}\n---\n\n{raw_text.rstrip()}\n", encoding="utf-8")
    ne.index_item(item_id)

    generated: list[str] = []
    for tpl_key in templates:
        res = ne.generate_view(item_id, tpl_key, difficulty=difficulty)
        generated.append(res["view_key"])

    if templates:
        try:
            ne.index_item_embeddings(item_id)
        except Exception:
            pass

    return {
        "ok": True,
        "item_id": item_id,
        "title": title,
        "source_type": meta["source_type"],
        "chars": len(raw_text),
        "views": generated,
        "md_path": str(md_path),
        **extra,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import a document into the Notes Desk library.")
    parser.add_argument("mode", choices=("file", "url"))
    parser.add_argument("target")
    parser.add_argument("title", nargs="?", default="")
    parser.add_argument("difficulty", nargs="?", default="standard")
    parser.add_argument("--source-only", action="store_true", help="Save and index the source without AI calls.")
    args = parser.parse_args(argv)
    ingest = ingest_file if args.mode == "file" else ingest_url
    options = {"templates": ()} if args.source_only else {}
    res = ingest(args.target, title=args.title, difficulty=args.difficulty, **options)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
