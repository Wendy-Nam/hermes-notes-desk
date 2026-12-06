import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import meeting_sync as sync
import notes_engine as engine
import server

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
TIME = NOW.isoformat()


class MeetingSyncTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        state = root / "state"
        self.oauth = SimpleNamespace(is_connected=lambda: False, disconnect=lambda: None)
        for context in (
            patch.multiple(engine, STATE_DIR=state, ITEMS_DIR=state / "items", DB_PATH=state / "index.db",
                           INBOX_DIR=root / "inbox", STUDY_DIR=root / "study", ENV_PATH=root / ".env"),
            patch.dict(os.environ, {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "owner@example.org"}),
            patch.dict(sys.modules, {"readray_sync": self.oauth}),
            patch.object(sync, "_now", return_value=NOW),
        ):
            context.start()
            self.addCleanup(context.stop)

    def update(self, provider, **payload):
        status, result = sync.service_settings("owner@example.org", False, operation="update",
                                               provider=provider, payload=payload)
        self.assertEqual(status, 200, result)
        return result

    def test_settings_mask_keys_and_require_admin(self):
        self.assertEqual(sync.service_settings("member@example.org", False, operation="list")[0], 403)
        self.assertTrue(all(not row["enabled"] for row in sync.scheduling_config()))
        self.assertEqual(sync.run_sync("callabo")["status"], "disabled")
        result = self.update("callabo", token="fixture-secret", workspace="our-team", enabled=True,
                             schedule={"timezone": "America/New_York", "start": "08:20"})
        self.assertNotIn("fixture-secret", json.dumps(result))
        self.assertEqual(result["connectors"][1]["schedule"]["timezone"], "America/New_York")
        settings = engine.STATE_DIR / "meeting-callabo.json"
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sync.service_settings("owner@example.org", False, operation="delete", provider="callabo")[0], 200)
        self.assertFalse(settings.exists())

    def test_tiro_cursors_are_resumable_and_each_note_imports_once(self):
        self.update("tiro", enabled=True, token="fixture", workspace="workspace-guid")
        requested = []

        def fixture(provider, path, token, deadline, **params):
            requested.append((path, params))
            self.assertEqual((provider, token), ("tiro", "fixture"))
            if path == "/v1/external/workspaces/workspace-guid/notes":
                self.assertIn("createdAtFrom", params)
                keys = ["first", "second"] if not params["cursor"] else ["third"]
                return {"content": [{"guid": key, "title": key, "recordingStartAt": TIME,
                                     "webUrl": "https://tiro.ooo/n/" + key} for key in keys],
                        "nextCursor": None if params["cursor"] else "next"}
            if path.endswith("/paragraphs"):
                if path.startswith("/v1/external/notes/first/") and not params["cursor"]:
                    return {"content": [{"locked": True, "transcript": {"content": "LOCKED"}}], "nextCursor": "paragraph-2"}
                return {"content": [{"locked": False, "timeFrom": TIME, "timeTo": "2026-12-06T00:00:02Z",
                                     "diarizedSegments": [{"content": "전사 내용", "speaker": {"label": "SPEAKER_0", "personName": "정확한 화자"}}]}],
                        "nextCursor": None}
            if path.endswith("/summaries"):
                return {"content": [{"id": 2, "createdAt": TIME}]}
            if path.endswith("/summaries/2"):
                return {"content": {"type": "text/markdown", "content": "실제 요약"}}
            self.fail(path)

        with patch.object(sync, "_get", side_effect=fixture):
            self.assertEqual(sync.run_sync("tiro", limit=1)["imported"], 1)
            self.assertTrue(sync.run_sync("tiro", limit=1)["more"])
            self.assertEqual(sync.run_sync("tiro", limit=1)["imported"], 1)
            first_id = engine._external_recording_id("tiro", "first")
            detail = engine.get_item_detail(first_id)
            self.assertIn("[00:00] **정확한 화자** 전사 내용", detail["refined_text"])
            self.assertNotIn("LOCKED", detail["refined_text"])
            self.assertEqual(detail["views"]["brief"], "실제 요약")
            self.assertEqual(detail["segments"][0]["end"], 2)
            self.assertTrue(engine.delete_item(first_id))
            requested.clear()
            stats = sync.run_sync("tiro")
            self.assertEqual((stats["imported"], stats["unchanged"], stats["more"]), (0, 3, False))
            self.assertTrue(all(path.endswith("/workspaces/workspace-guid/notes") for path, _ in requested))
            self.assertFalse(engine.item_available(first_id))

    def test_callabo_retries_unready_and_rate_limited_items_without_copying_unmasked_text(self):
        self.update("callabo", enabled=True, token="fixture", workspace="our-team")
        status, calls = "created", []
        throttled = False

        def fixture(provider, path, token, deadline, **params):
            calls.append((path, params))
            if path.endswith("/records"):
                return {"items": [{"id": 1, "title": "회의", "status": status}], "next_token": None}
            if throttled:
                raise sync.SyncError("호출 한도", 429)
            self.assertEqual(params["include"], "dialogs,insights")
            return {"record": {"id": 1, "started_at": TIME, "dialogs": [
                {"text": "마스킹된 전사", "original_text": "비공개 이름", "start_ms": 1200, "duration_ms": 300, "speaker_id": 2},
            ], "insights": [{"type": "summary", "status": "processed",
                             "value": [{"title": "결정", "items": ["승인"]}]}]}}

        with patch.object(sync, "_get", side_effect=fixture):
            self.assertEqual(sync.run_sync("callabo")["ignored"], 1)
            self.assertEqual(len(calls), 1)
            status, throttled = "processed", True
            self.assertEqual(sync.run_sync("callabo")["status"], "error")
            throttled = False
            self.assertEqual(sync.run_sync("callabo")["imported"], 1)
            calls.clear()
            self.assertEqual(sync.run_sync("callabo")["unchanged"], 1)
            self.assertEqual(len(calls), 1)
        item_id = engine._external_recording_id("callabo", "our-team:1")
        detail = engine.get_item_detail(item_id)
        self.assertIn("화자 2", detail["raw_text"])
        self.assertNotIn("비공개 이름", detail["raw_text"])
        self.assertEqual(detail["segments"][0]["start"], 1.2)
        self.assertEqual(detail["views"]["brief"], "## 결정\n- 승인")

    def test_manual_and_scheduled_workers_share_the_provider_lock(self):
        self.update("tiro", enabled=True, token="fixture", workspace="workspace-guid")
        with sync._lock("tiro"):
            self.assertEqual(sync.run_sync("tiro")["status"], "busy")
            self.assertEqual(sync.service_settings("owner@example.org", False,
                                                   operation="delete", provider="tiro")[0], 409)

    def test_http_manual_sync_requires_owner_and_queues_real_worker(self):
        self.update("tiro", enabled=True, token="fixture", workspace="workspace-guid")
        with (
            patch.multiple(server, CONTAINER_NAME="", PUBLIC_ORIGIN=None, ALLOW_LOCALHOST=False),
            patch.object(sync, "_get", return_value={"content": [], "nextCursor": None}) as remote,
            ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as listener,
        ):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                origin = f"http://127.0.0.1:{listener.server_port}"
                url = origin + "/api/settings/meeting-connectors/tiro/sync"
                headers = {"Origin": origin, "Content-Type": "application/json"}
                member = Request(url, data=b"{}", headers={**headers, "Tailscale-User-Login": "member@example.org"})
                with self.assertRaises(HTTPError) as denied:
                    build_opener().open(member, timeout=5)
                self.assertEqual(denied.exception.code, 403)
                remote.assert_not_called()
                owner = Request(url, data=b"{}", headers={**headers, "Tailscale-User-Login": "owner@example.org"})
                with build_opener().open(owner, timeout=5) as response:
                    self.assertEqual(response.status, 202)
                    job_id = json.load(response)["job_id"]
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    with server.JOBS_LOCK:
                        job = dict(server.JOBS[job_id])
                    if job["status"] != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(job["status"], "done")
                self.assertEqual(job["result"]["status"], "done")
                remote.assert_called_once()
            finally:
                listener.shutdown()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class MeetingRouteTest(unittest.TestCase):
    def test_oauth_redirect_uses_validated_origin_and_callback_query_is_not_logged(self):
        handlers = SimpleNamespace(start_oauth=lambda login, uri, **kwargs: (
            200, {"ok": True, "redirect_uri": uri}) if login == "owner@example.org" else (403, {"ok": False}),
            finish_oauth=lambda login, code, state, **kwargs: (
                200, {"ok": True}) if login == "owner@example.org" else (403, {"ok": False}))
        logs = io.StringIO()
        handle = build_opener(NoRedirect)
        with (patch.dict(sys.modules, {"readray_sync": handlers}),
              patch.multiple(server, CONTAINER_NAME="", PUBLIC_ORIGIN=None, ALLOW_LOCALHOST=False),
              redirect_stderr(logs),
              ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as listener):
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                origin = f"http://127.0.0.1:{listener.server_port}"
                base = origin + "/api/settings/meeting-connectors/readray"
                headers = {"Origin": origin, "Content-Type": "application/json",
                           "Tailscale-User-Login": "owner@example.org"}
                with handle.open(Request(base + "/authorize", data=b"{}", headers=headers), timeout=5) as response:
                    result = json.load(response)
                    self.assertEqual(result["redirect_uri"], origin + server.BASE_PATH + server.READRAY_CALLBACK)
                bad = Request(base + "/authorize", data=b"{}", headers={**headers, "Origin": "https://other.example"})
                with self.assertRaises(HTTPError) as error:
                    handle.open(bad, timeout=5)
                self.assertEqual(error.exception.code, 403)
                callback = base + "/callback?code=secret-code&state=secret-state"
                for suffix in ("", "&iss=https%3A%2F%2Fother.example",
                               "&iss=https%3A%2F%2Fmcp.readray.ai&iss=https%3A%2F%2Fmcp.readray.ai"):
                    with self.assertRaises(HTTPError) as invalid:
                        handle.open(Request(callback + suffix, headers=headers), timeout=5)
                    self.assertEqual(invalid.exception.code, 400)
                valid = Request(callback + "&iss=https%3A%2F%2Fmcp.readray.ai", headers=headers)
                with self.assertRaises(HTTPError) as redirect:
                    handle.open(valid, timeout=5)
                self.assertEqual(redirect.exception.code, 303)
                self.assertEqual(redirect.exception.headers["Location"], server.BASE_PATH + "/?nav=settings&section=meetings")
                self.assertEqual(redirect.exception.headers["Referrer-Policy"], "no-referrer")
                self.assertNotIn("secret-code", logs.getvalue())
                self.assertNotIn("secret-state", logs.getvalue())
            finally:
                listener.shutdown()
