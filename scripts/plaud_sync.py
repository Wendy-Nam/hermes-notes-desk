#!/usr/bin/env python3
"""plaud_sync.py (v2) — Plaud Note Pro auto-sync & high-accuracy Groq Whisper + notes-desk pipeline.

Designed for zero-agent cron polling (`*/5 * * * *`).
Features:
  1) whisper-large-v3 default with automatic fallback to whisper-large-v3-turbo
  2) ffmpeg speech-clarity preprocessing (16kHz mono + highpass/lowpass + loudnorm)
  3) Silence-aware chunking (~10-12m target, ffmpeg silencedetect + ffprobe cumulative offsets)
  4) Groq verbose_json timestamps, no prompt (it leaked into transcripts); glossary is applied in refinement
  5) Telemetry hallucination filtering (no_speech_prob, avg_logprob, compression_ratio)
  6) KST timestamp fix + notes_engine v2 Map-Reduce classification & structured notes + FTS5 index

CLI:
  plaud_sync.py --check            List recordings & new count
  plaud_sync.py --dry-run          Dry-run new detection
  plaud_sync.py                    Sync & process new recordings
  plaud_sync.py --limit 1          Process at most 1 new recording
  plaud_sync.py --mark-seen        Mark current recordings done without transcribing
  plaud_sync.py --retry-all        Ignore seen state and reprocess all
  plaud_sync.py --reprocess PATH   Reprocess an existing Markdown note with notes_engine v2
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))

HOME = os.path.expanduser("~")
DATA_DIR = os.environ.get("NOTES_DESK_DATA_DIR", "/opt/data")
APP_DIR = os.environ.get("NOTES_DESK_APP_DIR", os.path.join(DATA_DIR, "apps", "notes-desk"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
_SOURCE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SOURCE_DIR not in sys.path:
    sys.path.append(_SOURCE_DIR)

import vault_routes  # noqa: E402  (needs the app directory on sys.path)

def _capture_paths(
    environment: dict[str, str], data: Path, user_home: Path,
) -> tuple[Path, Path]:
    override = environment.get("NOTES_DESK_PLAUD_TOKEN_FILE") or environment.get("PLAUD_TOKEN_PATH")
    config = Path(environment.get("NOTES_DESK_CONFIG_DIR") or data / "config")
    primary = config / "plaud" / "tokens-mcp.json"
    candidates = (primary, data / "home" / ".plaud" / "tokens-mcp.json", user_home / ".plaud" / "tokens-mcp.json")
    token = Path(override).expanduser() if override else next((path for path in candidates if path.is_file()), primary)

    legacy = data / "data" / "state"
    legacy_capture = any((legacy / name).exists() for name in (
        "plaud-seen.json", "plaud-sync.lock", "plaud-sync-settings.json", "plaud-sync-run.json",
    ))
    default_state = legacy if legacy_capture else Path(
        environment.get("NOTES_DESK_STATE_DIR") or data / "state" / "notes-desk"
    ) / "plaud"
    state = Path(environment.get("NOTES_DESK_PLAUD_STATE_DIR") or environment.get("PLAUD_STATE_DIR") or default_state)
    return token, state


_token_path, _state_dir = _capture_paths(os.environ, Path(DATA_DIR), Path(HOME))
TOKEN_PATH = str(_token_path)
STATE_DIR = str(_state_dir)
STATE_PATH = os.path.join(STATE_DIR, "plaud-seen.json")
LOCK_PATH = os.path.join(STATE_DIR, "plaud-sync.lock")
LOG_PATH = os.path.join(STATE_DIR, "plaud-sync.log")
TOKEN_ERROR_PATH = os.path.join(STATE_DIR, "plaud-token-error.json")
_WORK_VAULT = os.path.join(DATA_DIR, "vaults", "work-wiki")
INBOX_DIR = os.environ.get("NOTES_DESK_INBOX_DIR") or str(vault_routes.route(_WORK_VAULT, *vault_routes.PLAUD_INBOX))
AUDIO_DIR = os.environ.get("NOTES_DESK_AUDIO_DIR") or str(vault_routes.route(_WORK_VAULT, *vault_routes.PLAUD_AUDIO))
ENV_PATH = os.environ.get("NOTES_DESK_ENV_PATH", os.path.join(DATA_DIR, ".env"))

API_BASE = "https://platform.plaud.ai/developer/api/open/third-party"
REFRESH_URL = "https://platform.plaud.ai/developer/api/oauth/third-party/access-token/refresh"
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODEL = "whisper-large-v3"
GROQ_FALLBACK_MODEL = "whisper-large-v3-turbo"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
MAX_SINGLE_MB = 20.0
CHUNK_TARGET_SEC = 660.0  # ~11 min per chunk for optimal Whisper context & speed
LOCK_STALE_SEC = 90 * 60

INBOX_URL = os.environ.get("PLAUD_INBOX_URL", "http://127.0.0.1:8644/webhooks/inbox")
INBOX_SUBS = os.environ.get("PLAUD_WEBHOOK_SUBS", os.path.join(DATA_DIR, "webhook_subscriptions.json"))
NOTES_WEB_PATH = os.environ.get("NOTES_DESK_WEB_PATH", "/notes")
EXCERPT_CHARS = 1200

GHOST_PHRASES = (
    "mbc 뉴스", "sbs 뉴스", "kbs 뉴스", "시청해 주셔서 감사합니다",
    "구독과 좋아요", "자막 제공", "영상 편집", "수고하셨습니다.",
    "다음 영상에서 만나요", "이 시각 주요 뉴스", "번역 제공", "알림 설정",
)

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg: str) -> None:
    line = f"{datetime.now(KST):%Y-%m-%d %H:%M:%S} {msg}"
    if os.environ.get("PLAUD_VERBOSE"):
        print(line)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def out(msg: str) -> None:
    print(msg)


def _load_notes_engine():
    try:
        import notes_engine  # type: ignore
        return notes_engine
    except Exception as e:
        log(f"notes_engine import warn: {e}")
        return None


def _transcription_config() -> dict[str, str]:
    engine = _load_notes_engine()
    if callable(getattr(engine, "runtime_config", None)):
        return engine.runtime_config()
    # Keep direct use of the capture script compatible with installations without Notes Desk.
    settings = {}
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as stream:
            for line in stream:
                name, separator, value = line.strip().partition("=")
                if separator and not name.startswith("#"):
                    settings[name.strip()] = value.strip().strip('"').strip("'")
    return {**settings, **os.environ}


def groq_key(settings: dict[str, str] | None = None) -> str:
    if settings is None:
        settings = _transcription_config()
    key = settings.get("GROQ_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GROQ_API_KEY not found")
    return key


# ---------------------------------------------------------------------------
# Audio Preprocessing & Silence-Aware Chunking
# ---------------------------------------------------------------------------

def _probe_duration(path: str) -> float:
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return float(res.stdout.strip() or 0.0)
    except Exception:
        return 0.0


def preprocess_speech_audio(src_path: str, dst_path: str) -> None:
    """Normalize speech loudness and filter AC hum/high hiss (16kHz mono MP3)."""
    af = "highpass=f=80,lowpass=f=7600,loudnorm=I=-16:TP=-1.5:LRA=11"
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", "-i", src_path,
                "-vn", "-ac", "1", "-ar", "16000", "-af", af,
                "-c:a", "libmp3lame", "-b:a", "64k", dst_path,
            ],
            check=True, timeout=600,
        )
    except Exception:
        # Fallback without loudnorm filter if audio filter fails on exotic codec
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", "-i", src_path,
                "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "libmp3lame", "-b:a", "64k", dst_path,
            ],
            check=True, timeout=600,
        )


def _detect_silences(path: str) -> list[float]:
    """Return midpoints (in seconds) of silent pauses >= 0.6s."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-i", path, "-af", "silencedetect=noise=-35dB:d=0.6", "-f", "null", "-"],
            capture_output=True, text=True, timeout=180,
        )
        text = res.stderr or ""
        starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", text)]
        ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", text)]
        mids: list[float] = []
        for s, e in zip(starts, ends):
            mids.append((s + e) / 2.0)
        return mids
    except Exception:
        return []


