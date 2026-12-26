import io
import json
from subprocess import CompletedProcess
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


def wav_fixture(*, silent=False):
    audio = io.BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        samples = b"\x00\x00" * 160 if silent else b"\x00\x01" * 80 + b"\x00\xff" * 80
        stream.writeframes(samples * 100)
    return audio.getvalue()


def groq_response(text, **fields):
    return io.BytesIO(json.dumps({"text": text, **fields}).encode())


def rejected_caption(start=0, end=1):
    return {"start": start, "end": end, "text": "한글 자막", "no_speech_prob": 0.98, "avg_logprob": -1.3}


class AudioTranscriptionTest(unittest.TestCase):
    def test_host_routes_audio_and_plaud_to_selected_worker(self):
        result = CompletedProcess([], 0, '{"ok": true}', "")
        with (
            patch.multiple(server, CONTAINER_NAME="optional-agent", TRANSCRIPTION_CONTAINER="notes-worker",
                           TRANSCRIPTION_USER="10001:10001"),
            patch.object(server.subprocess, "run", return_value=result) as run,
        ):
            for function, args in (
                (doc_ingest.ingest_audio, ("/opt/data/state/notes-desk/uploads/example.wav",)),
                (plaud_sync.sync_settings, ("owner@example.test", False)),
                (plaud_sync.run_notes_desk_sync, ()),
            ):
                self.assertTrue(server._call_engine(function, *args)["ok"])
                command = run.call_args.args[0]
                self.assertIn("notes-worker", command)
                self.assertIn("10001:10001", command)
                self.assertNotIn("optional-agent", command)
            server._call_engine(ne.rag_status)
            command = run.call_args.args[0]
            self.assertIn("optional-agent", command)
            self.assertIn("hermes", command)
            self.assertNotIn("notes-worker", command)

    def test_missing_peak_measurement_still_allows_transcription(self):
        with patch.object(plaud_sync.subprocess, "run", side_effect=OSError("ffmpeg unavailable")):
            self.assertFalse(plaud_sync._is_digitally_silent("fixture.mp3"))

    def test_rejected_chunk_does_not_appear_or_change_later_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            chunk = Path(tmp) / "part.mp3"
            chunk.write_bytes(b"fixture")
            speech = {"start": 1.15, "end": 2.5, "text": "정상 발화"}
            responses = [
                groq_response("한글 자막", segments=[rejected_caption()]),
                groq_response("정상 발화, 한글 자막", segments=[speech, rejected_caption(2.8, 3.2)]),
                groq_response("한글 자막", segments=[]),
                groq_response("구간 없는 정상 발화"),
            ]
            chunks = [(str(chunk), offset) for offset in (0, 6, 10, 12)]
            with (
                patch.object(plaud_sync._DIRECT_OPENER, "open", side_effect=responses),
                patch.object(plaud_sync, "split_audio_silence_aware", return_value=chunks),
                patch.object(plaud_sync, "_probe_duration", return_value=3),
                patch.object(plaud_sync, "_is_digitally_silent", return_value=False),
                patch.object(plaud_sync, "_load_notes_engine", return_value=None),
                patch.object(plaud_sync, "log"),
            ):
                text, segments = plaud_sync.transcribe_preprocessed_audio(
                    str(chunk), tmp, "fake-key", context_hint="", settings={},
                )
            self.assertEqual(text, "정상 발화\n\n구간 없는 정상 발화")
            self.assertEqual([(s["start"], s["end"]) for s in segments], [(7.15, 8.5), (12, 15)])

    def test_chunks_are_transcribed_without_a_prompt(self):
        """Whisper reads a glossary or previous-tail prompt back as speech on noisy audio."""
        with tempfile.TemporaryDirectory() as tmp:
            chunk = Path(tmp) / "part.mp3"
            chunk.write_bytes(b"fixture")
            speech = {"start": 0.0, "end": 1.0, "text": "정상 발화"}
            with (
                patch.object(plaud_sync._DIRECT_OPENER, "open", side_effect=[
                    groq_response("정상 발화", segments=[speech]) for _ in range(2)]) as groq,
                patch.object(plaud_sync, "split_audio_silence_aware", return_value=[(str(chunk), 0), (str(chunk), 6)]),
                patch.object(plaud_sync, "_is_digitally_silent", return_value=False),
                patch.object(ne, "load_glossary_prompt", return_value="핵심 용어 및 고유명사: 예시."),
                patch.object(plaud_sync, "log"),
            ):
                plaud_sync.transcribe_preprocessed_audio(str(chunk), tmp, "fake-key", context_hint="예시", settings={})
        self.assertEqual(groq.call_count, 2)
        for call in groq.call_args_list:
            self.assertNotIn(b'name="prompt"', call.args[0].data)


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
        ne.set_workspace_preferences(recording_detailed_note=True)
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

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_upload_with_only_rejected_segments_reports_no_speech(self):
        with patch.object(plaud_sync._DIRECT_OPENER, "open", return_value=groq_response(
            "한글 자막", segments=[rejected_caption()],
        )), patch.object(ne, "process_recording") as process:
            job = self.finished(self.post(wav_fixture()))
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"], "녹음에서 전사할 음성을 찾지 못했습니다.")
        process.assert_not_called()
        self.assertFalse(list((ne.AUDIO_DIR / "uploads").iterdir()))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_upload_with_digital_silence_skips_groq(self):
        with patch.object(plaud_sync._DIRECT_OPENER, "open") as groq:
            job = self.finished(self.post(wav_fixture(silent=True)))
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"], "녹음에서 전사할 음성을 찾지 못했습니다.")
        groq.assert_not_called()
        self.assertFalse(list((ne.AUDIO_DIR / "uploads").iterdir()))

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


