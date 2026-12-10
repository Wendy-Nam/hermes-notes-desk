import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import gemini_pdf_ocr as ocr


def _response(text, uncertain=False, finish="STOP"):
    return io.BytesIO(json.dumps({"candidates": [{
        "finishReason": finish,
        "content": {"parts": [
            {"text": "provider reasoning", "thought": True},
            {"text": json.dumps({"text": text, "uncertain": uncertain})},
        ]},
    }]}).encode())


class GeminiPdfOcrTests(unittest.TestCase):
    def test_provider_requires_opt_in_and_a_gemini_key(self):
        for config in ({}, {"GEMINI_API_KEY": "fake"}, {"NOTES_DESK_PDF_GEMINI_OCR": "1"}):
            with self.subTest(config=config), patch.object(ocr.ne, "runtime_config", return_value=config):
                self.assertIsNone(ocr.configured_pdf_ocr())

    def test_google_receives_only_one_image_and_uses_gemini_key(self):
        config = {
            "NOTES_DESK_PDF_GEMINI_OCR": "1", "GEMINI_API_KEY": "gemini-test-key",
            "NOTES_DESK_VISION_MODEL": "role-chat", "LLM_BASE_URL": "https://example.invalid/",
        }
        content = b"\x89PNG\r\n\x1a\npage"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "page.png"
            path.write_bytes(content)
            with (
                patch.object(ocr.ne, "runtime_config", return_value=config),
                patch.object(ocr.ne._DIRECT_OPENER, "open", return_value=_response("Page\n[판독 불가]")) as open_,
            ):
                self.assertEqual(ocr.configured_pdf_ocr()(path), ("Page\n[판독 불가]", True))
        request = open_.call_args.args[0]
        self.assertEqual(request.full_url, f"{ocr._ENDPOINT}/{ocr.ne.GEMINI_FLASH_LITE_MODEL}:generateContent")
        self.assertEqual(request.headers["X-goog-api-key"], "gemini-test-key")
        payload = json.loads(request.data)
        parts = payload["contents"][0]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0], {"inlineData": {
            "mimeType": "image/png", "data": base64.b64encode(content).decode("ascii"),
        }})
        self.assertEqual(payload["generationConfig"]["mediaResolution"], "MEDIA_RESOLUTION_HIGH")

    def test_explicit_gemini_vision_model_is_reused(self):
        config = {
            "NOTES_DESK_PDF_GEMINI_OCR": "1", "GEMINI_API_KEY": "fake",
            "NOTES_DESK_VISION_MODEL": "models/gemini-2.5-flash",
        }
        with (
            patch.object(ocr.ne, "runtime_config", return_value=config),
            patch.object(ocr, "_recognize", return_value=("page", False)) as recognize,
        ):
            path = Path("page.png")
            self.assertEqual(ocr.configured_pdf_ocr()(path), ("page", False))
            recognize.assert_called_once_with(path, "fake", "gemini-2.5-flash")

    def test_incomplete_or_malformed_response_is_rejected(self):
        for body in (_response("cut off", finish="MAX_TOKENS"), _response("wrong type", "false"), _response(42)):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "온전한 문자 인식 결과"):
                    ocr._transcript(json.load(body))