def split_audio_silence_aware(clean_path: str, chunk_dir: str) -> list[tuple[str, float]]:
    """Split clean 16kHz mono audio at silence boundaries near CHUNK_TARGET_SEC.
    Returns list of (chunk_path, start_offset_sec).
    """
    dur = _probe_duration(clean_path)
    size_mb = os.path.getsize(clean_path) / 1024 / 1024
    if dur <= CHUNK_TARGET_SEC + 60 and size_mb < MAX_SINGLE_MB:
        return [(clean_path, 0.0)]

    silences = _detect_silences(clean_path)
    cut_points = [0.0]
    cur = 0.0
    while dur - cur > CHUNK_TARGET_SEC + 90:
        ideal = cur + CHUNK_TARGET_SEC
        # Pick silence closest to ideal within [ideal - 120, ideal + 120]
        cands = [s for s in silences if (ideal - 120.0) <= s <= (ideal + 120.0)]
        nxt = min(cands, key=lambda s: abs(s - ideal)) if cands else ideal
        if nxt <= cur + 30:
            nxt = cur + CHUNK_TARGET_SEC
        cut_points.append(nxt)
        cur = nxt
    cut_points.append(dur)

    chunks: list[tuple[str, float]] = []
    for idx in range(len(cut_points) - 1):
        st = cut_points[idx]
        en = cut_points[idx + 1]
        cpath = os.path.join(chunk_dir, f"chunk_{idx:03d}.mp3")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{st:.3f}", "-t", f"{max(1.0, en - st):.3f}",
            "-i", clean_path, "-c:a", "libmp3lame", "-b:a", "64k", cpath,
        ]
        subprocess.run(cmd, check=True, timeout=180)
        chunks.append((cpath, st))
    return chunks


# ---------------------------------------------------------------------------
# Groq Whisper Transcription (verbose_json + prompt conditioning + filtering)
# ---------------------------------------------------------------------------

GROQ_RETRIES = 3
GROQ_RETRY_SECONDS = 45


def _filter_segment(seg: dict) -> bool:
    """Return True if segment is genuine speech, False if Whisper silence hallucination."""
    txt = str(seg.get("text") or "").strip()
    if not txt:
        return False
    nsp = float(seg.get("no_speech_prob") or 0.0)
    lp = float(seg.get("avg_logprob") or 0.0)
    cr = float(seg.get("compression_ratio") or 1.0)
    if nsp > 0.78 and lp < -0.95:
        return False
    if cr > 2.6:
        return False
    low = txt.lower()
    if nsp > 0.45 and any(g in low for g in GHOST_PHRASES):
        return False
    if nsp > 0.55 and low in ("감사합니다.", "감사합니다", "고맙습니다.", "고맙습니다"):
        return False
    return True


