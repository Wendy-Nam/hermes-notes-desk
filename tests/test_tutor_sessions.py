import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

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

    def request(self, method, suffix="", payload=None, user="one@example.test", json_content=True):
        with closing(HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=6)) as client:
            headers = {} if user is None else {"Tailscale-User-Login": user}
            if payload is not None:
                headers["Content-Type"] = "application/json" if json_content else "text/plain"
                payload = json.dumps(payload)
            client.request(method, "/api/tutor/sessions" + suffix, payload, headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())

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
