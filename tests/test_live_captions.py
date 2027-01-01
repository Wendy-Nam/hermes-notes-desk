import base64
import io
import wave
from email.message import Message
from unittest import TestCase
from unittest.mock import Mock, patch

import live_captions as captions


def fixture(*, sample=b"\x00\x04", rate=16000):
    sink = io.BytesIO()
    with wave.open(sink, "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(sample * (rate // 4))
    return sink.getvalue()


def encoded(data):
    return base64.b64encode(data).decode("ascii")


class LiveCaptionTest(TestCase):
    def test_valid_short_pcm_uses_chosen_language_and_fast_groq_model(self):
        with (
            patch.object(captions.ne, "runtime_config", return_value={"GROQ_API_KEY": "dummy"}),
            patch.object(captions.transcription, "transcribe_verbose", return_value=(" 오늘 회의 ", [])) as transcribe,
        ):
            self.assertEqual(captions.caption_chunk(encoded(fixture()), "ko"), {"text": "오늘 회의"})
        opts = transcribe.call_args.kwargs
        self.assertEqual(opts["settings"]["PLAUD_LANG"], "ko")
        self.assertEqual(opts["settings"]["PLAUD_GROQ_MODEL"], captions.transcription.GROQ_FALLBACK_MODEL)
        self.assertEqual(opts["content_type"], "audio/wav")
        self.assertEqual(opts["retries"], 0)  # Real-time chunks must not build a retry backlog.
        self.assertEqual(opts["timeout"], 8)

    def test_silence_or_malformed_audio_never_reaches_stt(self):
        with patch.object(captions.transcription, "transcribe_verbose") as transcribe:
            self.assertEqual(captions.caption_chunk(encoded(fixture(sample=b"\x00\x00")), ""), {"text": ""})
            self.assertEqual(captions.caption_chunk(encoded(fixture(sample=b"\x20\x00")), ""), {"text": ""})
            for bad in (encoded(fixture(rate=8000)), encoded(fixture()[:-1]), "not base64"):
                with self.subTest(bad=bad[:30]), self.assertRaises(ValueError):
                    captions.caption_chunk(bad, "")
        transcribe.assert_not_called()

    def test_unconfigured_groq_returns_an_actionable_message(self):
        with patch.object(captions.ne, "runtime_config", return_value={}):
            with self.assertRaisesRegex(ValueError, "Groq API 키"):
                captions.caption_chunk(encoded(fixture()), "")

    def test_translate_sends_source_as_content_to_the_fast_model(self):
        with patch.object(captions.ne, "llm_chat", return_value=(" Today's meeting. ", "fast-model")) as chat:
            result = captions.translate_caption("  오늘 회의입니다. ", "en")
        self.assertEqual(result, {"text": "Today's meeting."})
        messages = chat.call_args.args[0]
        self.assertIn("English", messages[0]["content"])
        self.assertEqual(messages[1], {"role": "user", "content": "오늘 회의입니다."})
        self.assertEqual(chat.call_args.kwargs["tier"], "fast")
        self.assertFalse(chat.call_args.kwargs["allow_fallback"])

    def test_request_passes_audio_as_json_compatible_base64_to_worker(self):
        body = fixture()
        handler = Mock()
        headers = Message()
        headers["Content-Type"] = "audio/wav"
        headers["Content-Length"] = str(len(body))
        handler.headers = headers
        handler.rfile = io.BytesIO(body)
        worker = Mock(return_value={"text": "오늘 회의"})
        captions.handle_caption(handler, {"language": ["ko"]}, worker)
        worker.assert_called_once_with(captions.caption_chunk, encoded(body), "ko")
        handler.send_json.assert_called_once_with(200, {"ok": True, "text": "오늘 회의"})

    def test_invalid_translation_target_never_reaches_model(self):
        with patch.object(captions.ne, "llm_chat") as chat, self.assertRaises(ValueError):
            captions.translate_caption("오늘 회의", "xyz")
        chat.assert_not_called()