def _dedupe_repeated_segments(segments: list[dict]) -> list[dict]:
    """Drop Whisper stuck-loop repetitions (>=3 consecutive identical short segments)."""
    if len(segments) < 3:
        return segments
    kept: list[dict] = []
    run: list[dict] = []
    prev_norm = None
    for seg in segments:
        txt = str(seg.get("text") or "").strip()
        norm = re.sub(r"\s+", " ", txt).lower()
        if norm and len(norm) <= 40 and norm == prev_norm:
            run.append(seg)
            continue
        if run:
            kept.extend(run if len(run) < 3 else [run[0]])
        run = [seg]
        prev_norm = norm
    if run:
        kept.extend(run if len(run) < 3 else [run[0]])
    return kept


def transcribe_verbose(
    buf: bytes, filename: str, key: str, *, prompt: str = "", settings: dict[str, str] | None = None,
    content_type: str = "audio/mpeg", timeout: int = 600, retries: int = GROQ_RETRIES,
    response_format: str = "verbose_json",
) -> tuple[str, list[dict]]:
    if settings is None:
        settings = _transcription_config()
    models = [settings.get("PLAUD_GROQ_MODEL") or GROQ_MODEL]
    fallback = settings.get("PLAUD_GROQ_FALLBACK_MODEL", GROQ_FALLBACK_MODEL)
    if fallback and fallback not in models:
        models.append(fallback)
    language = settings.get("PLAUD_LANG", "ko")

    last_err: Exception | None = None
    for mdl in models:
        boundary = "----formboundary" + str(int(time.time() * 1000))
        fields = [
            ("model", mdl),
            ("response_format", response_format),
            ("temperature", "0"),
        ]
        if language:
            fields.append(("language", language))
        if prompt.strip():
            fields.append(("prompt", prompt.strip()[:800]))

        parts = []
        for name, val in fields:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode("utf-8"))
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
        ).encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        payload = b"".join(parts) + head + buf + tail

        for attempt in range(retries + 1):
            req = urllib.request.Request(
                GROQ_URL, data=payload,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "User-Agent": UA,
                },
            )
            try:
                with _DIRECT_OPENER.open(req, timeout=timeout) as r:
                    data = json.load(r)
                raw_segs = data.get("segments")
                if raw_segs is None:
                    return str(data.get("text") or "").strip(), []
                clean_segs: list[dict] = []
                for s in raw_segs:
                    if _filter_segment(s):
                        clean_segs.append(
                            {
                                "start": round(float(s.get("start") or 0.0), 2),
                                "end": round(float(s.get("end") or 0.0), 2),
                                "text": str(s.get("text") or "").strip(),
                                "avg_logprob": round(float(s.get("avg_logprob") or 0.0), 3),
                                "no_speech_prob": round(float(s.get("no_speech_prob") or 0.0), 3),
                            }
                        )
                clean_segs = _dedupe_repeated_segments(clean_segs)
                # The full response text can contain speech rejected by the segment filter.
                return " ".join(s["text"] for s in clean_segs), clean_segs
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code == 404 or (e.code == 429 and mdl != models[-1] and attempt >= 1):
                    log(f"Groq {mdl} HTTP {e.code}, switching model")
                    break
                if e.code not in (429, 500, 502, 503, 504) or attempt == retries:
                    if mdl != models[-1]:
                        break
                    raise
                wait_sec = float(GROQ_RETRY_SECONDS)
                if e.code == 429 and e.headers:
                    ra = e.headers.get("Retry-After")
                    if ra:
                        try:
                            wait_sec = max(3.0, min(90.0, float(ra.strip())))
                        except ValueError:
                            pass
                log(f"Groq {mdl} HTTP {e.code}, retry {attempt + 1}/{retries} ({wait_sec:.0f}s)")
                time.sleep(wait_sec)
            except Exception as e:
                last_err = e
                if attempt == retries:
                    if mdl != models[-1]:
                        break
                    raise
                time.sleep(10)
    raise RuntimeError(f"Groq transcription failed: {last_err}")


def _is_digitally_silent(path: str) -> bool:
    """Identify silence at the PCM16 noise floor without rejecting quiet speech."""
    try:
        volume = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-f", "mp3", "-i", path,
             "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, check=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    peak = re.search(r"\bmax_volume:\s*(-?[0-9.]+) dB", volume.stderr)
    # PCM16 full-scale is 32768. A one-step peak is about -90.3 dBFS.
    return peak is not None and float(peak[1]) <= -90


def transcribe_preprocessed_audio(
    clean_mp3: str, chunk_dir: str, key: str, *, context_hint: str, settings: dict[str, str],
) -> tuple[str, list[dict]]:
    ne = _load_notes_engine()
    chunks = split_audio_silence_aware(clean_mp3, chunk_dir)
    all_segs: list[dict] = []
    texts: list[str] = []
    for idx, (cpath, offset) in enumerate(chunks, 1):
        if _is_digitally_silent(cpath):
            log(f"chunk {idx}/{len(chunks)} offset={offset:.1f}s silent")
            continue
        # No glossary or previous-tail prompt: on noisy audio Whisper reads it back as speech
        # and drops the real speech. Refinement applies the glossary afterwards.
        with open(cpath, "rb") as f:
            ctext, csegs = transcribe_verbose(f.read(), os.path.basename(cpath), key, settings=settings)
        if not csegs and ctext.strip():
            csegs = [{"start": 0.0, "end": _probe_duration(cpath), "text": ctext.strip()}]
        for s in csegs:
            s_shifted = dict(s)
            s_shifted["start"] = round(s["start"] + offset, 2)
            s_shifted["end"] = round(s["end"] + offset, 2)
            all_segs.append(s_shifted)
        if ctext.strip():
            texts.append(ctext.strip())
        log(f"chunk {idx}/{len(chunks)} offset={offset:.1f}s segs={len(csegs)}")
    transcript = "\n\n".join(texts)
    return (ne.format_segments_transcript(all_segs, transcript) if ne and all_segs else transcript), all_segs


