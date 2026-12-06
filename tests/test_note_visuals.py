import base64
import io
import json
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from PIL import Image

import notes_engine as engine
import pdf_export
import server


def tiny_image(kind="PNG"):
    output = io.BytesIO()
    Image.new("RGB", (16, 16), "orange").save(output, format=kind)
    return output.getvalue()


class NoteVisualTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = Path(temp.name)
        app = state / "app"
        app.mkdir()
        shutil.copyfile(Path(engine.__file__).with_name("templates.yaml"), app / "templates.yaml")
        config = patch.multiple(
            engine, APP_DIR=app, STATE_DIR=state, ITEMS_DIR=state / "items", DB_PATH=state / "index.db",
            INBOX_DIR=state / "inbox", STUDY_DIR=state / "study",
        )
        config.start()
        self.addCleanup(config.stop)
        self.item = "synthetic_note"
        self.directory = engine.item_dir(self.item)
        (self.directory / "raw.txt").write_text("Exact raw selected contents", encoding="utf-8")
        (self.directory / "views" / "detailed.md").write_text("Exact detailed selected contents", encoding="utf-8")
        (self.directory / "views" / "timeline.md").write_text("Other timeline content", encoding="utf-8")
        engine.save_meta(self.item, {"kind": "transcript", "title": "Synthetic title"})
        engine.index_item(self.item)

    def test_manual_image_uses_selected_view_and_decodes_provider_base64(self):
        def response(request, **_):
            self.assertTrue(request.full_url.endswith("/images/generations"))
            payload = json.loads(request.data)
            self.assertEqual(payload["model"], engine.IMAGE_MODEL)
            data = base64.b64encode(tiny_image("JPEG")).decode()
            return io.BytesIO(json.dumps({"data": [{"b64_json": data}]}).encode())

        with (
            patch.object(engine, "llm_chat", return_value=("Illustrate the chosen passage", "default")) as model,
            patch.object(engine._DIRECT_OPENER, "open", side_effect=response),
        ):
            job = engine.generate_visual_image(self.item, focus="가동 원리", view_key="raw")
        self.assertIn("Exact raw selected contents", str(model.call_args))
        self.assertNotIn("Other timeline content", str(model.call_args))
        self.assertEqual(job["alt"], "가동 원리")
        saved = self.directory / "images" / job["filename"]
        with Image.open(saved) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()
        self.assertIn(saved.name, engine.get_item_detail(self.item)["images"])

    def test_provider_url_is_validated_before_publish(self):
        response = io.BytesIO(b'{"data":[{"url":"https://example.com/render.webp"}]}')
        with (
            patch.object(engine._DIRECT_OPENER, "open", return_value=response),
            patch.object(engine, "_download_provider_image", return_value=tiny_image("WEBP")) as download,
        ):
            actual = engine._provider_image("Synthetic prompt")
        download.assert_called_once_with("https://example.com/render.webp", engine.LLM_BASE)
        self.assertEqual(pdf_export.raster_media_type(actual), "image/png")
        with self.assertRaises(engine.VisualImageError):
            engine._validate_image_download("file:///etc/passwd", engine.LLM_BASE)
        with self.assertRaises(engine.VisualImageError):
            engine._validated_image_png(b"\x89PNG\r\n\x1a\n<html>provider error</html>")

    def test_auto_inserts_single_scoped_svg_and_embeds_it_in_pdf(self):
        numbered = """## Step one
Text before visual.
[[VISUAL: diagram | 처리 단계 비교]]
## Step two
Text after visual.
[[VISUAL: image | 이 표시는 무시]]
"""
        plan = {"type": "tree", "title": "처리 단계", "nodes": [{"label": "입력"}, {"label": "결과", "column": 1}]}
        with (
            patch.object(engine, "llm_chat", side_effect=[(numbered, "text"), (json.dumps(plan), "diagram")]),
            patch.object(engine, "index_item_embeddings"),
        ):
            job = engine.generate_view(self.item, "lecture")
        artifact = job["visual"]
        markdown = engine.get_item_detail(self.item)["views"]["lecture"]
        self.assertEqual(artifact["kind"], "diagram")
        self.assertIn(f"![처리 단계](./diagrams/{artifact['filename']})", markdown)
        self.assertLess(markdown.find("처리 단계"), markdown.find("Step two"))
        self.assertNotIn("[[VISUAL:", markdown)
        self.assertNotIn(artifact["filename"], engine.get_item_detail(self.item)["diagrams"])
        (self.directory / "images" / "manual.png").write_bytes(tiny_image())

        def capture(path, **arguments):
            html = arguments["content"]
            self.assertEqual(html.count("data:image/svg+xml"), 1)
            self.assertEqual(html.count("data:image/png"), 1)
            self.assertLess(html.index("data:image/svg+xml"), html.index("Step two"))
            path.write_bytes(b"%PDF-fixture")
            return 0

        with patch.object(pdf_export, "write_pdf", side_effect=capture):
            self.assertTrue(engine.export_editorial_pdf(self.item, "lecture")["ok"])

    def test_unsuitable_or_failed_visual_does_not_discard_note(self):
        with (
            patch.object(engine, "llm_chat", return_value=("## Text only", "fixture")),
            patch.object(engine, "generate_visual_image") as image,
            patch.object(engine, "index_item_embeddings"),
        ):
            result = engine.generate_view(self.item, "lecture")
        image.assert_not_called()
        self.assertNotIn("visual", result)
        text = "## Keep body\n[[VISUAL: image | Feature illustration]]\nOrdinary article text."
        with (
            patch.object(engine, "llm_chat", return_value=(text, "fixture")),
            patch.object(engine, "generate_visual_image", side_effect=engine.VisualImageError("이미지 응답이 비어 있습니다.")) as image,
            patch.object(engine, "index_item_embeddings"),
        ):
            result = engine.generate_view(self.item, "lecture", visual="image")
            self.assertIn("이미지 응답이 비어 있습니다", result["visual_warning"])
            self.assertEqual(image.call_count, 1)
            self.assertIn("Keep body", engine.get_item_detail(self.item)["views"]["lecture"])
            self.assertNotIn("[[VISUAL", engine.get_item_detail(self.item)["views"]["lecture"])
            result = engine.generate_view(self.item, "lecture", visual="none")
            self.assertNotIn("visual_warning", result)
            self.assertEqual(image.call_count, 1)

    def test_http_job_reports_failed_image_and_no_false_success(self):
        with (
            patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME=""),
            patch.object(engine, "_provider_image", side_effect=engine.VisualImageError("제공자 응답에 이미지가 없습니다.")),
            patch.object(engine, "llm_chat", return_value=("Generate fixture image", "fixture")),
            ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as listener,
        ):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{listener.server_port}"
                request = Request(base + f"/api/items/{self.item}/image", data=b'{"view_key":"raw"}', method="POST")
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 202)
                    job = json.load(response)["job_id"]
                for _ in range(100):
                    with urlopen(base + f"/api/jobs/{job}", timeout=5) as response:
                        state = json.load(response)["job"]
                    if state["status"] != "running":
                        break
                    time.sleep(0.01)
                self.assertEqual(state["status"], "error")
                self.assertIn("이미지가 없습니다", state["error"])
                self.assertEqual(engine.get_item_detail(self.item)["images"], [])
            finally:
                listener.shutdown()
