import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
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

    def request(self, method, suffix="", payload=None, user="one@example.test", json_content=True, *, endpoint="/api/tutor/sessions"):
        with closing(HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=6)) as client:
            headers = {} if user is None else {"Tailscale-User-Login": user}
            if payload is not None:
                headers["Content-Type"] = "application/json" if json_content else "text/plain"
                payload = json.dumps(payload)
            client.request(method, endpoint + suffix, payload, headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())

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

    def test_all_notes_cites_and_receives_prior_turn_even_after_model_failure(self):
        session_id = self.create("all")
        path = f"/{session_id}/messages"
        hit = {
            "item_id": self.note_id, "title": "사용자 노트", "category": "meeting", "recorded_at": "2026-12-06",
            "section_hint": "[00:45]", "source_kind": "transcript", "snippet": "회의 근거", "text": "회의 근거",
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
            "section_hint": "[00:45]", "source_kind": "transcript", "snippet": "회의 근거", "text": "회의 근거",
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
            patch.object(engine, "rag_search", side_effect=[[hit], []]),
            patch.object(engine, "llm_chat", side_effect=AssertionError("Hermes must be the answer backend")) as direct_model,
        ):
            self.assertEqual(self.request("GET", f"/{note_session}")[0], 200)
            status, reply = self.request("POST", note_path, {"question": "후속 질문", "request_id": "next"})
            self.assertEqual(status, 200)
            self.assertEqual(reply["messages"][-1]["content"], "Hermes 현재 노트 [1]")
            self.assertEqual(reply["messages"][-1]["citations"][0]["view_key"], "custom_handout")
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
