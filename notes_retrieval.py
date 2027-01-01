"""Stateless chunking and vector ranking for Notes Desk."""
from __future__ import annotations

import array
import math
import re
import struct
from typing import Any


def _pack_vec(vec: list[float]) -> bytes:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    normed = [v / norm for v in vec]
    return struct.pack(f"<{len(normed)}f", *normed)


def _cosine_blob_pre_normed(q_normed: array.array, blob: bytes) -> float:
    b_arr = array.array("f")
    b_arr.frombytes(blob)
    if len(b_arr) != len(q_normed):
        return 0.0
    return float(sum(a * b for a, b in zip(q_normed, b_arr)))


def _top_vector_rows(rows, q_normed: array.array, tags, k: int) -> list[tuple[float, Any]]:
    """Top-k (cosine, row) among rows whose model/dim match the query vector."""
    from heapq import nlargest

    dim = len(q_normed)
    rows = [row for row in rows if row["embed_model"] in tags and row["dim"] == dim and len(row["embedding"]) == dim * 4]
    try:
        import numpy as np
    except ImportError:
        # ponytail: pure-Python fallback is ~1.5s per 5k chunks x 1024 dims; numpy path is ~20ms.
        return nlargest(k, ((_cosine_blob_pre_normed(q_normed, row["embedding"]), row) for row in rows),
                        key=lambda hit: hit[0])
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(row["embedding"] for row in rows), dtype="<f4").reshape(len(rows), dim)
    sims = matrix @ np.asarray(q_normed, dtype=np.float32)
    top = np.argsort(-sims, kind="stable")[:k]
    return [(float(sims[i]), rows[i]) for i in top]


def _split_chunks_with_hints(text: str, *, max_chars: int = 900, overlap: int = 150) -> list[tuple[str, str]]:
    text = (text or "").strip()
    if not text:
        return []
    lines = text.splitlines()
    blocks: list[tuple[str, str]] = []
    heading = ""
    buf: list[str] = []
    buf_len = 0
    ts_re = re.compile(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]")
    heading_re = re.compile(r"(?m)^ {0,3}#{1,6}[ \t]+(.+)$")

    def finish_chunk() -> None:
        chunk = "\n".join(buf).strip()
        if chunk:
            timestamp = ts_re.search(chunk)
            own_heading = heading_re.search(chunk)
            hint = timestamp[0] if timestamp else (own_heading[1][:70] if own_heading else heading)
            blocks.append((hint, chunk))

    for ln in lines:
        if buf_len + len(ln) + 1 > max_chars and buf:
            finish_chunk()
            ov_buf: list[str] = []
            ov_len = 0
            for prev_ln in reversed(buf):
                if ov_len + len(prev_ln) > overlap:
                    break
                ov_buf.insert(0, prev_ln)
                ov_len += len(prev_ln) + 1
            buf = ov_buf
            buf_len = ov_len
        if match := heading_re.match(ln):
            heading = match[1].strip()[:70]
        buf.append(ln)
        buf_len += len(ln) + 1

    if buf:
        finish_chunk()
    return blocks
