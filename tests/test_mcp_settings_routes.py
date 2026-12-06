import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import mcp_connections
import notes_engine
import server


class MCPSettingsRouteTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        allowlist = self.folder / "allowlist"
        allowlist.write_text("owner@example.org\nmember@example.org\n")
        routes = SimpleNamespace(service_mcp=self.record_operation)
        for context in (
            patch.multiple(server, ALLOW_LOCALHOST=False, CONTAINER_NAME="", PUBLIC_ORIGIN=None,
                           ALLOWED_LOGINS_FILE=allowlist),
            patch.dict(sys.modules, {"mcp_connections": routes}),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.operations = []
        self.listener = ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        self.origin = f"http://127.0.0.1:{self.listener.server_port}"
        self.base = self.origin + "/api/settings/mcp"
        threading.Thread(target=self.listener.serve_forever, daemon=True).start()
        self.addCleanup(self.listener.server_close)
        self.addCleanup(self.listener.shutdown)

    def record_operation(self, **kwargs):
        self.operations.append(kwargs)
        if kwargs["login"] == "owner@example.org" or kwargs["local_admin"]:
            return 200, {"ok": True}
        return 403, {"ok": False, "error": "admin required"}

    def request(self, method, suffix="", *, login="owner@example.org", payload=None, **headers):
        data = None if payload is None else json.dumps(payload).encode()
        request_headers = {"Origin": self.origin, "Content-Type": "application/json"}
        if login:
            request_headers["Tailscale-User-Login"] = login
        request_headers.update(headers)
        request = Request(self.base + suffix, data=data, headers=request_headers, method=method)
        try:
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.response = json.load(response)
                return response.status
        except HTTPError as error:
            with error:
                self.response = json.load(error)
                return error.code

    def test_crud_and_discovery_use_authenticated_identity(self):
        key = "a" * 32
        item = "/" + key
        payload = {"name": "Course catalog"}
        self.assertEqual(self.request("GET"), 200)
        self.assertEqual(self.request("POST", payload=payload), 200)
        self.assertEqual(self.request("PUT", item, payload=payload), 200)
        self.assertEqual(self.request("POST", item + "/tools", payload={}), 200)
        self.assertEqual(self.request("DELETE", item), 200)
        self.assertEqual(
            [(call["operation"], call["connection_id"], call["payload"]) for call in self.operations],
            [("list", "", {}), ("add", "", payload), ("update", key, payload),
             ("tools", key, {}), ("delete", key, {})],
        )
        self.assertTrue(all(call["login"] == "owner@example.org" and not call["local_admin"] for call in self.operations))
        self.assertEqual(self.request("GET", login=None), 403)
        self.assertEqual(self.request("GET", login="member@example.org"), 403)
        self.assertEqual(self.request("POST", login="member@example.org",
                                      payload={"login": "owner@example.org", "local_admin": True}), 403)
        self.assertEqual(self.operations[-1]["login"], "member@example.org")
        self.assertFalse(self.operations[-1]["local_admin"])

    def test_json_origin_and_resource_validation_happen_before_worker(self):
        item = "/" + "b" * 32
        self.assertEqual(self.request("POST", payload={}, Origin="https://unrelated.example.org"), 403)
        self.assertEqual(self.request("DELETE", item, **{"Sec-Fetch-Site": "cross-site"}), 403)
        self.assertEqual(self.request("POST", item + "/tools", payload={}, **{"Content-Type": "text/plain"}), 415)
        self.assertEqual(self.request("PUT", item, payload=[]), 400)
        self.assertEqual(self.request("PUT", "/unknown", payload={}), 404)
        self.assertEqual(self.operations, [])

    def test_real_service_gates_discovery_and_masks_tokens(self):
        state = self.folder / "state"
        with (
            patch.dict(sys.modules, {"mcp_connections": mcp_connections}),
            patch.dict(os.environ, {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "owner@example.org"}),
            patch.multiple(notes_engine, STATE_DIR=state, ENV_PATH=self.folder / ".env"),
            patch.object(mcp_connections, "_discover", return_value={"tools": [{"name": "browse_catalog"}]}) as discover,
        ):
            self.assertEqual(self.request("POST", payload={
                "name": "Course catalog", "url": "https://catalog.example.org/mcp", "token": "fixture-token",
            }), 200)
            connection = self.response["connections"][0]
            self.assertTrue(connection["has_token"])
            self.assertNotIn("fixture-token", json.dumps(self.response))
            item = "/" + connection["id"]
            self.assertEqual(self.request("POST", item + "/tools", payload={}), 409)
            discover.assert_not_called()
            self.assertEqual(self.request("PUT", item, payload={"enabled": True}), 200)
            self.assertEqual(self.request("POST", item + "/tools", login="member@example.org", payload={}), 403)
            discover.assert_not_called()
            self.assertEqual(self.request("POST", item + "/tools", payload={}), 200)
            discover.assert_called_once()
            self.assertEqual(self.response["tools"], [{"name": "browse_catalog"}])
            self.assertEqual(self.request("DELETE", item), 200)
            self.assertEqual(self.request("GET"), 200)
            self.assertEqual(self.response["connections"], [])


if __name__ == "__main__":
    unittest.main()
