"""Optional, offline Korean PP-OCR worker. Run once per PDF with its isolated Python."""

from __future__ import annotations

import csv
import hashlib
import io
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
_ODD_WORD = re.compile(r"\b\d{5,}[가-힣]{2,}|\b[가-힣]{2,}\d{5,}\b")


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


def _word_errors(text: str) -> int:
    return text.count("\ufffd") + len(_ODD_WORD.findall(text))


def _mean_confidence(result: dict) -> float:
    total = sum(len(text) for text in result.get("texts", ()))
    return sum(len(text) * score for text, score in zip(
        result.get("texts", ()), result.get("scores", ())
    )) / total if total else 0.0


def recognition_needs_retry(text: str, result: dict) -> bool:
    """Find empty or visibly noisy results using independent OCR signals."""
    if not any(char.isalpha() for char in text) or _word_errors(text):
        return True
    scores = result.get("scores", ())
    return len(scores) >= 4 and (
        _mean_confidence(result) < 0.90
        or sum(score < 0.78 for score in scores) >= max(2, len(scores) * 0.21)
    )


def better_retry_text(text: str, result: dict, retry_text: str, retry: dict) -> bool:
    """Require an observable benefit and retain the original page's coverage."""
    if retry_text == text or not any(char.isalpha() for char in retry_text):
        return False
    original_size = sum(char.isalnum() for char in text)
    if sum(char.isalnum() for char in retry_text) < original_size * 0.90:
        return False
    first_errors, retry_errors = _word_errors(text), _word_errors(retry_text)
    if retry_errors > first_errors:
        return False
    if first_errors > retry_errors or not any(char.isalpha() for char in text):
        return True
    return bool(result.get("scores") and retry.get("scores") and (
        _mean_confidence(retry) >= _mean_confidence(result) + 0.015
    ))


def _letter_indices(text: str) -> list[int]:
    return [index for index, char in enumerate(text) if char.isalnum()]


def _line_bounds(box) -> tuple:
    return (
        min(point[0] for point in box), min(point[1] for point in box),
        max(point[0] for point in box), max(point[1] for point in box),
    )


def _overlapping_line(source, candidate) -> bool:
    left, top, right, bottom = source
    x1, y1, x2, y2 = candidate
    return (
        min(right, x2) - max(left, x1) >= 0.75 * max(right - left, x2 - x1)
        and min(bottom, y2) - max(top, y1) >= 0.45 * min(bottom - top, y2 - y1)
    )


def _correct_fragments(text: str, words: list[dict], candidate: str, score: float, earlier: str) -> str:
    source_indices, candidate_indices = _letter_indices(text), _letter_indices(candidate)
    old = "".join(text[i].lower() for i in source_indices)
    new = "".join(candidate[i].lower() for i in candidate_indices)
    corroboration = "".join(c.lower() for c in earlier if c.isalnum())
    if len(old) < 8 or max(len(old), len(new)) > 500:
        return text
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    if matcher.ratio() < 0.70:
        return text
    confidence = [float(word["conf"]) / 100 for word in words for c in word["text"] if c.isalnum()]
    if len(confidence) != len(old) or len(candidate_indices) != len(new):
        return text
    # Confidences from different recognizers are not directly calibrated. Require
    # agreement across the crop and full render for changes near the threshold.
    changes = []
    for tag, start, end, new_start, new_end in matcher.get_opcodes():
        if tag != "replace" or new_end - new_start > 18 or end - start > 18:
            continue
        reported_score = sum(confidence[start:end]) / (end - start)
        anchor = new[max(0, new_start - 1):new_end + 2]
        minimum = max(0.88, reported_score + (0.105 if reported_score >= 0.87 else 0.035))
        if score < minimum or (reported_score >= 0.72 and anchor not in corroboration):
            continue
        changes.append((
            source_indices[start], source_indices[end - 1] + 1,
            candidate[candidate_indices[new_start]:candidate_indices[new_end - 1] + 1],
        ))
    for start, end, replacement in reversed(changes):
        text = text[:start] + replacement + text[end:]
    return text


