"""Cost choices for YouTube ingestion. Every provider and subprocess is mocked; sockets are blocked."""
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import os
import doc_ingest as ingest

URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
KEYS = {"GEMINI_API_KEY": "g", "APIFY_API_TOKEN": "a"}
APIFY_ON = {"NOTES_DESK_YOUTUBE_APIFY": "1"}



class YouTubePreferenceTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"NOTES_DESK_YOUTUBE_APIFY": "0"})
        env.start()
        self.addCleanup(env.stop)
        def mock(target, name, **kw):
            return self.enterContext(patch.object(target, name, **kw))
        mock(socket.socket, "connect", side_effect=AssertionError("network"))
        mock(ingest, "urlopen", side_effect=AssertionError("network"))
        self.command = mock(ingest, "_youtube_command", return_value=["yt-dlp"])
        mock(ingest, "_youtube_proxy")
        self.captions = ""
        self.run_mock = mock(ingest.subprocess, "run", side_effect=self.fake_run)
        self.config = mock(ingest.ne, "runtime_config", return_value=dict(KEYS))
        self.gemini = mock(ingest, "_gemini_youtube", return_value=("영상", "노트", "m"))
        self.apify = mock(ingest, "_apify_transcript", return_value="[00:00] 유료")
        mock(ingest, "_youtube_oembed_title", return_value="제목")
        mock(ingest.ne, "ensure_dirs")
        mock(ingest, "_existing_youtube_item", return_value=None)
        mock(ingest, "_finalize_study_item", side_effect=lambda **kw: kw["extra"])

    def fake_run(self, args, **_):
        if "--write-subs" in args and self.captions:
            path = args[args.index("-o") + 1].replace("%(ext)s", "ko.vtt")
            with open(path, "w", encoding="utf-8") as file:
                file.write(self.captions)
        return SimpleNamespace(stdout='{"title": "제목", "duration": 1200}')

    def imported(self, flags=(), **kw):
        self.config.return_value = {**KEYS, **dict(flags)}
        kw.setdefault("templates", ("video_summary",))
        return ingest.ingest_url(URL, **kw)["method"]

    def with_captions(self):
        self.captions = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n자막\n"

    def test_token_alone_never_runs_apify(self):
        for command in (["yt-dlp"], []):
            with self.subTest(command=command):
                self.command.return_value = command
                self.assertEqual(self.imported(), "gemini_video")
                with self.assertRaisesRegex(ValueError, "공개 자막|yt-dlp"):
                    self.imported(analyze_video=False)
        self.apify.assert_not_called()

    @patch.dict(os.environ, APIFY_ON)
    def test_apify_opt_in(self):
        for command in (["yt-dlp"], []):
            with self.subTest(command=command):
                self.command.return_value = command
                self.assertEqual(self.imported(analyze_video=False), "apify_subtitles")
        self.gemini.assert_not_called()

    @patch.dict(os.environ, APIFY_ON)
    def test_caption_fallback_only_once_on_miss(self):
        self.with_captions()
        self.assertEqual(self.imported(analyze_video=False, templates=()), 'subtitles')
        self.apify.assert_not_called()
        self.captions = ''
        self.assertEqual(self.imported(analyze_video=False, templates=()), 'apify_subtitles')
        self.apify.assert_called_once()
        self.gemini.assert_not_called()

    def test_default_keeps_free_captions_first(self):
        self.with_captions()
        self.assertEqual(self.imported(), "subtitles")
        self.gemini.assert_not_called()

    def test_explicit_gemini_first(self):
        self.with_captions()
        self.assertEqual(self.imported(analyze_video=True, templates=()), "gemini_video")
        self.gemini.assert_called_once_with(URL, "g")
        self.run_mock.assert_not_called()
        self.apify.assert_not_called()

    def test_gemini_error_does_not_trigger_paid_fallback(self):
        self.gemini.side_effect = ValueError("한도")
        with self.assertRaisesRegex(ValueError, "한도"):
            self.imported(analyze_video=True)
        self.gemini.assert_called_once()
        self.apify.assert_not_called()
