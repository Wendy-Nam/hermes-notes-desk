import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from unittest.mock import patch

import doc_ingest
import notes_engine as ne
import server
from scripts import plaud_sync


def wav_fixture():
    audio = io.BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes((b"\x00\x01" * 80 + b"\x00\xff" * 80) * 100)
    return audio.getvalue()


class AudioIngestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = root / "state"
        self.addCleanup(patch.stopall)
        patch.multiple(ne, STATE_DIR=state, ITEMS_DIR=state / "items", DB_PATH=state / "index.db",
                       DATA_DIR=root, INBOX_DIR=root / "inbox", STUDY_DIR=root / "study",
                       AUDIO_DIR=root / "audio", ENV_PATH=root / ".env").start()
        patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME="", PUBLIC_ORIGIN=None).start()
        patch.dict(os.environ, {"GROQ_API_KEY": "test-groq-key"}).start()
        patch.object(ne, "choose_recommended_template", return_value="timeline").start()
        patch.object(ne, "get_workspace_preferences", return_value={"recommend_recording_template": False}).start()
        patch.object(ne, "learn_glossary_from_item").start()
        patch.object(ne, "index_item_embeddings").start()
        self.listener = ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        self.base = f"http://127.0.0.1:{self.listener.server_port}/api"
        threading.Thread(target=self.listener.serve_forever, daemon=True).start()
        self.addCleanup(self.listener.server_close)
        self.addCleanup(self.listener.shutdown)

    def post(self, audio, name="회의.wav", *, title="", headers=None):
        request = Request(f"{self.base}/ingest/audio", data=audio, headers={
            "Content-Type": "application/octet-stream",
            "Origin": f"http://127.0.0.1:{self.listener.server_port}",
            "X-Notes-Filename": quote(name),
            "X-Notes-Title": quote(title),
            **(headers or {}),
        })
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 202)
            return json.load(response)["job_id"]

    def finished(self, job_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with urlopen(f"{self.base}/jobs/{job_id}", timeout=5) as response:
                job = json.load(response)["job"]
            if job["status"] != "running":
                return job
            time.sleep(0.03)
        self.fail("Audio job did not finish")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_upload_creates_searchable_recording_and_playable_audio_with_retry(self):
        data = wav_fixture()
        segments = [{"start": 0.13, "end": 1.2, "text": "테스트전사 음성입니다."}]
        answers = [
            OSError("standard view temporarily unavailable"), ("## 요약\n\n첫 요약.", "mock-model"),
            ("## 상세 노트\n\n복구한 노트.", "mock-model"),
        ]
        with (
            patch.object(plaud_sync, "transcribe_verbose", return_value=(segments[0]["text"], segments)) as groq,
            patch.object(ne, "classify_and_title", return_value={"title": "자동 제목", "category": "meeting", "series": ""}),
            patch.object(ne, "refine_transcript_text", return_value="[00:00] **참석자** 테스트전사 음성입니다."),
            patch.object(ne, "llm_chat", side_effect=answers),
        ):
            first = self.finished(self.post(data, title="내 회의"))
            self.assertEqual(first["status"], "done", first["error"])
            self.assertEqual(first["result"]["pending_views"], ["detailed"])
            second = self.finished(self.post(data))
            self.assertEqual(second["status"], "done", second["error"])
            self.assertEqual(second["result"]["pending_views"], [])
            self.assertEqual(groq.call_count, 1)

        item_id = first["result"]["item_id"]
        self.assertEqual(second["result"]["item_id"], item_id)
        self.assertEqual([item["id"] for item in ne.search_items("테스트전사", kind="transcript")], [item_id])
        detail = ne.get_item_detail(item_id)
        self.assertTrue(detail["meta"]["title"].endswith("내 회의"))
        self.assertEqual(detail["meta"]["source_type"], "audio_upload")
        self.assertEqual(detail["segments"], segments)
        self.assertIn("테스트전사", detail["refined_text"])
        self.assertIn("테스트전사", detail["raw_text"])
        self.assertEqual(set(detail["views"]), {"brief", "detailed"})
        self.assertTrue(detail["has_audio"])
        audio = Path(detail["meta"]["audio_path"])
        self.assertEqual(audio.with_name("original.wav").read_bytes(), data)
        self.assertEqual(audio.stat().st_mode & 0o777, 0o600)
        request = Request(f"{self.base}/audio/{item_id}", headers={"Range": "bytes=0-15"})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Content-Type"], "audio/mpeg")
            self.assertEqual(response.read(), audio.read_bytes()[:16])
        self.assertFalse(list((ne.STATE_DIR / "audio-uploads").iterdir()))

    def test_request_validates_type_and_size_before_processing(self):
        for code, name, headers in (
            (400, "file.pdf", {}),
            (415, "file.wav", {"Content-Type": "text/plain"}),
            (413, "file.wav", {"Content-Length": str(doc_ingest.AUDIO_UPLOAD_MAX_BYTES + 1)}),
        ):
            with self.subTest(code=code), self.assertRaises(HTTPError) as error:
                self.post(b"audio", name, headers=headers)
            self.assertEqual(error.exception.code, code)
        self.assertFalse((ne.STATE_DIR / "audio-uploads").exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_invalid_or_overlength_recording_does_not_reach_transcription(self):
        with patch.object(plaud_sync, "transcribe_verbose") as groq:
            bad = self.finished(self.post(b"unreadable audio"))
            self.assertEqual(bad["status"], "error")
            self.assertIn("오디오를 읽지", bad["error"])
            with patch.object(doc_ingest, "AUDIO_UPLOAD_MAX_SECONDS", 1):
                long = self.finished(self.post(wav_fixture()))
            self.assertEqual(long["status"], "error")
            self.assertIn("4시간", long["error"])
            groq.assert_not_called()
        self.assertEqual(ne.search_items(kind="transcript"), [])
        self.assertFalse(list((ne.STATE_DIR / "audio-uploads").iterdir()))


if __name__ == "__main__":
    unittest.main()
