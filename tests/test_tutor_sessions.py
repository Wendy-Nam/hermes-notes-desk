import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import notes_engine as engine
import server
from tutor_sessions import TutorSessionError, TutorSessions


class TutorApiTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        paths = patch.multiple(
            engine, STATE_DIR=self.directory, ITEMS_DIR=self.directory / "items",
            DB_PATH=self.directory / "index.db", INBOX_DIR=self.directory / "inbox", STUDY_DIR=self.directory / "study",
        )
        paths.start()
        self.addCleanup(paths.stop)
        self.note_id = "tutor-fixture"
        self.note = engine.item_dir(self.note_id)
        (self.note / "refined.md").write_text("[00:45] 회의에서 실제로 나온 구간입니다.", encoding="utf-8")
        (self.note / "views/custom_handout.md").write_text("## 선택한 보기\n\n선택된 도구를 먼저 확인한다.", encoding="utf-8")
        engine.save_meta(self.note_id, {"title": "사용자 노트", "kind": "transcript", "category": "meeting"})
        engine.index_item(self.note_id)

        auth = patch.multiple(server, ALLOW_LOCALHOST=True, ALLOWED_LOGINS_FILE=self.directory / "optional-login-file")
        auth.start()
        self.addCleanup(auth.stop)
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.httpd.shutdown)
        default_backend = patch.dict(os.environ, {"NOTES_DESK_TUTOR_BACKEND": "model"})
        default_backend.start()
        self.addCleanup(default_backend.stop)

    def request(self, method, suffix="", payload=None, user="one@example.test", json_content=True, *,
                endpoint="/api/tutor/sessions", request_headers=None):
        with closing(HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=6)) as client:
            headers = {} if user is None else {"Tailscale-User-Login": user}
            if payload is not None:
                headers["Content-Type"] = "application/json" if json_content else "text/plain"
                if not json_content:
                    headers["Sec-Fetch-Site"] = "same-origin"
                payload = json.dumps(payload)
            headers.update(request_headers or {})
            client.request(method, endpoint + suffix, payload, headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())

    def test_identity_questions_use_the_authenticated_setting_without_remote_answers(self):
        owner = "one@example.test"
        other = "two@example.test"
        session_id = self.create("all")
        status, session = self.request("POST", user=other, payload={"scope": "all"})
        self.assertEqual(status, 201)
        other_session = session["session"]["id"]
        request = {"question": "너는 연습튜터니 아님 AI 튜터니 지금", "request_id": "identity"}
        config = {"NOTES_DESK_TUTOR_BACKEND": "hermes", "NOTES_DESK_HERMES_TUTOR_LOGIN": owner}
        with (
            patch.dict(os.environ, config),
            patch.object(engine, "hermes_tutor_profile", return_value={"available": True, "name": "연습튜터"}) as profile,
            patch.object(engine, "rag_ask", return_value={"ok": True, "answer": "일반 문서 근거", "citations": []}) as search,
        ):
            self.assertEqual(self.request("POST", f"/{session_id}/messages", request, user=other)[0], 404)
            profile.assert_not_called()
            status, selected = self.request("POST", f"/{session_id}/messages", request, user=owner)
            self.assertEqual(status, 200)
            self.assertIn("연습튜터", selected["messages"][-1]["content"])
            self.assertEqual(selected["messages"][-1]["citations"], [])
            profile.assert_called_once_with(check_connection=False)
            stored = self.request("GET", f"/{session_id}", user=owner)[1]
            self.assertEqual(stored["messages"], selected["messages"])
            self.assertEqual(self.request("POST", f"/{session_id}/messages", request, user=owner)[0], 200)
            profile.assert_called_once()
            status, regular = self.request("POST", f"/{other_session}/messages", request, user=other)
            self.assertEqual(status, 200)
            self.assertIn("일반 모델 API", regular["messages"][-1]["content"])
            self.assertNotIn("연습튜터", regular["messages"][-1]["content"])
            search.assert_not_called()
            for i, question in enumerate(("AI 튜터", "노트에서 AI 튜터 개선점을 찾아줘")):
                self.assertEqual(self.request("POST", f"/{other_session}/messages",
                                              {"question": question, "request_id": f"normal-{i}"}, user=other)[0], 200)
            self.assertEqual(search.call_count, 2)

    def test_account_backend_preference_and_private_name(self):
        endpoint = "/api/settings/tutor"
        config = {"NOTES_DESK_TUTOR_BACKEND": "model", "NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}
        with patch.dict(os.environ, config), patch.object(engine, "hermes_tutor_profile",
                return_value={"available": True, "name": "수리"}), patch("hermes_tutor.answer", return_value="근거 답변"):
            status, current = self.request("GET", endpoint=endpoint)
            self.assertEqual((status, current["display_name"]), (200, "AI 튜터"))
            status, saved = self.request("POST", payload={"backend": "hermes"}, endpoint=endpoint)
            self.assertEqual((status, saved["display_name"]), (200, "수리"))
            self.assertEqual(self.request("GET", endpoint=endpoint)[1]["backend"], "hermes")
            status, other = self.request("GET", endpoint=endpoint, user="two@example.test")
            self.assertEqual((status, other["backend"], other["hermes_available"], other["hermes_name"]),
                             (200, "model", False, "Hermes"))
            self.assertEqual(self.request("POST", payload={"backend": "hermes"}, endpoint=endpoint,
                                          user="two@example.test")[0], 403)
            chat = self.create()
            status, _ = self.request("POST", "/" + chat + "/messages",
                                     {"question": "질문", "request_id": "test-mode-switch"})
            self.assertEqual(status, 200)
            self.assertEqual(self.request("POST", payload={"backend": "model"}, endpoint=endpoint)[1]["display_name"], "AI 튜터")
            self.assertEqual(len(self.request("GET", "/" + chat)[1]["messages"]), 2)

    def test_workspace_persona_is_admin_only_revisioned_and_resets_to_local_yaml(self):
        endpoint = "/api/settings/tutor/persona"
        profile_endpoint = "/api/settings/tutor"
        yaml_text = 'tutor_name: 기존 튜터\ntone_rules: 차분한 존댓말을 쓴다.\n'
        local_persona = self.directory / "persona.local.yaml"
        local_persona.write_text(yaml_text, encoding="utf-8")
        config = {
            "NOTES_DESK_CONFIG_DIR": str(self.directory),
            "NOTES_DESK_SETTINGS_ADMIN_LOGIN": "one@example.test",
            "NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test",
        }
        with patch.dict(os.environ, config):
            status, original = self.request("GET", endpoint=endpoint)
            self.assertEqual((status, original["revision"], original["customized"]), (200, 0, False))
            self.assertEqual(original["values"]["tutor_name"], "기존 튜터")
            values = {**original["values"], "tutor_name": "새 튜터", "tone_rules": "친근한 반말을 쓴다."}
            draft = {"revision": 0, "values": values}
            self.assertEqual(self.request("GET", endpoint=endpoint, user="two@example.test")[0], 403)
            self.assertEqual(self.request("PUT", endpoint=endpoint, user="two@example.test", payload=draft)[0], 403)
            self.assertEqual(self.request("PUT", endpoint=endpoint, payload=draft,
                                         request_headers={"Origin": "https://wrong.example.test"})[0], 403)
            status, saved = self.request("PUT", endpoint=endpoint, payload=draft)
            self.assertEqual((status, saved["revision"], saved["customized"]), (200, 1, True))
            self.assertEqual((self.directory / "tutor-persona.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.request("PUT", endpoint=endpoint, payload=draft)[0], 409)
            self.assertEqual(self.request("GET", endpoint=profile_endpoint,
                                          user="two@example.test")[1]["display_name"], "새 튜터")
            with patch.object(engine, "hermes_tutor_profile", return_value={"available": True, "name": "별도 Hermes"}):
                status, profile = self.request("POST", endpoint=profile_endpoint, payload={"backend": "hermes"})
                self.assertEqual((status, profile["display_name"]), (200, "별도 Hermes"))
            self.assertEqual(engine.load_persona()["tutor_name"], "기존 튜터")
            self.assertEqual(engine.load_tutor_persona()["tone_rules"], "친근한 반말을 쓴다.")
            status, reset = self.request("PUT", endpoint=endpoint, payload={"revision": 1, "reset": True})
            self.assertEqual((status, reset["revision"], reset["customized"]), (200, 2, False))
            self.assertEqual(reset["values"], original["values"])
            self.assertEqual(local_persona.read_text(encoding="utf-8"), yaml_text)

    def test_account_mode_keeps_workspace_backend_inheritance(self):
        path = "/api/settings/tutor"
        config = {"NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}
        with patch.dict(os.environ, config), patch.object(engine, "hermes_tutor_profile",
                return_value={"available": True, "name": "테스트 Hermes"}):
            status, profile = self.request("POST", endpoint=path, payload={"default_mode": "free"})
            self.assertEqual((status, profile["backend_preference"], profile["backend"]), (200, "inherit", "model"))
            with patch.dict(os.environ, {"NOTES_DESK_TUTOR_BACKEND": "hermes"}):
                self.assertEqual(self.request("GET", endpoint=path)[1]["backend"], "hermes")
                self.assertEqual(self.request("GET", endpoint=path, user="two@example.test")[1]["backend"], "model")
                self.assertEqual(self.request("POST", endpoint=path, payload={"backend": "model"})[1]["backend"], "model")
                _, inherited = self.request("POST", endpoint=path, payload={"backend": "inherit"})
                self.assertEqual((inherited["backend_preference"], inherited["backend"], inherited["default_mode"]),
                                 ("inherit", "hermes", "free"))

    def test_model_tutor_uses_persona_in_note_and_global_prompts(self):
        persona = {"tutor_name": "나무 튜터", "learner_role": "연습생", "work_context": "과제",
                   "tone_rules": "친근한 반말을 쓴다."}
        hit = {"item_id": self.note_id, "title": "자료", "recorded_at": "", "category": "meeting",
               "text": "검색 근거", "section_hint": "구간", "vec_score": 0.5, "match_type": "fixture"}
        with (patch.object(engine, "load_tutor_persona", return_value=persona),
              patch.object(engine, "rag_search", return_value=[hit]),
              patch.object(engine, "llm_chat", return_value=("검색 답변", "fixture")) as model):
            engine.ask_tutor(self.note_id, "이 부분을 설명해 줘")
            engine.rag_ask("이 부분을 설명해 줘")
        self.assertEqual(model.call_count, 2)
        for call in model.call_args_list:
            system = call.args[0][0]["content"]
            self.assertIn("나무 튜터", system)
            self.assertIn("친근한 반말을 쓴다.", system)

    def test_manual_save_commits_before_background_embedding_finishes(self):
        endpoint = f"/api/items/{self.note_id}/view"
        path = self.note / "views" / "custom_handout.md"
        edited = "## 보기\n\n수정한 본문은 임베딩이 끝나기 전에 검색할 수 있습니다."
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        retry = engine.retry_note_embeddings

        def background(item_id):
            try:
                return retry(item_id)
            finally:
                finished.set()

        def embed(texts, **_):
            started.set()
            if not release.wait(timeout=10):
                raise TimeoutError()
            return [[1.0, 0.0] for _ in texts], "fixture"

        with patch.object(engine, "embed_texts", side_effect=embed), patch.object(
            engine, "retry_note_embeddings", side_effect=background,
        ):
            try:
                status, result = self.request("PUT", endpoint=endpoint, payload={
                    "view_key": "custom_handout", "content": edited,
                })
                self.assertEqual(status, 200, result)
                self.assertTrue(started.wait(timeout=3))
                self.assertFalse(finished.is_set())
                self.assertEqual(path.read_text(), edited + "\n")
                with closing(engine.get_db()) as conn:
                    self.assertIsNotNone(engine._rag_generation(conn, self.note_id))
                    self.assertIn(edited, conn.execute(
                        "SELECT views_text FROM items_fts WHERE id = ?", (self.note_id,),
                    ).fetchone()["views_text"])
            finally:
                release.set()
                self.assertTrue(finished.wait(timeout=3))
        with closing(engine.get_db()) as conn:
            self.assertIsNone(engine._rag_generation(conn, self.note_id))

    def test_note_edit_preview_and_atomic_apply_are_scoped_to_selected_occurrence(self):
        path = self.note / "views" / "custom_handout.md"
        original = "## 선택한 보기\n\n선택된 도구.\n\n다시 선택된 도구.\n"
        path.write_text(original, encoding="utf-8")
        start = f"/api/items/{self.note_id}/edit-proposals"
        draft = json.dumps({"summary": "한 구절 수정", "edits": [{"before": "선택된 도구", "after": "검증된 도구", "occurrence": 0}]})
        with patch.object(engine, "llm_chat", return_value=(draft, "fixture")) as model:
            status, result = self.request("POST", endpoint=start, payload={
                "view_key": "custom_handout", "instruction": "둘째 구절만 수정해", "selection": "선택된 도구",
                "selection_occurrence": 1, "expected_text": original,
            })
        self.assertEqual(status, 200, result)
        self.assertEqual(path.read_text(), original)
        self.assertIn('"target": "선택된 도구"', model.call_args.args[0][1]["content"])
        self.assertEqual(result["edits"][0]["start"], original.rindex("선택된 도구"))
        apply_body = {name: result[name] for name in ("view_key", "base_hash", "edits")}
        with patch.object(engine, "index_item_embeddings"):
            status, _ = self.request("POST", "/apply", apply_body, endpoint=start)
        self.assertEqual(status, 200)
        self.assertEqual(path.read_text(), "## 선택한 보기\n\n선택된 도구.\n\n다시 검증된 도구.\n")
        self.assertEqual(self.request("POST", "/apply", apply_body, endpoint=start)[0], 409)
        self.assertFalse((self.note / "qa.json").exists())
        undo = self.note / ".undo" / "custom_handout.json"
        self.assertEqual(undo.stat().st_mode & 0o777, 0o600)
        with patch.object(engine, "index_item_embeddings"):
            status, _ = self.request("POST", "/undo", {"view_key": "custom_handout"}, endpoint=start)
            self.assertEqual(status, 200)
            self.assertEqual(path.read_text(), original)
            self.assertEqual(self.request("POST", "/undo", {"view_key": "custom_handout"}, endpoint=start)[0], 404)

    def test_note_edit_undo_refuses_after_a_later_change(self):
        path = self.note / "views" / "custom_handout.md"
        path.write_text("## 보기\n\n첫 문장.\n", encoding="utf-8")
        start = f"/api/items/{self.note_id}/edit-proposals"
        draft = json.dumps({"edits": [{"first_line": 3, "last_line": 3, "after": "고친 문장."}]})
        with patch.object(engine, "llm_chat", return_value=(draft, "fixture")):
            _, result = self.request("POST", endpoint=start, payload={"view_key": "custom_handout", "instruction": "고쳐"})
        with patch.object(engine, "index_item_embeddings"):
            self.assertEqual(self.request("POST", "/apply", {k: result[k] for k in ("view_key", "base_hash", "edits")}, endpoint=start)[0], 200)
            engine.save_view_edit(self.note_id, "custom_handout", "## 보기\n\n직접 쓴 문장.\n")
            status, body = self.request("POST", "/undo", {"view_key": "custom_handout"}, endpoint=start)
        self.assertEqual(status, 409, body)
        self.assertIn("직접 쓴 문장", path.read_text())

    def test_line_edit_drops_echoed_line_numbers(self):
        path = self.note / "views" / "custom_handout.md"
        path.write_text("## 보기\n\n첫 문장.\n둘째 문장.\n", encoding="utf-8")
        draft = json.dumps({"edits": [{"first_line": 3, "last_line": 4, "after": "3: 고친 첫 문장.\n4: 고친 둘째 문장."}]})
        with patch.object(engine, "llm_chat", return_value=(draft, "fixture")):
            _, result = self.request("POST", endpoint=f"/api/items/{self.note_id}/edit-proposals",
                                     payload={"view_key": "custom_handout", "instruction": "고쳐"})
        self.assertEqual(result["edits"][0]["after"], "고친 첫 문장.\n고친 둘째 문장.\n")

    def test_line_edit_retries_when_it_misses_the_named_timestamp(self):
        path = self.note / "views" / "custom_handout.md"
        path.write_text("## 보기\n\n[05:30] 첫 문단.\n\n[06:30] 둘째 문단.\n", encoding="utf-8")
        wrong = json.dumps({"edits": [{"first_line": 5, "last_line": 5, "after": "[06:30] 고친 둘째."}]})
        right = json.dumps({"edits": [{"first_line": 3, "last_line": 3, "after": "[05:30] 고친 첫 문단."}]})
        with patch.object(engine, "llm_chat", side_effect=[(wrong, "f"), (right, "f")]) as model:
            _, result = self.request("POST", endpoint=f"/api/items/{self.note_id}/edit-proposals",
                                     payload={"view_key": "custom_handout", "instruction": "[05:30] 문단 다듬어"})
        self.assertEqual(model.call_count, 2)
        self.assertIn('"referenced_lines": [3]', model.call_args_list[0].args[0][1]["content"])
        self.assertEqual(result["edits"][0]["after"], "[05:30] 고친 첫 문단.\n")

    def test_selected_heading_receives_replacement_without_echoing_original(self):
        path = self.note / "views/custom_handout.md"
        heading = "### 전체 구조도"
        original = f"## 첫 수업\n\n{heading}\n\n개요 문단.\n"
        replacement = f"{heading}\n\n```mermaid\nflowchart TD\n    A --> B\n```"
        path.write_text(original)
        endpoint = f"/api/items/{self.note_id}/edit-proposals"
        with patch.object(engine, "llm_chat", return_value=(json.dumps({"replacement": replacement}), "fixture")), patch.object(engine, "index_item_embeddings"):
            status, draft = self.request("POST", endpoint=endpoint, payload={
                "view_key": "custom_handout", "instruction": "제목 아래 흐름도를 만들어 줘", "selection": heading,
            })
            self.assertEqual(status, 200, draft)
            self.assertEqual(path.read_text(), original)
            apply = {key: draft[key] for key in ("view_key", "base_hash", "edits")}
            self.assertEqual(self.request("POST", "/apply", apply, endpoint=endpoint)[0], 200)
        self.assertEqual(path.read_text(), original.replace(heading, replacement))

    def test_whole_note_range_keeps_duplicate_and_markdown_line_endings(self):
        path = self.note / "views/custom_handout.md"
        original = "개요  \r\n반복\r\n반복\r\n"
        path.write_bytes(original.encode())
        endpoint = f"/api/items/{self.note_id}/edit-proposals"
        response = json.dumps({"edits": [{"first_line": 3, "last_line": 3, "after": "새 결론"}]})
        with patch.object(engine, "llm_chat", return_value=(response, "fixture")) as model, patch.object(engine, "index_item_embeddings"):
            status, draft = self.request("POST", endpoint=endpoint, payload={"view_key": "custom_handout", "instruction": "마지막 줄 교정"})
            self.assertEqual(status, 200, draft)
            self.assertEqual(json.loads(model.call_args.args[0][1]["content"])["numbered_lines"][0], "1: 개요  ")
            apply = {k: draft[k] for k in ("view_key", "base_hash", "edits")}
            self.assertEqual(self.request("POST", "/apply", apply, endpoint=endpoint)[0], 200)
        self.assertEqual(path.read_bytes(), "개요  \r\n반복\r\n새 결론\r\n".encode())

    def test_note_edit_retries_unmatched_quote_and_applies_original_source_offsets(self):
        path = self.note / "views" / "custom_handout.md"
        original = "## 참고\n\n선택된\n도구.\n\n다른 문단.\n"
        path.write_text(original, encoding="utf-8")
        responses = [
            (json.dumps({"edits": [{"before": "원문에 없는 말", "after": "누락"}]}), "fixture"),
            (json.dumps({"edits": [{"before": "선택된 도구", "after": "검증된 도구"}]}), "fixture"),
        ]
        start = f"/api/items/{self.note_id}/edit-proposals"
        body = {"view_key": "custom_handout", "instruction": "선택된 용어 교정", "selection": "선택된 도구."}
        with patch.object(engine, "llm_chat", side_effect=responses) as model:
            status, result = self.request("POST", endpoint=start, payload=body)
        self.assertEqual(status, 200, result)
        self.assertEqual(model.call_count, 2)
        payload = json.loads(model.call_args.args[0][1]["content"])
        self.assertEqual(payload["target"], "선택된\n도구.")
        self.assertEqual(result["edits"][0]["before"], "선택된\n도구")
        self.assertEqual(path.read_text(), original)
        with patch.object(engine, "index_item_embeddings"):
            apply_body = {name: result[name] for name in ("view_key", "base_hash", "edits")}
            self.assertEqual(self.request("POST", "/apply", apply_body, endpoint=start)[0], 200)
        self.assertEqual(path.read_text(), "## 참고\n\n검증된 도구.\n\n다른 문단.\n")

    def test_note_edit_does_not_guess_between_whitespace_variants(self):
        path = self.note / "views" / "custom_handout.md"
        original = "선택된\n도구와 선택된  도구.\n"
        path.write_text(original, encoding="utf-8")
        proposal = json.dumps({"edits": [{"before": "선택된 도구", "after": "검증된 도구", "occurrence": 0}]})
        endpoint = f"/api/items/{self.note_id}/edit-proposals"
        with patch.object(engine, "llm_chat", return_value=(proposal, "fixture")) as model:
            status, _ = self.request("POST", endpoint=endpoint, payload={
                "view_key": "custom_handout", "instruction": "본문 교정",
            })
        self.assertEqual(status, 409)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(path.read_text(), original)

    def test_note_edit_preview_returns_validation_errors_and_manual_save_invalidates_draft(self):
        path = self.note / "views" / "custom_handout.md"
        original = path.read_text()
        start = f"/api/items/{self.note_id}/edit-proposals"
        body = {"view_key": "custom_handout", "instruction": "고쳐줘"}
        self.assertEqual(self.request("POST", endpoint=start, payload={**body, "expected_text": "이미 이전 버전"})[0], 409)
        self.assertEqual(self.request("POST", endpoint=start, payload={**body, "view_key": "raw"})[0], 403)
        body_mock = json.dumps({"edits": [{"before": "선택된 도구", "after": "변경된 도구"}]})
        with patch.object(engine, "llm_chat", return_value=(body_mock, "fixture")), patch.object(engine, "index_item_embeddings"):
            status, result = self.request("POST", endpoint=start, payload=body)
            self.assertEqual(status, 200)
            self.assertTrue(engine.save_view_edit(self.note_id, "custom_handout", original + "\n\n동시에 수정한 노트.\n")["ok"])
            apply_body = {name: result[name] for name in ("view_key", "base_hash", "edits")}
            self.assertEqual(self.request("POST", "/apply", apply_body, endpoint=start)[0], 409)
        self.assertIn("동시에 수정한 노트", path.read_text())
        path.write_text("a" * (engine._EDIT_CONTEXT_MAX + 1))
        with patch.object(engine, "llm_chat") as model:
            self.assertEqual(self.request("POST", endpoint=start, payload=body)[0], 413)
            model.assert_not_called()

    def test_note_edit_changes_study_text_and_refined_script_while_protecting_meet_and_original_audio(self):
        original_raw = "직접 수정할 자료의 내용."
        study_path = self.note / "raw.txt"
        study_path.write_text(original_raw)
        engine.STUDY_DIR.mkdir(exist_ok=True)
        archive = engine.STUDY_DIR / "source.md"
        archive.write_text("---\ntitle: Source\n---\n\n" + original_raw + "\n\n## 📌 Q&A\n원래 질문과 답변")
        native_source = self.directory / "source.pdf"
        native_source.write_bytes(b"%PDF fixture binary")
        engine.save_meta(self.note_id, {"title": "자료", "kind": "study", "md_path": str(archive), "source_ref": str(native_source)})
        engine.index_item(self.note_id)
        start = f"/api/items/{self.note_id}/edit-proposals"
        mock = json.dumps({"edits": [{"before": "자료의 내용", "after": "자료의 정리된 내용"}]})
        with patch.object(engine, "llm_chat", return_value=(mock, "fixture")), patch.object(engine, "index_item_embeddings"):
            status, draft = self.request("POST", endpoint=start, payload={"view_key": "raw", "instruction": "원본 문장 수정"})
            self.assertEqual(status, 200)
            edit = {name: draft[name] for name in ("view_key", "base_hash", "edits")}
            self.assertEqual(self.request("POST", "/apply", edit, endpoint=start)[0], 200)
        self.assertIn("자료의 정리된 내용", study_path.read_text())
        self.assertIn("자료의 정리된 내용", archive.read_text())
        self.assertIn("원래 질문과 답변", archive.read_text())
        self.assertEqual(native_source.read_bytes(), b"%PDF fixture binary")

        engine.save_meta(self.note_id, {"title": "녹음", "kind": "transcript"})
        engine.index_item(self.note_id)
        refined = self.note / "refined.md"
        dialogue = refined.read_text()
        mock = json.dumps({"edits": [{"before": "실제로 나온", "after": "실제로 녹음된"}]})
        env = {"NOTES_DESK_TUTOR_BACKEND": "hermes", "NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}
        with (
            patch.dict(os.environ, env),
            patch("hermes_tutor.answer", return_value=mock) as hermes,
            patch.object(engine, "index_item_embeddings"),
        ):
            status, draft = self.request("POST", endpoint=start, payload={"view_key": "refined", "instruction": "스크립트 교정"})
            self.assertEqual(status, 200)
            self.assertEqual(refined.read_text(), dialogue)
            self.assertNotIn("account_scope", hermes.call_args.kwargs)
            self.assertEqual(self.request("POST", "/apply",
                                          {name: draft[name] for name in ("view_key", "base_hash", "edits")},
                                          endpoint=start)[0], 200)
        self.assertIn("실제로 녹음된", refined.read_text())
        engine.save_meta(self.note_id, {"title": "Meet", "kind": "transcript", "source_type": "google_meet"})
        engine.index_item(self.note_id)
        # Meet transcripts and highlights are editable; only the Google-managed raw script stays locked.
        self.assertEqual(self.request("POST", endpoint=start, payload={"view_key": "raw", "instruction": "원문 변경"})[0], 403)

    def test_note_edit_does_not_allow_generated_visuals_to_disappear(self):
        path = self.note / "views" / "custom_handout.md"
        visual = "![포스터](./images/view_fixture.png)"
        original = f"## 보존할 노트\n\n{visual}\n\n끝."
        path.write_text(original, encoding="utf-8")
        start = f"/api/items/{self.note_id}/edit-proposals"
        model = json.dumps({"edits": [{"before": visual, "after": ""}]})
        with patch.object(engine, "llm_chat", return_value=(model, "fixture")):
            status, _ = self.request("POST", endpoint=start, payload={"view_key": "custom_handout", "instruction": "그림을 지워줘"})
        self.assertEqual(status, 409)
        self.assertEqual(path.read_text(), original)

    def test_recording_regeneration_does_not_overwrite_committed_edit(self):
        path = self.note / "refined.md"
        (self.note / "raw.txt").write_text("녹음된 원문")
        running = threading.Event()
        resume = threading.Event()
        blocked = []

        def refine(*_args, **_kwargs):
            running.set()
            self.assertTrue(resume.wait(timeout=4))
            return "이전에 시작한 재생성 결과"

        def regenerate():
            try:
                engine.re_refine_item(self.note_id)
            except ValueError as error:
                blocked.append(str(error))

        draft = json.dumps({"edits": [{"before": "실제로 나온", "after": "회의에서 확인한"}]})
        with (
            patch.object(engine, "refine_transcript_text", side_effect=refine),
            patch.object(engine, "llm_chat", return_value=(draft, "fixture")),
            patch.object(engine, "index_item_embeddings"),
        ):
            thread = threading.Thread(target=regenerate)
            thread.start()
            try:
                self.assertTrue(running.wait(timeout=4))
                start = f"/api/items/{self.note_id}/edit-proposals"
                status, result = self.request("POST", endpoint=start, payload={"view_key": "refined", "instruction": "표현 교정"})
                self.assertEqual(status, 200)
                self.assertEqual(self.request("POST", "/apply", {key: result[key] for key in ("base_hash", "edits", "view_key")},
                                              endpoint=start)[0], 200)
            finally:
                resume.set()
                thread.join(timeout=4)
        self.assertEqual(len(blocked), 1)
        self.assertIn("회의에서 확인한", path.read_text())

    def create(self, scope="note"):
        params = {"scope": scope}
        if scope == "note":
            params.update(item_id=self.note_id, view_key="custom_handout", quote="선택된 도구", client_session_id="create-note")
        status, response = self.request("POST", payload=params)
        self.assertEqual(status, 201)
        return response["session"]["id"]

    def test_selected_note_durable_idempotent_and_private(self):
        session_id = self.create()
        self.assertEqual(self.create(), session_id)
        path = f"/{session_id}"
        first = {"question": "첫 질문", "request_id": "turn-1"}
        second = {"question": "이전 답을 바탕으로 이어서 설명해 줘", "request_id": "turn-2", "quote": "다른 선택"}
        with patch.object(engine, "llm_chat", side_effect=[("첫 답변 [1]", "fixture"), ("두 번째 답변", "fixture")]) as model:
            status, response = self.request("POST", path + "/messages", first)
            self.assertEqual(status, 200)
            self.assertEqual(response["session"]["title"], "첫 질문")
            self.assertEqual(response["session"]["note_title"], "사용자 노트")
            self.assertEqual(response["session"]["quote"], "선택된 도구")
            self.assertEqual(response["messages"][0]["quote"], "선택된 도구")
            self.assertEqual(response["messages"][1]["citations"][0]["view_key"], "custom_handout")
            self.assertEqual(self.request("POST", path + "/messages", first), (200, response))
            self.assertEqual(self.request("POST", path + "/messages", {**first, "question": "다른 질문"})[0], 409)
            self.assertEqual(self.request("POST", path + "/messages", second)[0], 200)
            messages = model.call_args.args[0]
            self.assertIn("첫 답변 [1]", [entry["content"] for entry in messages])
            self.assertIn("선택한 보기", messages[1]["content"])
            self.assertIn("다른 선택", messages[-1]["content"])
            self.assertEqual(model.call_count, 2)

        status, reopened = self.request("GET", path, user="ONE@example.test")
        self.assertEqual(status, 200)
        self.assertEqual([message["role"] for message in reopened["messages"]], ["user", "assistant", "user", "assistant"])
        self.assertEqual(self.request("GET", path, user="two@example.test")[0], 404)
        self.assertEqual(self.request("POST", path + "/messages", first, user="two@example.test")[0], 404)
        self.assertEqual(self.request("GET", path, user=None)[0], 404)
        self.assertEqual(self.request("GET", user="two@example.test")[1]["sessions"], [])
        self.assertFalse((self.note / "qa.json").exists())
        private = self.directory / "private-tutor"
        self.assertEqual(private.stat().st_mode & 0o777, 0o700)
        self.assertEqual((private / "sessions.db").stat().st_mode & 0o777, 0o600)

        engine.delete_item(self.note_id)
        self.assertFalse(self.request("GET", path)[1]["session"]["note_available"])
        self.assertEqual(self.request("POST", path + "/messages", {"question": "새 질문", "request_id": "turn-3"})[0], 404)
        self.assertEqual(len(self.request("GET", path)[1]["messages"]), 4)

    def test_delete_removes_only_owned_session_and_its_turns(self):
        session_id = self.create()
        path = f"/{session_id}"
        status, search = self.request("POST", payload={"kind": "search"})
        self.assertEqual(status, 201)
        search_id = search["session"]["id"]
        with patch.object(engine, "llm_chat", return_value=("시험 답변", "fixture")), \
             patch.object(engine, "rag_search", return_value=[]):
            self.assertEqual(self.request("POST", path + "/messages", {
                "question": "시험 질문", "request_id": "delete-tutor",
            })[0], 200)
            self.assertEqual(self.request("POST", f"/{search_id}/messages", {
                "question": "시험 검색", "request_id": "delete-search", "mode": "search",
            })[0], 200)

        self.assertEqual(self.request("DELETE", path, user="two@example.test")[0], 404)
        self.assertEqual(self.request("DELETE", path, user=None)[0], 404)
        self.assertEqual(self.request("DELETE", path, request_headers={
            "Origin": "https://other.example.test", "Sec-Fetch-Site": "cross-site",
        })[0], 403)
        self.assertEqual(self.request("GET", path)[0], 200)
        self.assertEqual(self.request("DELETE", path, user="ONE@example.test"), (200, {"ok": True}))
        self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.request("DELETE", path)[0], 404)
        self.assertEqual([row["id"] for row in self.request("GET")[1]["sessions"]], [search_id])
        self.assertEqual(len(self.request("GET", f"/{search_id}")[1]["messages"]), 2)
        self.assertTrue(engine.item_available(self.note_id))
        self.assertEqual(self.request("DELETE", f"/{search_id}"), (200, {"ok": True}))
        with closing(sqlite3.connect(self.directory / "private-tutor" / "sessions.db")) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_delete_prevents_in_flight_answer_from_reappearing(self):
        path = "/" + self.create("all")
        model_started = threading.Event()
        resume = threading.Event()
        outcomes = []

        def slow_answer(*args, **kwargs):
            model_started.set()
            if not resume.wait(timeout=4):
                raise TimeoutError
            return {"ok": True, "answer": "늦은 답변"}

        def send_message():
            outcomes.append(self.request("POST", path + "/messages", {
                "question": "처리 중인 질문", "request_id": "delete-pending",
            })[0])

        with patch.object(engine, "rag_ask", side_effect=slow_answer):
            thread = threading.Thread(target=send_message)
            thread.start()
            try:
                self.assertTrue(model_started.wait(timeout=4))
                self.assertEqual(self.request("DELETE", path), (200, {"ok": True}))
            finally:
                resume.set()
                thread.join(timeout=6)
        self.assertEqual(outcomes, [404])
        self.assertEqual(self.request("GET")[1]["sessions"], [])
        with closing(sqlite3.connect(self.directory / "private-tutor" / "sessions.db")) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0], 0)

    def test_all_notes_cites_and_receives_prior_turn_even_after_model_failure(self):
        session_id = self.create("all")
        path = f"/{session_id}/messages"
        hit = {
            "item_id": self.note_id, "title": "사용자 노트", "category": "meeting", "recorded_at": "2026-12-06",
            "section_hint": "[00:45]", "source_kind": "transcript", "snippet": "회의 근거", "text": "[00:45] 회의 근거",
            "vec_score": 0.85, "match_type": "hybrid",
        }
        first = {"question": "의사결정 회의 결과", "request_id": "turn-1"}
        follow = {"question": "그럼 왜?", "request_id": "turn-2"}
        with (
            patch.object(engine, "rag_search", return_value=[hit]) as retrieval,
            patch.object(engine, "llm_chat", side_effect=[RuntimeError("provider details"), ("첫 근거 [1]", "fixture"), ("후속 근거 [1]", "fixture")]) as model,
        ):
            status, failure = self.request("POST", path, first)
            self.assertEqual(status, 503)
            self.assertNotIn("provider details", failure["error"])
            self.assertEqual(self.request("GET", f"/{session_id}")[1]["messages"], [])
            self.assertEqual(self.request("POST", path, first, json_content=False)[0], 415)
            self.assertEqual(self.request("POST", path, first)[0], 200)
            status, result = self.request("POST", path, follow)
            self.assertEqual(status, 200)
            self.assertIn("의사결정 회의 결과", retrieval.call_args.args[0])
            self.assertIn("첫 근거 [1]", [entry["content"] for entry in model.call_args.args[0]])
            citation = result["messages"][-1]["citations"][0]
            self.assertEqual((citation["item_id"], citation["timestamp"], citation["view_key"]), (self.note_id, "00:45", "refined"))

    def test_hermes_both_scopes_resume_with_notes_evidence_and_profile_instructions(self):
        note_session = self.create()
        all_session = self.create("all")
        note_path = f"/{note_session}/messages"
        all_path = f"/{all_session}/messages"
        hit = {
            "item_id": self.note_id, "title": "사용자 노트", "category": "meeting", "recorded_at": "2026-12-06",
            "section_hint": "[00:45]", "source_kind": "transcript", "snippet": "회의 근거", "text": "[00:45] 회의 근거",
            "vec_score": 0.85, "match_type": "hybrid",
        }
        with patch.object(engine, "llm_chat", return_value=("예전 답변", "fixture")):
            first = self.request("POST", note_path, {"question": "예전 질문", "request_id": "earlier"})
            self.assertEqual(first[0], 200)

        agent = Mock(side_effect=["Hermes 현재 노트 [1]", "Hermes 전체 노트 [1]", "Hermes 기억 답변"])
        config = {"NOTES_DESK_TUTOR_BACKEND": "hermes", "NOTES_DESK_HERMES_TUTOR_LOGIN": "ONE@example.test"}
        with (
            patch.dict(os.environ, config),
            patch.dict(sys.modules, {"hermes_tutor": SimpleNamespace(answer=agent)}),
            patch.object(engine, "rag_search", side_effect=[[hit], [hit], []]) as retrieval,
            patch.object(engine, "llm_chat", side_effect=AssertionError("Hermes must be the answer backend")) as direct_model,
        ):
            self.assertEqual(self.request("GET", f"/{note_session}")[0], 200)
            status, reply = self.request("POST", note_path, {"question": "후속 질문", "request_id": "next"})
            self.assertEqual(status, 200)
            self.assertEqual(reply["messages"][-1]["content"], "Hermes 현재 노트 [1]")
            self.assertEqual(reply["messages"][-1]["citations"][0]["view_key"], "custom_handout")
            self.assertEqual(retrieval.call_args.kwargs["item_ids"], [self.note_id])
            note_call = agent.call_args
            self.assertIn("예전 답변", note_call.args[0][0]["content"])
            self.assertIn("선택한 보기", note_call.args[0][0]["content"])
            self.assertIn("프로필의 정체성, 기억과 말투", note_call.args[0][0]["content"])
            self.assertEqual(note_call.args[0][-1]["content"], "후속 질문")
            self.assertTrue(note_call.kwargs["session_id"].endswith(note_session))
            self.assertEqual(note_call.kwargs["request_id"], "next")

            status, reply = self.request("POST", all_path, {"question": "회의 결과", "request_id": "all-first"})
            self.assertEqual(status, 200)
            self.assertEqual(reply["messages"][-1]["citations"][0]["timestamp"], "00:45")
            self.assertIn("회의 근거", agent.call_args.args[0][0]["content"])
            all_key = agent.call_args.kwargs["session_id"]
            self.assertNotEqual(all_key, note_call.kwargs["session_id"])
            self.assertEqual(agent.call_args.kwargs["account_scope"], note_call.kwargs["account_scope"])

            status, reply = self.request("POST", all_path, {"question": "네가 기억하는 건?", "request_id": "memory"})
            self.assertEqual(status, 200)
            self.assertEqual(reply["messages"][-1]["content"], "Hermes 기억 답변")
            self.assertEqual(reply["messages"][-1]["citations"], [])
            self.assertEqual(agent.call_args.kwargs["session_id"], all_key)
            self.assertIn("Hermes 전체 노트 [1]", agent.call_args.args[0][0]["content"])
            direct_model.assert_not_called()

    def test_personal_hermes_backend_authorizes_bound_login_and_surfaces_service_failure(self):
        session_id = self.create("all")
        path = f"/{session_id}/messages"
        payload = {"question": "기억에 대해", "request_id": "private"}
        agent = Mock(side_effect=OSError("private internal provider detail"))
        config = {"NOTES_DESK_TUTOR_BACKEND": "hermes", "NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}
        with (
            patch.dict(os.environ, config),
            patch.dict(sys.modules, {"hermes_tutor": SimpleNamespace(answer=agent)}),
            patch.object(engine, "rag_search", return_value=[]),
            patch.object(engine, "llm_chat", side_effect=AssertionError("Hermes must not fall back")) as direct_model,
        ):
            self.assertEqual(self.request("POST", path, payload, user="two@example.test")[0], 404)
            self.assertEqual(self.request("POST", path, payload, user=None)[0], 404)
            agent.assert_not_called()

            owner = hashlib.sha256(b"tailscale:one@example.test").hexdigest()
            TutorSessions(engine.STATE_DIR / "private-tutor" / "sessions.db").set_backend(owner, "hermes")
            with patch.dict(os.environ, {"NOTES_DESK_HERMES_TUTOR_LOGIN": ""}):
                self.assertEqual(self.request("POST", path, payload)[0], 503)
                agent.assert_not_called()

            status, response = self.request("POST", path, payload)
            self.assertEqual(status, 503)
            self.assertIn("Hermes", response["error"])
            self.assertNotIn("private internal provider detail", response["error"])
            direct_model.assert_not_called()
            self.assertEqual(self.request("GET", f"/{session_id}")[1]["messages"], [])

    def test_workspace_hermes_default_only_applies_to_bound_account(self):
        config = {"NOTES_DESK_TUTOR_BACKEND": "model", "NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}
        with (
            patch.dict(os.environ, config),
            patch.object(engine, "hermes_tutor_profile", return_value={"available": True, "name": "수리"}),
            patch.object(engine, "rag_ask", return_value={"ok": True, "answer": "모델 답변"}) as model,
        ):
            status, saved = self.request("PUT", endpoint="/api/settings/connections",
                                         payload={"values": {"NOTES_DESK_TUTOR_BACKEND": "hermes"}})
            self.assertEqual((status, saved["values"]["NOTES_DESK_TUTOR_BACKEND"]), (200, "hermes"))
            self.assertEqual(self.request("GET", endpoint="/api/settings/tutor")[1]["backend"], "hermes")
            other = "two@example.test"
            self.assertEqual(self.request("GET", endpoint="/api/settings/tutor", user=other)[1]["backend"], "model")
            self.assertEqual(self.request("POST", endpoint="/api/settings/tutor", user=other, payload={"backend":"hermes"})[0], 403)
            status, chat = self.request("POST", user=other, payload={"scope": "all"})
            self.assertEqual(status, 201)
            status, result = self.request("POST", f'/{chat["session"]["id"]}/messages', user=other,
                                          payload={"question": "내 노트", "request_id": "model-default"})
            self.assertEqual(status, 200)
            self.assertEqual(result["messages"][-1]["content"], "모델 답변")
            self.assertNotIn("hermes", model.call_args.kwargs)


class TutorTurnLeaseTest(unittest.TestCase):
    def test_active_turn_is_serial_and_expired_turn_cannot_publish(self):
        with tempfile.TemporaryDirectory() as location:
            store = TutorSessions(Path(location) / "private-tutor" / "sessions.db")
            session_id = store.create("owner", "all", None, "", None, "")["session"]["id"]
            _, first_lease = store.reserve("owner", session_id, "first", "first question", "free", None)
            with self.assertRaises(TutorSessionError) as busy:
                store.reserve("owner", session_id, "second", "second question", "free", None)
            self.assertEqual(busy.exception.status, 409)
            with patch("tutor_sessions.time.time", return_value=time.time() + 700):
                _, latest_lease = store.reserve("owner", session_id, "first", "first question", "free", None)
                with self.assertRaises(TutorSessionError):
                    store.complete("owner", session_id, "first", first_lease, "obsolete answer", [])
                result = store.complete("owner", session_id, "first", latest_lease, "committed answer", [])
            self.assertEqual([message["content"] for message in result["messages"]], ["first question", "committed answer"])

    def test_default_mode_persists_independently_and_migrates_legacy_preferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app"
            app.mkdir()
            db_dir = root / "state" / "private-tutor"
            db_dir.mkdir(parents=True)
            legacy_db = db_dir / "sessions.db"
            with closing(sqlite3.connect(legacy_db)) as conn, conn:
                conn.execute("CREATE TABLE tutor_preferences (owner TEXT PRIMARY KEY, backend TEXT NOT NULL)")
                owner = hashlib.sha256(b"tailscale:one@example.test").hexdigest()
                conn.execute("INSERT INTO tutor_preferences(owner, backend) VALUES (?, ?)", (owner, "hermes"))

            with patch.multiple(
                engine,
                APP_DIR=app,
                STATE_DIR=root / "state",
                ITEMS_DIR=root / "items",
                INBOX_DIR=root / "inbox",
                STUDY_DIR=root / "study",
                DB_PATH=root / "state" / "index.db",
            ):
                engine.ensure_dirs()
                server_listener = server.ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
                threading.Thread(target=server_listener.serve_forever, daemon=True).start()
                self.addCleanup(server_listener.server_close)
                self.addCleanup(server_listener.shutdown)
                origin = f"http://127.0.0.1:{server_listener.server_port}"

                def call(method, payload=None):
                    req = urllib.request.Request(
                        origin + "/notes/api/settings/tutor",
                        data=(json.dumps(payload).encode() if payload is not None else None),
                        headers={
                            "Host": "127.0.0.1:" + str(server_listener.server_port),
                            "Origin": origin,
                            "Tailscale-User-Login": "one@example.test",
                            **({"Content-Type": "application/json"} if payload is not None else {}),
                        },
                        method=method,
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.load(resp)
                    except urllib.error.HTTPError as err:
                        with err:
                            return err.code, json.load(err)

                with (
                    patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME="", PUBLIC_ORIGIN=None),
                    patch.dict(os.environ, {"NOTES_DESK_HERMES_TUTOR_LOGIN": "one@example.test"}),
                    patch.object(engine, "hermes_tutor_profile", return_value={"available": True, "name": "테스트 튜터"}),
                ):
                    st, got = call("GET")
                    self.assertEqual((st, got["backend"], got["default_mode"]), (200, "hermes", "auto"))
                    st, saved = call("POST", {"default_mode": "free"})
                    self.assertEqual((st, saved["backend"], saved["default_mode"]), (200, "hermes", "free"))
                    self.assertEqual(call("GET")[1]["default_mode"], "free")
                    self.assertEqual(call("POST", {"default_mode": "invalid"})[0], 400)


class TutorSearchHistoryTest(TutorApiTest):
    def test_search_mode_persists_without_hermes_and_migrates_legacy_db(self):
        import sqlite3
        from contextlib import closing

        db_path = self.directory / "private-tutor" / "sessions.db"
        db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        owner = hashlib.sha256(b"tailscale:one@example.test").hexdigest()
        legacy_id = "0" * 32
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, client_id TEXT,
                    title TEXT NOT NULL, scope TEXT NOT NULL CHECK (scope IN ('note', 'all')),
                    item_id TEXT, note_title TEXT NOT NULL, view_key TEXT, quote TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(owner, client_id)
                );
            """)
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (legacy_id, owner, "c-legacy", "이전 대화", "all", None, "", None, "",
                 "2026-12-01T00:00:00.000+00:00", "2026-12-01T00:00:00.000+00:00"),
            )

        listed_status, listed_before = self.request("GET")
        self.assertEqual(listed_status, 200)
        self.assertEqual(listed_before["sessions"][0]["kind"], "tutor")

        with patch.object(engine, "rag_ask", return_value={"ok": True, "answer": "자연스러운 일반 답변"}) as ask:
            auto_status, auto_res = self.request("POST", f"/{legacy_id}/messages", payload={
                "question": "간단히 말해줘", "request_id": "tutor-auto-r1", "mode": "auto",
            })
        self.assertEqual(auto_status, 200)
        self.assertEqual(auto_res["messages"][-1]["content"], "자연스러운 일반 답변")
        ask.assert_called_once()

        fake_hits = [{"item_id": self.note_id, "title": "사용자 노트", "view_key": "refined",
                      "section_hint": "[00:45]", "snippet": "회의에서 실제로 나온 구간입니다."}]
        with (
            patch.dict(os.environ, {"NOTES_DESK_TUTOR_BACKEND": "hermes", "NOTES_DESK_HERMES_TUTOR_LOGIN": ""}),
            patch.object(engine, "rag_search", side_effect=[fake_hits, []]) as rag_search,
        ):
            status, created = self.request("POST", payload={"kind": "search", "scope": "all", "client_session_id": "search-c1"})
            self.assertEqual(status, 201)
            session_id = created["session"]["id"]
            self.assertEqual(created["session"]["kind"], "search")

            # Idempotent same client_session_id returns same session; kind conflict returns 409
            self.assertEqual(self.request("POST", payload={"kind": "search", "scope": "all", "client_session_id": "search-c1"})[1]["session"]["id"], session_id)
            self.assertEqual(self.request("POST", payload={"kind": "tutor", "scope": "all", "client_session_id": "search-c1"})[0], 409)

            status, turned = self.request("POST", f"/{session_id}/messages", payload={
                "question": "회의 구간", "request_id": "search-r1", "mode": "search", "category": "meeting",
            })
            self.assertEqual(status, 200)
            self.assertEqual(turned["session"]["title"], "회의 구간")
            self.assertEqual(turned["messages"][0]["mode"], "search")
            self.assertEqual(turned["messages"][0]["quote"], "meeting")
            self.assertEqual(turned["messages"][1]["citations"], fake_hits)

            # Empty-hit turn & idempotent replay work cleanly
            empty_status, empty_turned = self.request("POST", f"/{session_id}/messages", payload={
                "question": "없는 키워드", "request_id": "search-r2", "mode": "search", "category": "",
            })
            self.assertEqual(empty_status, 200)
            self.assertEqual(empty_turned["messages"][-1]["citations"], [])
            replay_status, replay = self.request("POST", f"/{session_id}/messages", payload={
                "question": "회의 구간", "request_id": "search-r1", "mode": "search", "category": "meeting",
            })
            self.assertEqual(replay_status, 200)
            self.assertEqual(len(replay["messages"]), 4)

            # Mode mismatch and cross-owner isolation
            self.assertEqual(self.request("POST", f"/{session_id}/messages", payload={
                "question": "일반 질문", "request_id": "search-bad-mode", "mode": "free",
            })[0], 400)
            self.assertEqual(self.request("POST", f"/{legacy_id}/messages", payload={
                "question": "검색", "request_id": "tutor-bad-mode", "mode": "search",
            })[0], 400)
            self.assertEqual(self.request("GET", f"/{session_id}", user="two@example.test")[0], 404)

        self.assertEqual(rag_search.call_count, 2)
        self.assertEqual(rag_search.call_args_list[0].kwargs["category"], "meeting")

        all_sessions = self.request("GET")[1]["sessions"]
        self.assertEqual([(s["id"], s["kind"]) for s in all_sessions], [(session_id, "search"), (legacy_id, "tutor")])
        loaded = self.request("GET", f"/{session_id}")[1]
        self.assertEqual([m["content"] for m in loaded["messages"][::2]], ["회의 구간", "없는 키워드"])


class DescribedParagraphTest(unittest.TestCase):
    LINES = ["## 스크립트", "", "**윤서호** [05:30] 제 소개랑 알투스 소개.", "", "**지원자** 저는 소프트웨어 전공입니다.",
             "", "**윤서호** [06:30] 밸리데이터 사업은 블록 검증입니다.", "", "**지원자** AX는 조직 변화 관리입니다.",
             "", "**윤서호** 추가 궁금하신 점 없으면 이메일 드리겠습니다."]

    def test_speaker_and_ordinal(self):
        pick = lambda text: list(engine._described_paragraph(text, self.LINES))
        self.assertEqual(pick("윤서호 팀장님 첫 발화 고쳐줘"), [3])
        self.assertEqual(pick("윤서호 두 번째 발화 다듬어줘"), [7])
        self.assertEqual(pick("윤서호 마지막 말 고쳐"), [11])
        self.assertEqual(pick("지원자 2번째 답변 수정"), [9])

    def test_topic_words_without_speaker(self):
        self.assertEqual(list(engine._described_paragraph("밸리데이터 사업 블록 설명 부분 다듬어줘", self.LINES)), [7])
        self.assertEqual(list(engine._described_paragraph("전체 맞춤법 고쳐줘", self.LINES)), [])
