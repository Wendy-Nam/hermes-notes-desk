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
from urllib.error import HTTPError

import notes_engine as engine
import pdf_export
import poster_design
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
            prompt = payload["prompt"]
            self.assertIn("Korean educational wall poster", prompt)
            self.assertIn("aligned columns", prompt)
            self.assertIn("No photorealism", prompt)
            self.assertIn("정해진 두 과정의 차이를 비교", prompt)
            data = base64.b64encode(tiny_image("JPEG")).decode()
            return io.BytesIO(json.dumps({"data": [{"b64_json": data}]}).encode())

        with (
            patch.object(engine, "llm_chat", return_value=(json.dumps({
                "template": "sequence", "briefing": "정해진 두 과정의 차이를 비교",
            }), "default")) as model,
            patch.object(engine._DIRECT_OPENER, "open", side_effect=response),
        ):
            job = engine.generate_visual_image(self.item, mode="comparison", focus="가동 원리", view_key="raw")
        self.assertIn("Exact raw selected contents", str(model.call_args))
        self.assertNotIn("Other timeline content", str(model.call_args))
        self.assertEqual(job["alt"], "가동 원리")
        self.assertEqual(job["poster_template"], "comparison")
        saved = self.directory / "images" / job["filename"]
        with Image.open(saved) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()
        self.assertIn(saved.name, engine.get_item_detail(self.item)["images"])

    def test_poster_layout_options_and_operational_fallback_keep_rendering_guidance(self):
        keys = [option["key"] for option in poster_design.template_options()]
        self.assertEqual(keys, ["auto", *poster_design.POSTER_TEMPLATES])
        for key, reply in (("concept", '{"template":"unknown","briefing":"유효한 설명"}'),
                           ("concept", "유효한 설명"),
                           ("cycle", '```json\n{"template":"cycle","briefing":"유효한 설명"}\n```')):
            with self.subTest(reply=reply):
                selected, prompt = poster_design.create_poster_prompt("auto", reply)
                self.assertEqual(selected, key)
                self.assertIn("유효한 설명", prompt)
                self.assertIn("correctly spelled Korean labels", prompt)
                self.assertIn("No photorealism", prompt)

    def test_auto_poster_is_generated_from_the_template_body_and_scoped_to_its_view(self):
        content = """## 처리 단계
입력 정규화 후 출력 검증을 진행합니다.
[[VISUAL: image | 입력과 출력 검증]]
## 추가 조건
실패한 입력은 다시 시도합니다.
"""
        planner = json.dumps({"template": "sequence", "briefing": "입력, 정규화, 출력 검증을 순서대로 그립니다."})
        with (
            patch.object(engine, "llm_chat", side_effect=[(content, "text"), (planner, "poster")]) as model,
            patch.object(engine, "_provider_image", return_value=tiny_image()) as image,
            patch.object(engine, "index_item_embeddings"),
        ):
            result = engine.generate_view(self.item, "lecture", visual="auto")
        self.assertEqual(model.call_count, 2)
        self.assertIn("입력 정규화 후 출력 검증", str(model.call_args))
        self.assertNotIn("Exact raw selected contents", str(model.call_args))
        prompt = image.call_args.args[0]
        self.assertIn("numbered strip", prompt)
        self.assertIn("출력 검증을 순서대로", prompt)
        self.assertIn("Korean educational wall poster", prompt)
        generated = result["visual"]
        self.assertEqual(generated["directory"], "images")
        self.assertTrue(generated["filename"].startswith(engine._view_visual_prefix("lecture")))
        created = self.directory / "images" / generated["filename"]
        self.assertTrue(created.is_file())
        detail = engine.get_item_detail(self.item)
        markdown = detail["views"]["lecture"]
        tail = f"./images/{generated['filename']}"
        self.assertEqual(markdown.count(tail), 1)
        self.assertLess(markdown.index(tail), markdown.index("추가 조건"))
        self.assertNotIn(tail, detail["views"]["timeline"])
        self.assertNotIn(generated["filename"], detail["images"])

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

    def test_selected_visuals_keep_original_meet_script_and_print_at_duplicate_block(self):
        script = "**같은 구절**\n\n첫 번째와 두 번째 사이\n\n**같은 구절**\n\n마지막 문장"
        refined = self.directory / "refined.md"
        refined.write_text(script, encoding="utf-8")
        engine.save_meta(self.item, {"kind": "transcript", "source_type": "google_meet", "title": "Meet"})
        plan = {"type": "tree", "title": "처리 단계", "nodes": [{"label": "입력"}, {"label": "결과", "column": 1}]}
        third_plan = {"type": "process", "title": "후속 흐름", "takeaway": "순서대로 진행",
                      "nodes": [{"label": "시작", "column": 0}, {"label": "결과", "column": 1}], "edges": [[0, 1]]}
        model_outputs = [
            (json.dumps(plan), "fixture"),
            ("Poster description", "fixture"),
            (json.dumps(third_plan), "fixture"),
        ]
        before = {"text": "같은 구절", "occurrence": 1, "side": "before"}
        after = {**before, "side": "after"}
        with (
            patch.object(engine, "llm_chat", side_effect=model_outputs),
            patch.object(engine, "_provider_image", return_value=tiny_image()),
        ):
            diagram = engine.generate_diagram(self.item, view_key="refined", anchor=before)
            image = engine.generate_visual_image(self.item, view_key="refined", anchor=after)
            third = engine.generate_diagram(self.item, diagram_type="process", view_key="refined", anchor=after)

        detail = engine.get_item_detail(self.item)
        self.assertEqual(detail["refined_text"], script)
        self.assertEqual(refined.read_text(encoding="utf-8"), script)
        self.assertEqual(detail["passage_visuals"], [job["placement"] for job in (diagram, image, third)])
        self.assertEqual(detail["diagrams"], [])
        self.assertEqual(detail["mermaid_diagrams"], [])
        self.assertEqual(detail["images"], [])
        self.assertIn("<svg", (self.directory / "diagrams" / third["filename"]).read_text(encoding="utf-8"))

        printed = {}

        def capture(path, **arguments):
            printed[path.stem.rsplit("_", 1)[-1]] = arguments["content"]
            path.write_bytes(b"%PDF-fixture")
            return 0

        with patch.object(pdf_export, "write_pdf", side_effect=capture):
            engine.export_editorial_pdf(self.item, "refined")
            engine.export_editorial_pdf(self.item, "detailed")
        rendered = printed["refined"]
        second = rendered.rindex("같은 구절")
        self.assertLess(rendered.index("첫 번째와 두 번째 사이"), rendered.index("data:image/svg+xml"))
        self.assertLess(rendered.index("data:image/svg+xml"), second)
        self.assertLess(second, rendered.index("data:image/png"))
        self.assertEqual(rendered.count("data:image/svg+xml"), 2)
        self.assertLess(rendered.index("data:image/png"), rendered.rindex("data:image/svg+xml"))
        self.assertLess(rendered.rindex("data:image/svg+xml"), rendered.index("마지막 문장"))
        self.assertEqual(rendered.count("data:image/png"), 1)
        self.assertNotIn("data:image", printed["detailed"])

    def test_selected_poster_supports_study_source_and_rejects_invalid_locations(self):
        engine.save_meta(self.item, {"kind": "study", "title": "Study"})
        anchor = {"text": "Exact raw selected contents", "occurrence": 0, "side": "after"}
        with (
            patch.object(engine, "llm_chat", return_value=("Poster description", "fixture")) as model,
            patch.object(engine, "_provider_image", return_value=tiny_image()),
        ):
            image = engine.generate_visual_image(self.item, view_key="raw", anchor=anchor)
            with self.assertRaises(ValueError):
                engine.generate_visual_image(self.item, view_key="raw", anchor={**anchor, "occurrence": -1})
            with self.assertRaises(ValueError):
                engine.generate_visual_image(self.item, view_key="../raw", anchor=anchor)
            self.assertEqual(model.call_count, 1)
        self.assertEqual(engine.get_item_detail(self.item)["passage_visuals"], [image["placement"]])
        self.assertEqual((self.directory / "raw.txt").read_text(), anchor["text"])

    def test_diagram_delete_preserves_other_view_sources_and_identical_mermaid_occurrences(self):
        svg = self.directory / "diagrams" / "view_shared.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        chart = "flowchart TD\nA --> B"
        md = f"First\n\n```mermaid\n{chart}\n```\n\nMiddle\n\n```mermaid\n{chart}\n```\n\n![Shared](./diagrams/{svg.name})\n"
        detailed = self.directory / "views" / "detailed.md"
        timeline = self.directory / "views" / "timeline.md"
        detailed.write_text(md)
        timeline.write_text(md)
        pair = {"view_key": "detailed", "kind": "inline_mermaid", "source": chart, "occurrence": 1}
        reused = {"view_key": "detailed", "kind": "inline_asset", "filename": svg.name, "occurrence": 0}
        with self.assertRaises(ValueError):
            engine.delete_diagram(self.item, {**reused, "filename": "../view_shared.svg"})
        self.assertFalse(engine.delete_diagram(self.item, {**pair, "view_key": "missing"}))
        self.assertFalse(engine.delete_diagram(self.item, {**pair, "occurrence": 2}))
        self.assertTrue(engine.delete_diagram(self.item, pair))
        self.assertTrue(engine.delete_diagram(self.item, reused))
        self.assertTrue(engine.delete_diagram(self.item, pair))
        self.assertEqual(engine.get_item_detail(self.item)["hidden_diagrams"], [pair, reused])
        self.assertEqual(timeline.read_text(), md)
        self.assertEqual(detailed.read_text(), md)
        self.assertTrue(svg.is_file())

    def test_gallery_and_selection_deletion_preserve_shared_asset_and_remove_orphans(self):
        diagrams = self.directory / "diagrams"
        gallery = diagrams / "legacy.html"
        other = diagrams / "orphan.html"
        gallery.write_text("Shared")
        other.write_text("To remove")
        (self.directory / "views" / "timeline.md").write_text(f"[Diagram](./diagrams/{gallery.name})")
        selected = "view_attachment.svg"
        engine._save_passage_visual(self.item, "detailed",
                                    {"text":"Exact detailed selected contents", "occurrence":0, "side":"after"},
                                    "diagrams", selected, "Selected", b"svg")
        placed = {"kind": "asset", "view_key": "detailed", "filename": selected}
        self.assertFalse(engine.delete_diagram(self.item, {**placed, "view_key": "timeline"}))
        self.assertTrue(engine.delete_diagram(self.item, placed))
        self.assertFalse((diagrams / selected).exists())
        self.assertEqual(engine.get_item_detail(self.item)["passage_visuals"], [])
        self.assertTrue(engine.delete_diagram(self.item, {"kind":"asset", "view_key":"detailed", "filename":gallery.name}))
        self.assertTrue(gallery.is_file())
        self.assertEqual(engine.get_item_detail(self.item)["diagrams"], [other.name])
        with patch.object(engine, "_write_note_file", side_effect=OSError("read-only state")):
            with self.assertRaises(OSError):
                engine.delete_diagram(self.item, {"kind": "asset", "filename": other.name})
        self.assertEqual(other.read_text(), "To remove")

        with (patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME=""),
              ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as listener):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{listener.server_port}/api"
                url = f"{base}/diagrams/{self.item}/{other.name}"
                with urlopen(url, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                body = json.dumps({"kind":"asset", "view_key":"refined", "filename":other.name}).encode()
                parse = Request(f"{base}/items/{self.item}/diagrams", data=body, method="DELETE",
                                headers={"Content-Type": "application/json"})
                with urlopen(parse, timeout=5) as response:
                    self.assertTrue(json.load(response)["ok"])
                with self.assertRaises(HTTPError) as error:
                    urlopen(url, timeout=5)
                self.assertEqual(error.exception.code, 404)
                self.assertFalse(other.exists())
            finally:
                listener.shutdown()

    def test_poster_deletion_preserves_other_images_markdown_and_pdf_positions(self):
        images = self.directory / "images"
        image_bytes = tiny_image()
        gallery = images / "img_standalone.png"
        shared = images / "img_shared.png"
        inline = images / f'{engine._view_visual_prefix("detailed")}inline.png'
        for path in (gallery, shared, inline):
            path.write_bytes(image_bytes)
        source = f"앞 문단\n\n![첫 번째 포스터](./images/{inline.name})\n\n선택한 구절\n\n![두 번째 포스터](./images/{inline.name})"
        detailed = self.directory / "views" / "detailed.md"
        detailed.write_text(source)
        (self.directory / "views" / "timeline.md").write_text(f"[관련 포스터](./images/{shared.name})")
        anchor = {"text": "선택한 구절", "occurrence": 0, "side": "after"}
        placed = "view_placed.png"
        for view in ("detailed", "timeline"):
            engine._save_passage_visual(self.item, view, anchor, "images", placed, "배치 포스터", image_bytes)

        inline_target = {"kind": "inline_image", "view_key": "detailed", "filename": inline.name, "occurrence": 0}
        with self.assertRaises(ValueError):
            engine.delete_diagram(self.item, inline_target)
        with self.assertRaises(ValueError):
            engine.delete_visual(self.item, {"kind": "asset", "filename": "../img_standalone.png"}, "images")
        self.assertFalse(engine.delete_visual(self.item, {**inline_target, "view_key": "deleted_view"}, "images"))
        self.assertFalse(engine.delete_visual(self.item, {**inline_target, "occurrence": 2}, "images"))
        self.assertFalse(engine.delete_visual(self.item, {"kind": "asset", "filename": inline.name}, "images"))
        self.assertTrue(engine.delete_visual(self.item, inline_target, "images"))
        self.assertTrue(engine.delete_visual(self.item, {"kind": "asset", "view_key": "detailed", "filename": placed}, "images"))
        self.assertTrue(engine.delete_visual(self.item, {"kind": "asset", "filename": shared.name}, "images"))
        self.assertTrue(shared.is_file())
        self.assertTrue((images / placed).is_file())
        self.assertEqual(detailed.read_text(), source)

        with (patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME=""),
              ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as listener):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{listener.server_port}/api"
                image_url = f"{base}/images/{self.item}/{gallery.name}"
                with urlopen(image_url, timeout=5) as response:
                    self.assertEqual(response.read(), image_bytes)
                delete_req = Request(f"{base}/items/{self.item}/images",
                                     data=json.dumps({"kind": "asset", "filename": gallery.name}).encode(),
                                     method="DELETE", headers={"Content-Type": "application/json"})
                with urlopen(delete_req, timeout=5) as response:
                    self.assertTrue(json.load(response)["ok"])
                with self.assertRaises(HTTPError) as error:
                    urlopen(image_url, timeout=5)
                self.assertEqual(error.exception.code, 404)
            finally:
                listener.shutdown()

        detail = engine.get_item_detail(self.item)
        self.assertEqual(detail["images"], [])
        self.assertEqual(detail["hidden_images"], [inline_target])
        self.assertEqual(detail["hidden_diagrams"], [])
        self.assertEqual([(record["view_key"], record["filename"]) for record in detail["passage_visuals"]],
                         [("timeline", placed)])

        def capture(path, **arguments):
            html = arguments["content"]
            self.assertEqual(html.count("data:image/png"), 1)
            self.assertIn("두 번째 포스터", html)
            self.assertNotIn("첫 번째 포스터", html)
            path.write_bytes(b"%PDF-fixture")
            return 0

        with patch.object(pdf_export, "write_pdf", side_effect=capture):
            self.assertTrue(engine.export_editorial_pdf(self.item, "detailed")["ok"])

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
                request = Request(base + f"/api/items/{self.item}/image", data=b'{"view_key":"raw"}',
                                  headers={"Content-Type": "application/json"}, method="POST")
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

    def test_poster_prompt_preserves_json_title_labels_and_topic_grounding(self):
        reply = json.dumps({
            "template": "sequence",
            "title": "스마트 청킹 RAG",
            "labels": ["원천 PDF", "스마트 청킹", "리랭킹"],
            "briefing": "4단계 파이프라인 박스를 순서대로 그립니다.",
        }, ensure_ascii=False)
        selected, prompt = poster_design.create_poster_prompt(
            "auto", reply, topic="RAG 파이프라인 고도화", focus="리랭킹 흐름",
        )
        self.assertEqual(selected, "sequence")
        self.assertIn('Headline: "스마트 청킹 RAG"', prompt)
        self.assertIn('Labels: "원천 PDF", "스마트 청킹", "리랭킹"', prompt)
        self.assertIn("Subject: RAG 파이프라인 고도화", prompt)
        self.assertIn("Focus: 리랭킹 흐름", prompt)
        self.assertIn("4단계 파이프라인 박스를 순서대로 그립니다.", prompt)

    def test_truncated_poster_json_retries_and_never_calls_image_provider_with_stub(self):
        truncated = '```json\n{"template":"sequence","briefing":"잘린 JSON'
        with self.assertRaises(ValueError):
            poster_design.create_poster_prompt("auto", truncated)

        valid = json.dumps({
            "template": "sequence",
            "title": "RAG 흐름",
            "labels": ["청킹", "리랭킹"],
            "briefing": "문서 분할부터 재정렬까지 2단계로 연결합니다.",
        }, ensure_ascii=False)
        with (
            patch.object(engine, "llm_chat", side_effect=[(truncated, "first"), (valid, "retry")]) as model,
            patch.object(engine, "_provider_image", return_value=tiny_image()) as image,
        ):
            job = engine.generate_visual_image(self.item, mode="auto", focus="청킹", view_key="detailed")
        self.assertEqual(model.call_count, 2)
        self.assertGreaterEqual(model.call_args_list[0].kwargs["max_tokens"], 2000)
        self.assertEqual(job["poster_template"], "sequence")
        self.assertIn("RAG 흐름", image.call_args.args[0])
        self.assertIn("청킹", image.call_args.args[0])

        with (
            patch.object(engine, "llm_chat", side_effect=[(truncated, "first"), (truncated, "retry")]),
            patch.object(engine, "_provider_image") as image,
            self.assertRaises(engine.VisualImageError),
        ):
            engine.generate_visual_image(self.item, mode="auto", focus="청킹", view_key="detailed")
        image.assert_not_called()

        for bad_reply in ("[]", '{"template":"concept","briefing":"   "}', "   "):
            with self.subTest(bad_reply=bad_reply), self.assertRaises(ValueError):
                poster_design.create_poster_prompt("auto", bad_reply)

    def test_mermaid_diagram_generation_is_rejected(self):
        with patch.object(engine, "llm_chat") as llm:
            with self.assertRaises(ValueError):
                engine.generate_diagram(self.item, diagram_type="mermaid", focus="흐름")
        llm.assert_not_called()

    def test_short_poster_alt_uses_planner_title_and_routes_diagram_to_deep_tier(self):
        long_focus = "연습용 자료에서 두 가지 작업 방식을 비교하고 각 방식에서 담당자가 다음 단계로 넘기는 정보와 작업 순서를 그림으로 나타낸다. " * 2
        poster_reply = json.dumps({
            "template": "comparison",
            "title": "단일 에이전트 vs 다중 에이전트",
            "labels": ["단일 에이전트", "매뉴얼 기반 위임"],
            "briefing": "왼쪽과 오른쪽을 비교해 단일 에이전트 중심 구조를 설명합니다.",
        }, ensure_ascii=False)
        self.assertEqual(poster_design.extract_poster_title(poster_reply), "단일 에이전트 vs 다중 에이전트")

        with (
            patch.object(engine, "llm_chat", return_value=(poster_reply, "fast-model")) as poster_llm,
            patch.object(engine, "_provider_image", return_value=tiny_image()),
        ):
            job = engine.generate_visual_image(self.item, mode="auto", focus=long_focus, view_key="detailed")
        self.assertEqual(poster_llm.call_args.kwargs["tier"], "fast")
        self.assertEqual(job["alt"], "단일 에이전트 vs 다중 에이전트")
        self.assertLessEqual(len(job["alt"]), 48)

        diagram_reply = json.dumps({
            "type": "delta",
            "title": "에이전트 구조 비교",
            "takeaway": "단일 에이전트가 유지보수에 유리하다",
            "before_label": "다중 연결",
            "after_label": "단일 위임",
            "nodes": [
                {"label": "조율 복잡도", "detail": "핸드오프 증가", "after": "매뉴얼 기반 위임"},
                {"label": "디버깅", "detail": "원인 추적 분산", "after": "단일 컨텍스트 확인"},
            ],
        }, ensure_ascii=False)
        (engine.item_dir(self.item) / "views" / "detailed.md").write_text(
            "## 에이전트 비교\n\n다중 에이전트보다 단일 에이전트에 매뉴얼을 주는 편이 낫다.\n",
            encoding="utf-8",
        )
        with patch.object(engine, "llm_chat", return_value=(diagram_reply, "deep-model")) as diag_llm:
            diag = engine.generate_diagram(
                self.item, diagram_type="auto", focus="두 구조 비교", view_key="detailed",
                anchor={"text": "다중 에이전트보다 단일 에이전트에 매뉴얼을 주는 편이 낫다.", "occurrence": 0, "side": "after"},
            )
        self.assertEqual(diag_llm.call_args.kwargs["tier"], "deep")
        self.assertIn("<selected_passage>", diag_llm.call_args.args[0][1]["content"])
        self.assertEqual(diag["alt"], "에이전트 구조 비교")
