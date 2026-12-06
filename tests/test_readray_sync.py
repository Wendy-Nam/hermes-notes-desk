import base64
import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import readray_sync as readray


class ReadrayTest(unittest.TestCase):
    def test_pkce_login_bound_single_use_state_and_rotation(self):
        callback = "https://desk.example/notes/api/settings/meeting-connectors/readray/callback"
        with tempfile.TemporaryDirectory() as temp, patch.object(readray.engine, "STATE_DIR", Path(temp)), \
                patch.object(readray, "_admin", return_value=True), patch.object(readray, "_oauth") as oauth:
            oauth.side_effect = [{"client_id": "test-public-client"},
                                 {"access_token": "test-first", "refresh_token": "test-refresh", "expires_in": 1},
                                 {"access_token": "test-second", "refresh_token": "test-rotated", "expires_in": 1000}]
            code, result = readray.start_oauth("owner", callback)
            self.assertEqual(code, 200)
            params = parse_qs(urlsplit(result["url"]).query)
            state = params["state"][0]
            verifier = readray._load()["pending"]["verifier"]
            expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            self.assertEqual(params["code_challenge"], [expected])
            self.assertEqual(params["scope"], ["read"])
            self.assertEqual(readray.finish_oauth("other", "code", state)[0], 400)
            self.assertEqual(readray.finish_oauth("owner", "code", state)[0], 200)
            self.assertEqual(readray.finish_oauth("owner", "code", state)[0], 400)
            self.assertEqual(readray._access(), "test-second")
            self.assertEqual(readray._load()["refresh_token"], "test-rotated")
            self.assertEqual((Path(temp) / readray._FILE).stat().st_mode & 0o777, 0o600)
            readray.disconnect()
            self.assertFalse(readray.is_connected())

    def test_list_before_detail_preserves_offset_and_previously_seen_ids(self):
        since = datetime(2026, 4, 11, tzinfo=timezone.utc)
        mock_tools = [{"name": name, "inputSchema": {"properties": props}} for name, props in [
            ("list_projects", {"limit": {}}), ("get_project", {"projectId": {}}), ("get_transcript", {"projectId": {}})]]
        projects = [{"id": "seen"}, {"id": "old", "createdAt": "2026-04-11T01:00:00+09:00", "type": "audio"},
                    {"id": "new", "createdAt": "2026-04-10T22:00:00-04:00", "type": "audio"}]
        def request(row, body, session, version, deadline):
            if body is None or body["method"] == "notifications/initialized":
                return {}, ""
            if body["method"] == "initialize":
                return {"protocolVersion": readray.mcp._VERSIONS[0]}, "session"
            if body["method"] == "tools/list":
                return {"tools": mock_tools}, ""
            name = body["params"]["name"]
            if name != "list_projects":
                self.assertEqual(body["params"]["arguments"]["projectId"], "new")
            data = {"list_projects": {"projects": projects, "nextCursor": "p2"},
                    "get_project": {"title": "Meeting", "summary": "Summary"}, "get_transcript": "Script"}[name]
            return {"structuredContent": data}, ""
        with patch.object(readray, "_access", return_value="test-token"), patch.object(readray.mcp, "_request", request), \
                patch.object(readray.engine, "synced_recording_seen", side_effect=lambda _, key: key == "seen"):
            rows, cursor = readray.fetch_page({}, None, since)
        self.assertEqual(cursor, "p2")
        self.assertEqual([row["external_id"] for row in rows], ["seen", "new"])
        self.assertEqual((rows[1]["summary"], rows[1]["transcript"]), ("Summary", "Script"))
