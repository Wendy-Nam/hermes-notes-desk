"""Optional, offline Korean PP-OCR worker. Run once per PDF with its isolated Python."""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median

RUNTIME = "rapidocr-3.10.1-ko-v5"
DET_SHA = "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"
REC_SHA = "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b"
_Line = tuple[float, float, float, float, str]
_PAGE_REFERENCE = re.compile(r"p\.\s*([0-9]{1,4})", re.IGNORECASE)
_FOLIO = re.compile(r"(?:p\.\s*)?([0-9]{1,4})", re.IGNORECASE)


def _add_reference_spacing(text: str, reference: str, *, preserve_lines: bool = False) -> str:
    """Transfer only word boundaries between matching characters. Never copy recognized words."""

    def letters(s):
        indices = [i for i, c in enumerate(s) if c.isalnum()]
        return [s[i].casefold() for i in indices], indices

    ref, ri = letters(reference)
    current, ci = letters(text)
    if not ref or not current or max(len(ref), len(current)) > 12000:
        return text
    # Cap computation on dense/repetitive pages; text is naturally split by page.
    matcher = SequenceMatcher(
        None, ref, current, autojunk=max(len(ref), len(current)) > 3000
    )
    matches = matcher.get_matching_blocks()
    # Closely aligned passages can reuse the fallback's paragraph and line breaks.
    same_order = not preserve_lines and sum(block.size for block in matches) >= 0.97 * max(
        len(ref), len(current)
    )
    gaps = {}
    for a, b, size in matches:
        for k in range(1, size):
            left, right = ri[a + k - 1], ri[a + k]
            dest_left, dest_right = ci[b + k - 1], ci[b + k]
            src_gap = reference[left + 1 : right]
            dst_gap = text[dest_left + 1 : dest_right]
            if src_gap == dst_gap or (not same_order and "\n" in dst_gap):
                continue
            if same_order and src_gap.strip() == dst_gap.strip():
                gaps[dest_left + 1] = (dest_right, src_gap)
            elif not src_gap.strip() and not dst_gap.strip():
                gaps[dest_left + 1] = (dest_right, " " if src_gap else "")
    parts = []
    cursor = 0
    for start, (end, gap) in sorted(gaps.items()):
        parts.extend((text[cursor:start], gap))
        cursor = end
    return "".join(parts) + text[cursor:]


def _join_references(lines: list[_Line], references: list[_Line]) -> dict[int, _Line]:
    """Match a trailing reference with a single text line at the same height."""
    matches = {}
    for reference in references:
        left, top, _, bottom, _ = reference
        center = (top + bottom) / 2
        candidates = []
        for i, (_, text_top, right, text_bottom, text) in enumerate(lines):
            if right >= left or not any(c.isalpha() for c in text):
                continue
            offset = abs(center - (text_top + text_bottom) / 2)
            tolerance = 0.55 * max(bottom - top, text_bottom - text_top)
            if offset <= tolerance:
                candidates.append((left - right, offset, i))
        if candidates:
            _, _, i = min(candidates)
            if i not in matches:
                matches[i] = reference
    return matches


def _with_references(lines: list[_Line], matches: dict[int, _Line]) -> list[_Line]:
    combined = []
    for i, line in enumerate(lines):
        reference = matches.get(i)
        if reference:
            line = (*line[:-1], f"{line[-1]} {reference[-1]}")
        combined.append(line)
    return combined


def _reading_lines(lines: list[_Line]) -> list[str]:
    """Match aligned folios and read distinct text columns in column order."""
    # A section's page number may sit close to the next column. Attach explicit
    # references before measuring gutters so they stay with their own headings.
    references = [line for line in lines if _PAGE_REFERENCE.fullmatch(line[-1])]
    if references:
        ref_set = set(references)
        body = [line for line in lines if line not in ref_set]
        matches = _join_references(body, references)
        paired = set(matches.values())
        output = iter(_with_references(body, matches))
        lines = [
            line if line in ref_set else next(output)
            for line in lines
            if line not in paired
        ]
    if len(lines) >= 12:
        heights = [bottom - top for _, top, _, bottom, _ in lines]
        edges = sorted((left, right) for left, _, right, _, _ in lines)
        end = edges[0][1]
        gaps = []
        for left, right in edges[1:]:
            if left - end > median(heights) * 1.3:
                gaps.append((left - end, (left + end) / 2))
            end = max(end, right)
        for _, mid in sorted(gaps, reverse=True):
            a = [line for line in lines if line[2] < mid]
            b = [line for line in lines if line[0] > mid]
            if min(len(a), len(b)) < 5:
                continue
            numbers = [int(match[1]) for line in b if (match := _FOLIO.fullmatch(line[-1]))]
            if len(numbers) == len(b):
                matches = _join_references(a, b)
                if numbers == sorted(numbers) and len(matches) == len(b):
                    return [line[-1] for line in _with_references(a, matches)]
                continue
            spans = [
                (min(line[1] for line in col), max(line[3] for line in col))
                for col in (a, b)
            ]
            top = max(span[0] for span in spans)
            bottom = min(span[1] for span in spans)
            if bottom - top > 0.6 * min(end - start for start, end in spans):
                return _reading_lines(a) + [""] + _reading_lines(b)
    return [line[-1] for line in lines]