class VaultFolderGuardTest(unittest.TestCase):
    def test_refuses_unlinked_inbox(self):
        real_stat = os.stat
        def fake_stat(path, *a, **k):
            result = real_stat(tempfile.gettempdir())
            return os.stat_result((result.st_mode, 0, 0, 0, 0, 0, 0, 0, 0, 0)) if path == plaud_sync.INBOX_DIR else result
        with patch.object(plaud_sync.os, "stat", fake_stat):
            with self.assertRaises(RuntimeError):
                plaud_sync._require_live_vault_dirs()

    def test_allows_live_and_missing_folders(self):
        with tempfile.TemporaryDirectory() as live, \
                patch.object(plaud_sync, "INBOX_DIR", live), \
                patch.object(plaud_sync, "AUDIO_DIR", os.path.join(live, "missing")):
            plaud_sync._require_live_vault_dirs()


class PromptEchoTest(unittest.TestCase):
    def test_glossary_prompt_read_back_over_silence_is_dropped(self):
        segs = [
            {"start": 0, "end": 40, "text": "신경전형이 인기있는 용어 및 고유명사. Mnemosyne, OmniRoute, BukForge, Jev, Plaud."},
            {"start": 48, "end": 70, "text": "Mnemosyne, OmniRoute, BulkForge, Jel, LoRA, MCP."},
            {"start": 70, "end": 78, "text": "Mnemaus, ESP, Bf, Fx, FxO, Lf, Fx, F., Fb5, F7, FxF, E, V, D..."},
            {"start": 78, "end": 90, "text": "안녕하세요. 남서아입니다. 사과, 배, 포도 다 좋아해요."},
        ]
        with patch.object(ne, "_prompt_terms", return_value={"mne", "omn", "bul", "jev", "lor", "mcp", "pla"}):
            kept = ne._drop_hallucinated_segments(segs)
        self.assertEqual([seg["start"] for seg in kept], [78])

    def test_silent_intro_stock_lines_and_lines_between_them_are_dropped(self):
        segs = [
            {"start": 0, "text": "한국어 자막은 설정에서 선택하실 수 있습니다.", "no_speech_prob": 0.64, "avg_logprob": -0.3},
            {"start": 30, "text": "이곳은 한국의 한 대중교통기구의 한 대중교통기구가 되었습니다.", "no_speech_prob": 0.61, "avg_logprob": -0.3},
            {"start": 60, "text": "이는 우리의 기술이 필요합니다.", "no_speech_prob": 0.62, "avg_logprob": -0.7},
            {"start": 90, "text": "시청해주셔서 감사합니다. 네, 여보세요.", "no_speech_prob": 0.79, "avg_logprob": -0.6},
            {"start": 100, "text": "직전 발화: \"기본 브라우저는 어사이드예요.\"", "no_speech_prob": 0.04, "avg_logprob": -0.5},
            {"start": 110, "text": "1, 2, 7, 6, 6, 7, 0, 4", "no_speech_prob": 0.0, "avg_logprob": -0.5},
            {"start": 120, "text": "구독료를 일단 바로 말씀드리자면", "no_speech_prob": 0.56, "avg_logprob": -0.3},
        ]
        with patch.object(ne, "_prompt_terms", return_value=set()):
            kept = ne._drop_hallucinated_segments(segs)
        self.assertEqual([seg["text"] for seg in kept],
                         ["네, 여보세요.", "기본 브라우저는 어사이드예요.\"", "1, 2, 7, 6, 6, 7, 0, 4", "구독료를 일단 바로 말씀드리자면"])

    def test_refine_tidy_puts_bare_times_back_and_drops_context_echo(self):
        clock = r"\d{1,2}:\d{2}(?::\d{2})?"
        self.assertEqual(ne._tidy_timed_reply("[15:21] 블록체인을 15:46 금융업 관련.", clock, ["15:21", "15:46"]),
                         "[15:21] 블록체인을\n[15:46] 금융업 관련.")
        before = "[15:21] 지금은 취업 준비를 같이 병행하고 있는 상태입니다."
        out = "지금은 취업 준비를 같이 병행하고 있는 상태입니다.\n\n[15:46] 금융업 관련돼서는 깊진 않다고 생각합니다."
        self.assertEqual(ne._drop_context_echo(out, before, "[15:46] 금융업 관련돼서는 깊진 않다고 생각합니다."),
                         "[15:46] 금융업 관련돼서는 깊진 않다고 생각합니다.")
