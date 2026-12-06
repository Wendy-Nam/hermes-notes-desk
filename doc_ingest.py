#!/usr/bin/env python3
"""doc_ingest.py — Universal study material ingestor for notes-desk.

Supports:
  - PDF (pypdf/pdftotext + pdftoppm slide rendering + Vision diagram/table extraction)
  - PPTX (python-pptx slides, notes, tables)
  - DOCX (python-docx paragraphs, tables)
  - MD / TXT
  - YouTube URL (yt-dlp subtitles or audio -> Groq Whisper verbose_json)
  - GitHub repo URL (public archive -> README, tree, .ipynb cells, key code files)
  - Web article URL (HTML text & title extraction)

100% env-configurable and free of hardcoded personal data.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html as _html
import http.client
import io
import ipaddress
import json
import os
import re
import select
import shutil
import socket
import socketserver
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import SplitResult, parse_qs, quote, urljoin, urlsplit

APP_DIR = Path(os.environ.get("NOTES_DESK_APP_DIR") or Path(__file__).resolve().parent)
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import notes_engine as ne  # noqa: E402


_PUBLIC_WEB_MAX = 4 * 1024 * 1024
_REPO_ARCHIVE_MAX = 32 * 1024 * 1024
_YOUTUBE_HOMES = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                  "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be"}
_YOUTUBE_SERVICES = _YOUTUBE_HOMES | {"youtubei.googleapis.com", "consent.youtube.com", "consent.google.com",
                                     "jnn-pa.googleapis.com", "www.google.com"}
_GITHUB_HOMES = {"github.com", "www.github.com"}
_GITHUB_ARCHIVE_HOSTS = {"api.github.com", "codeload.github.com"}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_VIDEO_ID = re.compile(r"[a-zA-Z0-9_-]{11}\Z")
_DOMAIN_TRANSITION = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
_AMBIGUOUS_URL = re.compile(r"[\s\\\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})")


def _parse_public_url(url: str) -> tuple[SplitResult, str, int]:
    if len(url) > 8192 or _AMBIGUOUS_URL.search(url):
        raise ValueError("공개 HTTP 또는 HTTPS 주소를 입력해 주세요.")
    try:
        parsed = urlsplit(url)
        authority = r"(?:\[[0-9a-fA-F:.]+\]|[^:\[\]]+)(?::[0-9]+)?"
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or "%" in parsed.netloc or not re.fullmatch(authority, parsed.netloc)):
            raise ValueError()
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        default_port = 443 if parsed.scheme == "https" else 80
        port = default_port if parsed.port is None else parsed.port
        if not 0 < port < 65536:
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            if (len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in labels)
                    or all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in labels)):
                raise ValueError() from None
    except (UnicodeError, ValueError):
        raise ValueError("인증 정보가 없는 유효한 공개 HTTP 또는 HTTPS 주소를 입력해 주세요.") from None
    return parsed, host, port


def _addresses_are_public(host: str, port: int) -> list[tuple]:
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        raise ValueError("공개 주소의 DNS를 확인하지 못했습니다.") from None
    if not records:
        raise ValueError("공개 주소의 DNS를 확인하지 못했습니다.")
    for family, _, _, _, target in records:
        address = ipaddress.ip_address(target[0])
        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped or address.sixtofour or address.teredo or any(address in net for net in _DOMAIN_TRANSITION):
                raise ValueError("직접 연결할 수 있는 공개 주소만 가져올 수 있습니다.")
        if family not in (socket.AF_INET, socket.AF_INET6) or not address.is_global or address.is_multicast or address.is_reserved:
            raise ValueError("공개 인터넷 주소만 가져올 수 있습니다.")
    return records


def _connect_public(host: str, port: int, deadline: float) -> socket.socket:
    # Connect to the exact validated addresses. Connecting by hostname would resolve it again.
    for family, socktype, proto, _, target in _addresses_are_public(host, port):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(remaining)
            sock.connect(target)
            return sock
        except OSError:
            sock.close()
    raise OSError("공개 주소에 연결하지 못했습니다.")


def _fetch_public(url: str, *, max_bytes: int, hosts: set[str] | None = None, timeout: float = 35) -> bytes:
    deadline = time.monotonic() + timeout
    for _ in range(6):
        parsed, host, port = _parse_public_url(url)
        if hosts is not None and (host not in hosts or parsed.scheme != "https" or port != 443):
            raise ValueError("이 가져오기 기능에서 지원하는 주소로만 연결할 수 있습니다.")
        target = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parsed.query:
            target += "?" + quote(parsed.query, safe="%:/?@!$&'()*+,;=-._~")
        with closing(http.client.HTTPConnection(host, port)) as client:
            client.auto_open = 0
            pinned = _connect_public(host, port, deadline)
            client.sock = pinned
            if parsed.scheme == "https":
                client.sock = ssl.create_default_context().wrap_socket(pinned, server_hostname=host)
            client.request("GET", target, headers={
                "User-Agent": "Mozilla/5.0 (compatible; NotesDeskIngestor/1.0)",
                "Accept-Encoding": "identity",
            })
            with client.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    redirect = response.getheader("Location")
                    if not redirect or _AMBIGUOUS_URL.search(redirect):
                        raise ValueError("가져오기 주소의 리디렉션이 올바르지 않습니다.")
                    url = urljoin(url, redirect)
                    continue
                if not 200 <= response.status < 300:
                    raise ValueError(f"공개 자료를 가져오지 못했습니다 (HTTP {response.status}).")
                if response.length is not None and response.length > max_bytes:
                    raise ValueError("가져올 자료가 제한된 크기를 초과합니다.")
                raw = bytearray()
                while len(raw) <= max_bytes:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("자료를 가져오는 시간이 초과되었습니다.")
                    sock = client.sock or getattr(getattr(response.fp, "raw", None), "_sock", None)
                    if sock is not None and sock.fileno() >= 0:
                        sock.settimeout(remaining)
                    chunk = response.read1(min(64 * 1024, max_bytes + 1 - len(raw)))
                    if not chunk:
                        return bytes(raw)
                    raw.extend(chunk)
                raise ValueError("가져올 자료가 제한된 크기를 초과합니다.")
    raise ValueError("가져오기 주소의 리디렉션이 너무 많습니다.")


def _youtube_watch(url: str) -> str:
    parsed, host, port = _parse_public_url(url)
    if host not in _YOUTUBE_HOMES or port != (443 if parsed.scheme == "https" else 80):
        raise ValueError("지원하는 YouTube 공개 영상 링크를 입력해 주세요.")
    if host == "youtu.be":
        video = parsed.path.strip("/")
    elif parsed.path.rstrip("/") == "/watch":
        candidates = parse_qs(parsed.query).get("v", [])
        video = candidates[0] if len(candidates) == 1 else ""
    else:
        match = re.fullmatch(r"/(?:shorts|live|embed|v)/([a-zA-Z0-9_-]+)/?", parsed.path)
        video = match[1] if match else ""
    if not _VIDEO_ID.fullmatch(video):
        raise ValueError("YouTube 개별 영상의 주소를 입력해 주세요.")
    return f"https://www.youtube.com/watch?v={video}"


class _YoutubeTunnel(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.connection.settimeout(25)
        request = self.rfile.readline(4096)
        destination = re.fullmatch(rb"CONNECT ([a-zA-Z0-9.-]+):443 HTTP/1\.[01]\r\n", request)
        if not destination:
            return
        for _ in range(40):
            line = self.rfile.readline(4096)
            if line == b"\r\n":
                break
            if not line.endswith(b"\r\n"):
                return
        else:
            return
        host = destination[1].decode("ascii").lower()
        if host not in _YOUTUBE_SERVICES and not any(host.endswith("." + domain) for domain in ("googlevideo.com", "ytimg.com", "youtube.com")):
            return
        try:
            upstream = _connect_public(host, 443, time.monotonic() + 25)
        except (OSError, ValueError):
            return
        with upstream:
            try:
                self.connection.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                sockets = (self.connection, upstream)
                total = 0
                while total < 64 * 1024 * 1024:
                    readable, _, _ = select.select(sockets, (), (), 25)
                    if not readable:
                        return
                    for source in readable:
                        chunk = source.recv(64 * 1024)
                        if not chunk:
                            return
                        total += len(chunk)
                        other = upstream if source is self.connection else self.connection
                        other.sendall(chunk)
            except OSError:
                return


@contextmanager
def _youtube_proxy():
    class Listener(socketserver.ThreadingTCPServer):
        daemon_threads = True

    with Listener(("127.0.0.1", 0), _YoutubeTunnel) as listener:
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.server_address[1]}"
        finally:
            listener.shutdown()
            thread.join()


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
            tier="vision",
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


def _youtube_audio(tmp_dir: Path, args: list[str], watch_url: str, env: dict[str, str]) -> Path:
    subprocess.run(
        [*args, "--downloader", "native", "--format", "bestaudio[protocol=https]/best[protocol=https]",
         "--max-filesize", "48M", "-o", str(tmp_dir / "media.%(ext)s"), "--", watch_url],
        env=env, check=True, capture_output=True, timeout=300,
    )
    # Decode only the downloaded audio/video containers. The postprocessor has no network protocol.
    formats = {".m4a": "mov", ".mp4": "mov", ".webm": "matroska"}
    source = next((path for path in sorted(tmp_dir.glob("media.*"))
                   if path.suffix in formats and path.is_file() and not path.is_symlink()), None)
    if source is None or source.stat().st_size > 48 * 1024 * 1024:
        raise ValueError("가져올 수 있는 YouTube 오디오 형식을 찾지 못했습니다.")
    output = tmp_dir / "audio.mp3"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
         "-f", formats[source.suffix], "-i", str(source), "-vn", "-ac", "1", "-ar", "16000",
         "-c:a", "libmp3lame", "-b:a", "64k", str(output)],
        env=env, check=True, capture_output=True, timeout=120,
    )
    return output


def extract_youtube(url: str, *, transcribe_audio: bool = True) -> tuple[str, str, dict[str, Any]]:
    watch_url = _youtube_watch(url)
    yt_bin = shutil.which("yt-dlp") or "/opt/hermes/.venv/bin/yt-dlp"
    if not os.path.exists(yt_bin):
        raise RuntimeError("yt-dlp not found")
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "SYSTEMROOT")
           if key in os.environ}
    with tempfile.TemporaryDirectory(prefix="yt_ingest_") as folder, _youtube_proxy() as proxy:
        directory = Path(folder)
        args = [
            yt_bin, "--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--no-playlist",
            "--no-cache-dir", "--socket-timeout", "25", "--retries", "1", "--extractor-retries", "1",
            "--proxy", proxy,
        ]
        try:
            meta = subprocess.run(
                [*args, "--dump-single-json", "--no-warnings", "--skip-download", "--", watch_url],
                env=env, capture_output=True, text=True, check=True, timeout=60,
            )
            info = json.loads(meta.stdout)
            title = str(info.get("title") or "YouTube Video").strip()
            dur_s = int(info.get("duration") or 0)
            dur_str = ne.format_mmss(dur_s) if dur_s else ""
            subprocess.run(
                [*args, "--skip-download", "--write-subs", "--write-auto-subs",
                 "--sub-langs", "ko,en", "--sub-format", "vtt/srt/best",
                 "-o", str(directory / "sub.%(ext)s"), "--", watch_url],
                env=env, capture_output=True, timeout=90,
            )
            files = [path for path in sorted(directory.glob("sub.*"))
                     if path.suffix in (".vtt", ".srt") and not path.is_symlink() and path.is_file()
                     and path.stat().st_size <= 2 * 1024 * 1024]
            for selected in sorted(files, key=lambda file: (".ko." not in file.name, file.name)):
                text = _parse_vtt_srt(selected.read_text(encoding="utf-8", errors="ignore"))
                if len(text) > 100:
                    return title, text, {"source_type": "youtube", "duration": dur_str, "method": "subtitles"}

            if not transcribe_audio:
                raise ValueError("가져올 자막이 없습니다. 자막 파일을 추가하거나 AI 교재 생성을 선택하세요.")
            audio = _youtube_audio(directory, args, watch_url, env)
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
            raise ValueError("공개 YouTube 영상이나 자막을 가져오지 못했습니다.") from None
        from scripts.plaud_sync import transcribe_file
        transcript, _segments = transcribe_file(str(audio))
        return title, transcript, {"source_type": "youtube", "duration": dur_str, "method": "whisper"}


def _github_repo(parsed: SplitResult) -> str:
    match = re.fullmatch(r"/([a-zA-Z0-9][a-zA-Z0-9-]{0,38})/([a-zA-Z0-9_.-]{1,100})(?:/|/(?:tree|blob)/[^?#]+)?", parsed.path)
    if not match:
        return ""
    owner, repo = match.groups()
    repo = repo.removesuffix(".git")
    return f"{owner}/{repo}" if repo and repo not in (".", "..") else ""


def _archive_files(archive: zipfile.ZipFile) -> list[tuple[PurePosixPath, zipfile.ZipInfo]]:
    if len(archive.infolist()) > 25_000:
        raise ValueError("GitHub 저장소의 파일 수가 가져오기 한도를 초과합니다.")
    files = []
    for entry in archive.infolist():
        parts = entry.filename.split("/")
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (entry.is_dir() or mode not in (0, stat.S_IFREG) or len(parts) < 2
                or any(part in ("", ".", "..", ".git", "node_modules") or not part.isprintable() or "\\" in part for part in parts)):
            continue
        files.append((PurePosixPath(*parts[1:]), entry))
    return sorted(files, key=lambda file: file[0].as_posix())


def extract_github(url: str) -> tuple[str, str, dict[str, Any]]:
    parsed, host, port = _parse_public_url(url)
    repo = _github_repo(parsed)
    if not repo or host not in _GITHUB_HOMES or port != (443 if parsed.scheme == "https" else 80):
        raise ValueError("공개 GitHub 저장소 주소를 입력해 주세요.")
    data = _fetch_public(f"https://api.github.com/repos/{repo}/zipball",
                         max_bytes=_REPO_ARCHIVE_MAX, hosts=_GITHUB_ARCHIVE_HOSTS, timeout=60)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read_github_archive(repo, archive)
    except (OSError, zipfile.BadZipFile):
        raise ValueError("GitHub 저장소의 공개 압축 파일을 읽지 못했습니다.") from None


def _read_github_archive(repo: str, archive: zipfile.ZipFile) -> tuple[str, str, dict[str, Any]]:
    files = _archive_files(archive)

    def priority(path: PurePosixPath) -> tuple[int, str]:
        rel = path.as_posix().lower()
        if rel.startswith("readme"):
            return (0, rel)
        if path.suffix == ".ipynb":
            return (1, rel)
        if path.suffix in (".md", ".txt") and "license" not in rel:
            return (2, rel)
        if path.suffix in (".py", ".ts", ".js", ".yaml", ".yml", ".json"):
            return (3, rel)
        return (9, rel)

    collected = []
    budget = 110_000
    for path, entry in sorted(files, key=lambda file: priority(file[0])):
        if budget <= 0:
            break
        limit = 500_000 if path.suffix == ".ipynb" else 120_000
        if path.suffix not in (".md", ".txt", ".py", ".ts", ".js", ".yaml", ".yml", ".ipynb") or entry.file_size > limit:
            continue
        with archive.open(entry) as stream:
            text = stream.read(limit + 1).decode("utf-8", "ignore").strip()
        if not text:
            continue
        if path.suffix == ".ipynb":
            try:
                notebook = json.loads(text)
                lines = [f"## [노트북: {path}]"]
                for index, cell in enumerate(notebook.get("cells") or [], 1):
                    source = "".join(cell.get("source") or []).strip()
                    if not source:
                        continue
                    if cell.get("cell_type") == "markdown":
                        lines.append(source)
                    elif cell.get("cell_type") == "code":
                        lines.append(f"```python\n# cell {index}\n{source[:1800]}\n```")
                text = "\n\n".join(lines)
            except (AttributeError, TypeError, ValueError):
                continue
        else:
            text = f"## [파일: {path}]\n{text[:12000]}"
        collected.append(text[:budget])
        budget -= len(collected[-1])

    tree = "\n".join(path.as_posix() for path, _ in files[:120])
    full = f"## [저장소 구조: {repo}]\n```\n{tree}\n```\n\n" + "\n\n".join(collected)
    return repo, full[:130000], {"source_type": "github", "files": len(files)}


def extract_web_article(url: str) -> tuple[str, str, dict[str, Any]]:
    raw_html = _fetch_public(url, max_bytes=_PUBLIC_WEB_MAX).decode("utf-8", "ignore")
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
    u = url.strip(" ")
    parsed, host, _ = _parse_public_url(u)
    ne.ensure_dirs()
    digest = hashlib.sha1(u.encode()).hexdigest()[:8]
    item_id = f"study_{digest}"

    if host in _YOUTUBE_HOMES:
        detected_title, raw_text, extra = extract_youtube(u, transcribe_audio=bool(templates))
    elif host in _GITHUB_HOMES and _github_repo(parsed):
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