def correct_regions(baseline: str, tsv: str, initial: dict, retry: dict) -> str:
    """Use better-aligned crop readings only for weak words in matching lines."""
    words_by_line = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") == "5" and (row.get("text") or "").strip():
            key = tuple(row[name] for name in ("block_num", "par_num", "line_num"))
            words_by_line.setdefault(key, []).append(row)
    earlier = [(_line_bounds(b), t) for b, t in zip(initial.get("boxes", ()), initial.get("texts", ()))]
    candidates = [(_line_bounds(b), t, s) for b, t, s in zip(
        retry.get("boxes", ()), retry.get("texts", ()), retry.get("scores", ()),
    ) if s >= 0.88]
    originals = {}
    for words in words_by_line.values():
        key = "".join(c for word in words for c in word["text"] if c.isalnum())
        if key:
            originals.setdefault(key, []).append(words)
    corrected = []
    for text in baseline.split("\n"):
        matches = originals.get("".join(c for c in text if c.isalnum()), ())
        if len(matches) == 1:
            words = matches[0]
            boxes = [(int(w["left"]), int(w["top"]), int(w["width"]), int(w["height"])) for w in words]
            source = min(b[0] for b in boxes), min(b[1] for b in boxes), max(
                b[0] + b[2] for b in boxes
            ), max(b[1] + b[3] for b in boxes)
            overlap = [(candidate, score) for box, candidate, score in candidates if _overlapping_line(source, box)]
            if len(overlap) == 1:
                candidate, score = overlap[0]
                previous = next((value for box, value in earlier if _overlapping_line(source, box)), "")
                text = _correct_fragments(text, words, candidate, score, previous)
        corrected.append(text)
    return "\n".join(corrected)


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
        request = json.loads(line)
        try:
            result = _recognize_image(engine, request["path"], request["retry"])
        except Exception:
            result = {}
        print(json.dumps(result, ensure_ascii=False), flush=True)


def _recognize_image(engine, path: str, retry: bool) -> dict:
    if not retry:
        out = engine(path)
        return {
            "boxes": out.boxes.tolist() if out.boxes is not None else [],
            "texts": list(out.txts or ()),
            "scores": list(out.scores or ()),
        }

    import cv2

    image = cv2.imread(path)
    height = image.shape[0]
    # Overlapping strips preserve enough detail for small text and illustrations.
    # Keep each detected line in its closest strip to avoid duplicates.
    strips = ((0, 42, 0, 36), (30, 72, 36, 66), (60, 100, 66, 101))
    found = []
    for start, end, keep_from, keep_before in strips:
        offset = height * start // 100
        out = engine(image[offset:height * end // 100])
        for box, text, score in zip(out.boxes if out.boxes is not None else (), out.txts or (), out.scores or ()):
            box = [[float(x), float(y) + offset] for x, y in box]
            left, top, _, bottom = _line_bounds(box)
            midpoint = 50 * (top + bottom) / height
            if keep_from <= midpoint < keep_before:
                found.append((int(top // 15), left, box, text, float(score)))
    found.sort(key=lambda line: line[:2])
    return {
        "boxes": [line[2] for line in found], "texts": [line[3] for line in found],
        "scores": [line[4] for line in found],
    }


@contextmanager
def korean_pages(data_dir: Path) -> Iterator:
    runtime = Path(
        os.environ.get("NOTES_DESK_OCR_RUNTIME") or data_dir / "runtime" / RUNTIME
    )
    if not (runtime / "ready").is_file():
        yield lambda image, *, retry=False: {}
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
        yield lambda image, *, retry=False: {}
        return
    lock = threading.Lock()

    def recognize(image, *, retry=False):
        with lock:
            if child.poll() is not None:
                return {}
            try:
                child.stdin.write(json.dumps({"path": str(image.resolve()), "retry": retry}) + "\n")
                child.stdin.flush()
                if not select.select([child.stdout], [], [], 45)[0]:
                    raise TimeoutError
                return json.loads(child.stdout.readline())
            except (OSError, ValueError, IndexError, TypeError):
                if child.poll() is None:
                    child.kill()
                return {}

    try:
        yield recognize
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait()
        child.stdin.close()
        child.stdout.close()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