def merge_page(result: dict, baseline: str) -> str:
    boxes, texts, scores = (
        result.get("boxes", []),
        result.get("texts", []),
        result.get("scores", []),
    )
    if not texts or len(boxes) != len(texts) or len(scores) != len(texts):
        return baseline
    size = sum(len(t) for t in texts)
    if not size or sum(s * len(t) for s, t in zip(scores, texts)) / size < 0.78:
        return baseline
    lines = [
        (
            min(p[0] for p in box),
            min(p[1] for p in box),
            max(p[0] for p in box),
            max(p[1] for p in box),
            t,
        )
        for box, t in zip(boxes, texts)
    ]
    reading_lines = _reading_lines(lines)
    text = "\n".join(reading_lines)
    # Keep a substantially more complete fallback rather than silently dropping its lines.
    if sum(c.isalnum() for c in text) < 0.72 * sum(c.isalnum() for c in baseline):
        return baseline
    # The Korean recognizer can skip small English text. Keep a complete English
    # fallback when its words are missing, even if the overall lengths are similar.
    words = Counter(re.findall(r"[a-z]+", baseline.lower()))
    english_letters = sum(len(word) * count for word, count in words.items())
    if sum(words.values()) >= 8 and english_letters >= 0.85 * sum(
        c.isalpha() for c in baseline
    ):
        missing = words - Counter(re.findall(r"[a-z]+", text.lower()))
        if sum(missing.values()) >= max(2, sum(words.values()) * 0.05):
            return baseline
    return _add_reference_spacing(
        text, baseline, preserve_lines=reading_lines != list(texts)
    )


def _engine(runtime: Path):
    import rapidocr
    from rapidocr import RapidOCR, LangRec, ModelType, OCRVersion

    det = Path(rapidocr.__file__).parent / "models/PP-OCRv6_det_small.onnx"
    rec = runtime / "korean_PP-OCRv5_rec_mobile.onnx"
    for path, expected in ((det, DET_SHA), (rec, REC_SHA)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("OCR model checksum mismatch")
    return RapidOCR(
        params={
            "Det.model_path": str(det),
            "Det.limit_side_len": 1280,
            "Det.limit_type": "max",
            "Rec.model_path": str(rec),
            "Rec.lang_type": LangRec.KOREAN,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Global.use_cls": False,
            "Global.max_side_len": 2600,
            "Global.log_level": "warning",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def _serve(runtime: Path):
    engine = _engine(runtime)
    for line in sys.stdin:
        img = json.loads(line)
        try:
            out = engine(img)
            result = {
                "boxes": out.boxes.tolist() if out.boxes is not None else [],
                "texts": list(out.txts or ()),
                "scores": list(out.scores or ()),
            }
        except Exception:
            result = {}
        print(json.dumps(result, ensure_ascii=False), flush=True)


@contextmanager
def korean_pages(data_dir: Path) -> Iterator:
    runtime = Path(
        os.environ.get("NOTES_DESK_OCR_RUNTIME") or data_dir / "runtime" / RUNTIME
    )
    if not (runtime / "ready").is_file():
        yield lambda image, baseline: baseline
        return
    try:
        child = subprocess.Popen(
            [
                str(runtime / "venv/bin/python"),
                "-B",
                str(Path(__file__).resolve()),
                str(runtime),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env={**os.environ, "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"},
        )
    except OSError:
        yield lambda image, baseline: baseline
        return
    lock = threading.Lock()

    def enhance(image, baseline):
        with lock:
            if child.poll() is not None:
                return baseline
            try:
                child.stdin.write(json.dumps(str(image.resolve())) + "\n")
                child.stdin.flush()
                if not select.select([child.stdout], [], [], 45)[0]:
                    raise TimeoutError
                return merge_page(json.loads(child.stdout.readline()), baseline)
            except (OSError, ValueError, IndexError, TypeError):
                if child.poll() is None:
                    child.kill()
                return baseline

    try:
        yield enhance
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait()
        child.stdin.close()
        child.stdout.close()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