def transcribe_file(
    path: str, key: str | None = None, *, context_hint: str = "", settings: dict[str, str] | None = None,
) -> tuple[str, list[dict]]:
    if settings is None:
        settings = _transcription_config()
    if key is None:
        key = groq_key(settings)
    tmp_dir = tempfile.mkdtemp(prefix="plaud_proc_")
    try:
        clean_mp3 = os.path.join(tmp_dir, "clean.mp3")
        preprocess_speech_audio(path, clean_mp3)
        return transcribe_preprocessed_audio(clean_mp3, tmp_dir, key, context_hint=context_hint, settings=settings)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Plaud API, State, Note Writing & Webhook Delivery
# ---------------------------------------------------------------------------

def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"done": {}}
    # Never turn unreadable state into a full, billable reimport.
    if not isinstance(state, dict) or not isinstance(state.get("done"), dict):
        raise ValueError("PLAUD 동기화 기록을 확인해 주세요.")
    return state


def save_state(state: dict) -> None:
    _store_sync_json(Path(STATE_PATH), state)


def load_token() -> dict:
    with open(TOKEN_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_token(tok: dict) -> None:
    _store_sync_json(Path(TOKEN_PATH), tok)


def refresh_token(tok: dict) -> dict:
    body = urllib.parse.urlencode({"refresh_token": tok["refresh_token"]}).encode()
    req = urllib.request.Request(
        REFRESH_URL, data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    tok = dict(tok)
    tok["access_token"] = data["access_token"]
    tok["refresh_token"] = data.get("refresh_token") or tok["refresh_token"]
    tok["token_type"] = data.get("token_type", "bearer")
    if data.get("expires_in"):
        tok["expires_at"] = int(time.time() * 1000) + int(data["expires_in"]) * 1000
    save_token(tok)
    Path(TOKEN_ERROR_PATH).unlink(missing_ok=True)
    log("token refreshed")
    return tok


def ensure_token(force: bool = False) -> dict:
    tok = load_token()
    exp = tok.get("expires_at") or 0
    if force or exp - time.time() * 1000 < 3600 * 1000:
        try:
            tok = refresh_token(tok)
        except Exception as e:
            code = f" HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else ""
            _store_sync_json(Path(TOKEN_ERROR_PATH), {"at": int(time.time() * 1000), "error": f"{type(e).__name__}{code}"})
            raise RuntimeError(f"token refresh failed: {type(e).__name__}{code}") from None
    return tok


def token_status() -> dict:
    """Describe the PLAUD login without exposing token values."""
    path = Path(TOKEN_PATH)
    try:
        tok = json.loads(path.read_text(encoding="utf-8"))
        updated = int(path.stat().st_mtime * 1000)
    except (OSError, ValueError):
        return {"state": "missing"}
    if not isinstance(tok, dict) or not isinstance(tok.get("refresh_token"), str) or not tok["refresh_token"]:
        return {"state": "missing"}
    expires = tok.get("expires_at") if type(tok.get("expires_at")) is int else None
    try:
        failure = json.loads(Path(TOKEN_ERROR_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failure = None
    return {"state": "error" if isinstance(failure, dict) else "ok", "expires_at": expires,
            "updated_at": updated, **({"error_at": failure.get("at")} if isinstance(failure, dict) else {})}


def upload_token(payload: dict) -> None:
    raw = payload.get("token")
    try:
        tok = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        tok = None
    if (not isinstance(tok, dict) or any(not isinstance(tok.get(k), str) or not 10 <= len(tok[k]) <= 8192
                                         for k in ("access_token", "refresh_token"))):
        raise ValueError("access_token과 refresh_token이 들어 있는 tokens-mcp.json 내용을 붙여넣어 주세요.")
    clean = {"access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
             "token_type": str(tok.get("token_type") or "bearer")[:20],
             "expires_at": tok["expires_at"] if type(tok.get("expires_at")) is int else 0}
    path = Path(TOKEN_PATH)
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    error_path = Path(TOKEN_ERROR_PATH)
    previous_error = error_path.read_bytes() if error_path.is_file() else None
    # ponytail: no lock against a sync refreshing at the same moment; uploads are rare admin actions.
    _store_sync_json(path, clean)
    try:
        ensure_token(force=True)
    except Exception:
        if isinstance(previous, dict):
            _store_sync_json(path, previous)
        else:
            path.unlink(missing_ok=True)
        # A rejected upload says nothing about the token that stays in use.
        if previous_error is None:
            error_path.unlink(missing_ok=True)
        else:
            _store_sync_json(error_path, json.loads(previous_error))
        raise ValueError("PLAUD가 이 토큰을 받아들이지 않았습니다. 이전 연결을 그대로 유지합니다.") from None


def api_get(tok: dict, path: str):
    req = urllib.request.Request(
        f"{API_BASE}/{path}",
        headers={"Authorization": f"Bearer {tok['access_token']}",
                 "Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def list_files(tok: dict) -> list[dict]:
    """List all recordings before applying the CLI's per-run transcription limit."""
    page_size = 50
    page = 1
    files = {}
    while True:
        data = api_get(tok, f"files?page={page}&page_size={page_size}")
        if isinstance(data, dict):
            rows = next((data[key] for key in ("data", "files", "items", "list")
                         if isinstance(data.get(key), list)), [])
            reported_size = data.get("page_size")
            effective_size = reported_size if type(reported_size) is int and reported_size > 0 else page_size
        else:
            rows = data if isinstance(data, list) else []
            effective_size = page_size
        before = len(files)
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]:
                files.setdefault(row["id"], row)
        if len(rows) < effective_size or len(files) == before:
            return list(files.values())
        page += 1


def fmt_dur(ms) -> str:
    if not ms:
        return "?"
    seconds = int(ms) // 1000
    if seconds < 60:
        return f"{seconds}초"
    m = seconds // 60
    return f"{m // 60}시간 {m % 60}분" if m >= 60 else f"{m}분"


def _download_recording(url: str, audio_path: str, duration_ms) -> None:
    directory = os.path.dirname(audio_path)
    prefix = "." + Path(audio_path).stem + "-"
    with tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix=prefix, suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": UA}), timeout=300
            ) as response:
                expected_bytes = response.headers.get("Content-Length", "")
                shutil.copyfileobj(response, file, length=262144)
            file.flush()
            if expected_bytes.isdecimal() and file.tell() != int(expected_bytes):
                raise RuntimeError("PLAUD audio download ended before Content-Length")
            actual = _probe_duration(file.name)
            expected = float(duration_ms or 0) / 1000
            if not math.isfinite(actual) or actual <= 0:
                raise RuntimeError("Downloaded PLAUD audio is unreadable")
            if expected > 0 and abs(actual - expected) > max(3.0, expected * 0.015):
                raise RuntimeError(f"PLAUD audio duration mismatch: {actual:.0f}s downloaded, {expected:.0f}s expected")
            os.fsync(file.fileno())
            os.replace(temporary, audio_path)
        finally:
            temporary.unlink(missing_ok=True)


def safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_()[]" else "-" for c in name)
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-")[:90] or "plaud"


def _resolve_kst_stamp(meta: dict) -> tuple[str, str]:
    """Convert the provider's recording start instant to KST. Unzoned API values are UTC."""
    value = meta.get("start_at")
    try:
        if type(value) in (int, float) or isinstance(value, str) and value.isascii() and value.isdigit():
            epoch = float(value)
            dt = datetime.fromtimestamp(epoch / 1000 if abs(epoch) >= 1e11 else epoch, timezone.utc)
        elif isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", value):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        else:
            return "", ""
        stamp = dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")
        return stamp, stamp[:10]
    except (ValueError, TypeError, OverflowError, OSError):
        return "", ""


def write_note(meta: dict, transcript: str, audio_path: str, *, transcription_model: str = GROQ_MODEL) -> str:
    os.makedirs(INBOX_DIR, exist_ok=True)
    stamp, day = _resolve_kst_stamp(meta)
    recorded_at = f"{stamp} KST" if stamp and not stamp.endswith(" KST") else stamp
    fid = str(meta["id"])
    title = str(meta.get("name") or fid)
    short = re.sub(r"[^a-zA-Z0-9._-]", "_", fid[-6:])
    stem = f"{day or 'undated'}_{safe_name(title)}_{short}"
    path = os.path.join(INBOX_DIR, stem + ".md")
    fid_field = f"plaud_id: {json.dumps(fid)}"
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as existing:
            header = existing.read(4096).split("\n---\n", 1)[0].splitlines()
        if fid_field not in header and f"plaud_id: {fid}" not in header:
            digest = hashlib.sha256(fid.encode()).hexdigest()[:16]
            path = os.path.join(INBOX_DIR, f"{stem}_{digest}.md")
    chars = len(transcript)
    body = f"""---
title: {json.dumps(title, ensure_ascii=False)}
type: transcript
tags: [plaud, transcript]
private: true
created: {datetime.now(KST):%Y-%m-%d}
updated: {datetime.now(KST):%Y-%m-%d}
source: plaud
{fid_field}
recorded_at: {json.dumps(recorded_at)}
plaud_recorded_at: {json.dumps(recorded_at)}
duration: {json.dumps(fmt_dur(meta.get('duration')), ensure_ascii=False)}
audio: {json.dumps(audio_path, ensure_ascii=False)}
chars: {chars}
summarized: false
---

# {title}

- 녹음: {recorded_at} · {fmt_dur(meta.get('duration'))}
- 원본: `{audio_path}`
- 전사: Groq {transcription_model} ({chars:,}자)

## 전사본

{transcript}
"""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=INBOX_DIR, delete=False) as f:
        tmp = f.name
        try:
            f.write(body)
            f.close()
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return path


def post_inbox(event: dict) -> bool:
    try:
        with open(INBOX_SUBS, encoding="utf-8") as f:
            subs = json.load(f)
        route = subs.get("inbox") or (subs.get("routes") or {}).get("inbox") or {}
        secret = route["secret"]
        body = json.dumps(event, ensure_ascii=False).encode("utf-8")
        ts = str(int(time.time()))
        sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        req = urllib.request.Request(INBOX_URL, data=body, method="POST", headers={
            "Content-Type": "application/json", "X-Webhook-Timestamp": ts, "X-Webhook-Signature-V2": sig})
        with _DIRECT_OPENER.open(req, timeout=15) as r:
            ok = 200 <= r.status < 300
        log(f"inbox {'ok' if ok else 'http' + str(r.status)} {event.get('id')}")
        return ok
    except Exception as e:
        log(f"inbox fail {event.get('id')}: {e}")
        return False


def acquire_lock() -> bool:
    os.makedirs(STATE_DIR, exist_ok=True)
    if os.path.exists(LOCK_PATH):
        try:
            age = time.time() - os.path.getmtime(LOCK_PATH)
            if age > LOCK_STALE_SEC:
                os.unlink(LOCK_PATH)
        except OSError:
            pass
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_lock() -> None:
    try:
        os.unlink(LOCK_PATH)
    except OSError:
        pass


_SYNC_DEFAULTS = {"scheduler": "hermes", "enabled": False, "interval_minutes": 30}
_SYNC_BATCH_SIZE = 4


def _store_sync_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _sync_preferences() -> dict:
    path = Path(STATE_DIR) / "plaud-sync-settings.json"
    try:
        return {**_SYNC_DEFAULTS, **json.loads(path.read_text(encoding="utf-8"))}
    except FileNotFoundError:
        return dict(_SYNC_DEFAULTS)


def _last_sync_run() -> dict | None:
    path = Path(STATE_DIR) / "plaud-sync-run.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _run_for_settings() -> dict | None:
    """Do not leave manual sync disabled after an interrupted worker exits."""
    last = _last_sync_run()
    if not last or last.get("status") != "running":
        return last
    try:
        with open(LOCK_PATH + ".guard", "rb") as guard:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return last
    except FileNotFoundError:
        pass
    except OSError:
        return last
    # Only change the status sent to the browser. The lock owner controls the log.
    try:
        if time.time() - os.path.getmtime(LOCK_PATH) <= LOCK_STALE_SEC:
            return last
    except FileNotFoundError:
        pass
    return {**last, "status": "error"}


def _sync_due(preferences: dict) -> bool:
    last = _last_sync_run()
    if not last:
        return True
    started = datetime.fromisoformat(last["started_at"])
    return (datetime.now(timezone.utc) - started).total_seconds() >= preferences["interval_minutes"] * 60


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sync_result(status: str, *, discovered: int = 0, imported: int = 0, failed: int = 0) -> dict:
    return {"status": status, "discovered": discovered, "imported": imported, "failed": failed}


def _save_sync_run(started: str, result: dict) -> None:
    _store_sync_json(Path(STATE_DIR) / "plaud-sync-run.json", {
        **result, "started_at": started, "finished_at": None if result["status"] == "running" else _utc_timestamp(),
    })


def update_sync_preferences(payload: dict) -> dict:
    if (not isinstance(payload, dict) or payload.keys() != _SYNC_DEFAULTS.keys()
            or payload["scheduler"] not in ("hermes", "notes_desk")
            or type(payload["enabled"]) is not bool or type(payload["interval_minutes"]) is not int
            or not 1 <= payload["interval_minutes"] <= 1440):
        raise ValueError("자동 수집 간격은 1~1440분으로 설정하세요.")
    _store_sync_json(Path(STATE_DIR) / "plaud-sync-settings.json", payload)
    return payload


def sync_settings(login: str, local_admin: bool, *, operation: str, payload: dict | None = None) -> tuple[int, dict]:
    from connection_settings import installation_settings, is_settings_admin

    engine = _load_notes_engine()
    baseline = installation_settings(engine.load_env_map(), os.environ)
    if not is_settings_admin(baseline, login, local_admin):
        return 403, {"ok": False, "error": "PLAUD 수집을 관리할 권한이 없습니다."}
    try:
        if operation == "token":
            upload_token(payload or {})
        settings = update_sync_preferences(payload) if operation == "update" else _sync_preferences()
    except ValueError as error:
        return 400, {"ok": False, "error": str(error)}
    auth = token_status()
    configured = auth["state"] != "missing"
    if operation == "sync" and not configured:
        return 409, {"ok": False, "error": "서버에 PLAUD 계정 연결이 필요합니다."}
    return 200, {"ok": True, **settings, "configured": configured, "auth": auth, "last_run": _run_for_settings()}


def _require_live_vault_dirs() -> None:
    """Refuse to import into a folder that was deleted under a container bind mount.

    A vault reorganization that copies folders and deletes the originals leaves the
    worker's bind pointing at an unlinked directory: writes there vanish silently.
    """
    for path in (INBOX_DIR, AUDIO_DIR):
        try:
            unlinked = os.stat(path).st_nlink == 0
        except FileNotFoundError:
            continue  # created on first import
        if unlinked:
            raise RuntimeError(f"vault folder was moved or deleted ({path}); reinstall the transcription worker")


def run_notes_desk_sync(*, scheduled: bool = False) -> dict:
    if token_status()["state"] == "missing":
        return _sync_result("skipped")
    try:
        result = _sync_entry(["--limit", str(_SYNC_BATCH_SIZE)], origin="scheduled" if scheduled else "manual")
    except Exception as error:
        log(f"Notes Desk PLAUD sync failed ({type(error).__name__})")
        result = _sync_result("error")
    if result["status"] == "error":
        return {**result, "ok": False, "error": "PLAUD 녹음을 가져오지 못했습니다. 설정에서 최근 수집 결과를 확인해 주세요."}
    return result


def watch_notes_desk_sync() -> None:
    while True:
        run_notes_desk_sync(scheduled=True)
        time.sleep(max(1, 60 - time.time() % 60))


def _sync_entry(args: list[str], *, origin: str) -> dict:
    if "--reprocess" in args:
        idx = args.index("--reprocess")
        target_path = args[idx + 1]
        ne = _load_notes_engine()
        if not ne:
            raise RuntimeError("notes_engine unavailable")
        res = ne.reprocess_existing_file(target_path)
        out(json.dumps(res, ensure_ascii=False, indent=2))
        return _sync_result("complete")

    check = "--check" in args
    dry = "--dry-run" in args
    mark = "--mark-seen" in args
    retry_all = "--retry-all" in args
    limit = None
    if "--limit" in args:
        limit = int(args[args.index("--limit") + 1])

    read_only = check or dry
    if origin != "hermes" and (retry_all or mark):
        raise ValueError("Notes Desk sync can only import new recordings.")
    if origin == "hermes" and not read_only and not mark and not retry_all:
        if _sync_preferences()["scheduler"] == "notes_desk":
            return _sync_result("skipped")
    config = _sync_preferences() if origin == "scheduled" else None
    if config and (config["scheduler"] != "notes_desk" or not config["enabled"]):
        return _sync_result("skipped")
    if not read_only:
        _require_live_vault_dirs()

    # All entry points share the provider's token and done index. Keep a
    # process-owned guard even if a long transcription exceeds the old lock TTL.
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(LOCK_PATH + ".guard", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _sync_result("busy")
        # Another process could change ownership while this task was waiting.
        preferences = _sync_preferences()
        if origin == "scheduled":
            if preferences["scheduler"] != "notes_desk" or not preferences["enabled"] or not _sync_due(preferences):
                return _sync_result("skipped")
        elif origin == "hermes" and not read_only and not mark and not retry_all and preferences["scheduler"] == "notes_desk":
            return _sync_result("skipped")
        if not acquire_lock():
            return _sync_result("busy")
        try:
            should_log = not (read_only or mark)
            started = _utc_timestamp()
            if should_log:
                _save_sync_run(started, _sync_result("running"))
            try:
                result = _sync_recordings(check=check, dry=dry, mark=mark, retry_all=retry_all, limit=limit,
                                          notify=origin == "hermes")
            except Exception:
                if should_log:
                    _save_sync_run(started, _sync_result("error"))
                raise
            if should_log:
                _save_sync_run(started, result)
            return result
        finally:
            release_lock()


def _transcribed_recordings(todo, tok, settings, state, pending_files, failed, notify):
    """Yield after checkpointing each recording, before downloading the next one."""
    done = state["done"]
    for f in todo:
        fid = f["id"]
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", fid):
                raise ValueError("Invalid recording ID")
            if pending := pending_files.get(fid):
                yield (pending["meta"], fmt_dur(pending["meta"].get("duration")),
                       len(pending["transcript"]), fid, done[fid]["note"], pending["audio"],
                       pending["transcript"], pending["segments"])
                continue
            meta = api_get(tok, f"files/{fid}")
            if isinstance(meta.get("data"), dict):
                meta = meta["data"]
            if meta.setdefault("id", fid) != fid:
                raise ValueError("Recording ID mismatch")
            if not meta.get("start_at"):
                meta["start_at"] = f.get("start_at")
            if not meta.get("duration"):
                meta["duration"] = f.get("duration")
            url = meta.get("presigned_url") or meta.get("presignedUrl")
            if not url:
                raise RuntimeError("no presigned_url")
            audio_path = os.path.join(AUDIO_DIR, f"{fid}.mp3")
            _download_recording(url, audio_path, meta.get("duration"))
            transcript, segments = transcribe_file(audio_path, groq_key(settings), context_hint=str(meta.get("name") or ""), settings=settings)
            if not transcript.strip():
                raise RuntimeError("empty transcript")
            note = write_note(meta, transcript, audio_path, transcription_model=settings.get("PLAUD_GROQ_MODEL") or GROQ_MODEL)
            done[fid] = {
                "note": note, "at": int(time.time()),
                "chars": len(transcript), "segments": len(segments),
                "name": meta.get("name"),
            }
            if not notify:
                done[fid]["pending"] = {
                    "audio": audio_path, "transcript": transcript, "segments": segments,
                    "meta": {key: meta.get(key) for key in ("id", "name", "duration")},
                }
            state["done"] = done
            save_state(state)
            yield (meta, fmt_dur(meta.get("duration")), len(transcript),
                   fid, note, audio_path, transcript, segments)
        except Exception as e:
            failed.append((f.get("name") or fid, str(e)[:120]))
            log(f"fail {fid}: {type(e).__name__}")


def _sync_recordings(*, check: bool, dry: bool, mark: bool, retry_all: bool,
                     limit: int | None, notify: bool) -> dict:
    tok = ensure_token()
    try:
        files = list_files(tok)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            tok = ensure_token(force=True)
            files = list_files(tok)
        else:
            raise
    files = [f for f in files if isinstance(f, dict) and f.get("id")]
    files.sort(key=lambda f: _resolve_kst_stamp(f)[0], reverse=True)

    state = load_state()
    done = state.setdefault("done", {})
    pending_files = {fid: row["pending"] for fid, row in done.items()
                     if isinstance(row, dict) and row.get("pending")}
    new = files if retry_all else [
        f for f in files if f["id"] not in done or f["id"] in pending_files
    ]

    if check:
        out(f"플라우드 {len(files)}건 중 신규 {len(new)}건")
        for f in files[:8]:
            flag = "NEW " if f["id"] in {n["id"] for n in new} else "    "
            out(f"{flag}{_resolve_kst_stamp(f)[0][:16]} · {fmt_dur(f.get('duration'))} · {f.get('name')}")
        return {**_sync_result("complete", discovered=len(new)), "provider_total": len(files)}

    if dry or mark:
        if mark:
            for f in new:
                done[f["id"]] = {"marked": True, "at": int(time.time())}
            state["done"] = done
            save_state(state)
            out(f"신규 {len(new)}건을 처리 완료로 표시")
        else:
            out(f"신규 {len(new)}건 (전사 안 함)")
        return {**_sync_result("complete", discovered=len(new)), "provider_total": len(files)}

    if not new:
        return {**_sync_result("complete", discovered=len(new)), "provider_total": len(files)}

    processed, failed = 0, []
    ne = _load_notes_engine()
    if not notify and limit and not retry_all:
        # A recurring failed import must not occupy all four slots forever. Reserve
        # one retry when the queue is full, taking the least recent attempt first.
        waiting = [f for f in new if f["id"] in pending_files]
        waiting.sort(key=lambda f: done[f["id"]].get("attempted_at", 0))
        fresh = [f for f in new if f["id"] not in pending_files]
        if waiting and fresh and limit > 1:
            new = fresh[:limit-1] + waiting + fresh[limit-1:]
        else:
            new = fresh + waiting
    todo = new if limit is None else new[:limit]
    settings = _transcription_config()
    os.makedirs(AUDIO_DIR, exist_ok=True)
    unsent = []
    indexed = 0
    stream = _transcribed_recordings(todo, tok, settings, state, pending_files, failed, notify)
    for meta, dur, chars, fid, note, audio_path, transcript, segments in stream:
        processed += 1
        name = meta.get("name") or fid
        rel = f"02_work/plaud-inbox/{os.path.basename(note)}"
        res = None
        if ne:
            try:
                if done[fid].get("pending"):
                    path = Path(note)
                    iid = ne._make_plaud_item_id({"plaud_id": fid}, path)
                    with closing(ne.get_db()) as conn:
                        exists = conn.execute("SELECT 1 FROM items WHERE id = ?", (iid,)).fetchone()
                        deleted = ne._item_deleted(conn, iid)
                    if deleted or exists:
                        if not deleted:
                            if ne.resume_plaud_views(iid, fid):
                                raise ValueError("Required views pending")
                            indexed += 1
                        done[fid].pop("pending", None)
                        done[fid].pop("attempted_at", None)
                        save_state(state)
                        continue
                res = ne.process_plaud_note(note, meta, transcript, segments=segments, audio_path=audio_path)
                if not notify and res and res.get("pending_views"):
                    res = None
            except Exception as e:
                log(f"notes_engine fail {fid}: {type(e).__name__}")

        if res:
            indexed += 1
            if done[fid].pop("pending", None):
                done[fid].pop("attempted_at", None)
                save_state(state)
        elif not notify:
            done[fid]["attempted_at"] = time.time_ns()
            save_state(state)
            failed.append((name, "Notes Desk에서 노트를 색인하지 못했습니다."))
        if not notify:
            continue

        if res:
            rel = f"02_work/plaud-inbox/{os.path.basename(res.get('md_path') or note)}"
            if chars < 800 and res.get("category") == "memo":
                log(f"trivial recording, no event {fid}")
                continue
            item_id = res["item_id"]
            web_ref = f"{NOTES_WEB_PATH}?id={item_id}"
            body = (
                f"분류: {res['category']}"
                + (f" · 시리즈: {res['series']}" if res.get("series") else "")
                + f"\n{res['short_summary']}\n노트: {rel}\n웹 보기: {web_ref}"
            )
            event = {
                "id": f"plaud-{fid}",
                "source": "plaud",
                "kind": f"recording_summary:{res['category']}",
                "priority": "high" if res["category"] in ("sales", "coaching_in", "tutoring_out") else "normal",
                "title": f"녹음 정리: {res['title']} ({dur})",
                "summary": body[:1450],
            }
        else:
            event = {
                "id": f"plaud-{fid}",
                "source": "plaud",
                "kind": "recording_transcribed",
                "priority": "normal",
                "title": f"녹음 전사 완료: {name} ({dur}, {chars:,}자)",
                "summary": f"노트: {rel}\n전사 앞부분:\n{transcript[:EXCERPT_CHARS]}",
            }
        if not post_inbox(event):
            unsent.append((name, dur, chars))

    if unsent:
        lines = [f"🎙️ 플라우드 신규 {len(unsent)}건 전사 완료"]
        for name, dur, chars in unsent:
            lines.append(f"· {name} ({dur}, {chars:,}자)")
        lines.append("→ `02_work/plaud-inbox/`")
        out("\n".join(lines))
    if failed and notify:
        out("⚠️ 실패: " + " / ".join(f"{n} ({e})" for n, e in failed))
    status = "partial" if indexed and failed else "error" if failed else "complete"
    return {**_sync_result(status, discovered=len(new), imported=indexed if not notify else processed,
                           failed=len(failed)), "provider_total": len(files)}


def main() -> int:
    if sys.argv[1:] == ["--notes-desk-scheduled"]:
        result = run_notes_desk_sync(scheduled=True)
        return 1 if result["status"] == "error" else 0
    _sync_entry(sys.argv[1:], origin="hermes")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        log(f"fatal: {exc}")
        out(f"⚠️ 플라우드 동기화 실패: {str(exc)[:200]}")
        sys.exit(1)
