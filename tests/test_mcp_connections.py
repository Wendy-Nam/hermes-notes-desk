import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_connections as mcp


class MCPSettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for ctx in (patch.object(mcp.engine, "STATE_DIR", self.root),
                    patch.object(mcp.engine, "load_env_map", return_value={}),
                    patch.dict(os.environ, {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "owner@example.test"})):
            ctx.start()
            self.addCleanup(ctx.stop)

    def call(self, op, key="", **body):
        return mcp.service_mcp("owner@example.test", False, operation=op, connection_id=key, payload=body)

    def test_discovery_requires_enable_and_returns_only_public_metadata(self):
        with patch.object(mcp, "_request") as remote:
            code, result = self.call("add", name="Catalog", url="https://example.org/mcp", token="private-test-key")
            self.assertEqual(code, 200)
            row = result["connections"][0]
            self.assertFalse(row["enabled"])
            self.assertNotIn("private-test-key", json.dumps(result))
            self.assertEqual((self.root / mcp._SETTINGS).stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.call("tools", row["id"])[0], 409)
            self.assertEqual(self.call("update", row["id"], enabled=True)[0], 200)
            remote.assert_not_called()
            remote.side_effect = [
                ({"protocolVersion": mcp._VERSIONS[0], "capabilities": {"tools": {}}}, "test-session"),
                ({}, ""), ({"tools": [{"name": "list", "description": "private-test-key"}], "nextCursor": "next"}, ""),
                ({"tools": [{"name": "read"}]}, ""), ({}, "")]
            status, discovered = self.call("tools", row["id"])
            self.assertEqual(status, 200)
            self.assertEqual([tool["name"] for tool in discovered["tools"]], ["list", "read"])
            self.assertNotIn("private-test-key", json.dumps(discovered))
            self.assertEqual(self.call("update", row["id"], url="https://other.example/mcp")[0], 409)
            self.assertEqual(self.call("delete", row["id"])[1]["connections"], [])

    def test_in_flight_result_discarded_after_disable(self):
        _, result = self.call("add", name="Tools", url="https://example.org/mcp")
        key = result["connections"][0]["id"]
        self.call("update", key, enabled=True)
        def finish(_row, _active):
            self.call("update", key, enabled=False)
            return {"tools": [], "truncated": False}
        with patch.object(mcp, "_discover", side_effect=finish):
            self.assertEqual(self.call("tools", key)[0], 409)
