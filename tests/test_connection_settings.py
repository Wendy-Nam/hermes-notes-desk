import json
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import connection_settings as settings
import notes_engine as engine
import server
from scripts import google_meet_sync


class ConnectionSettingsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.stage = Path(temp.name)
        self.state = self.stage / "state"
        self.env_file = self.stage / ".env"
        self.env_data = (
            "NOTES_DESK_HERMES_TUTOR_LOGIN=owner@example.org\n"
            "LLM_BASE_URL=https://first.example.org/v1\n"
            "OMNIROUTE_API_KEY=old-llm-fixture-key\n"
            "API_SERVER_KEY=old-hermes-fixture-key\n"
        )
        self.env_file.write_text(self.env_data)
        self.baseline = {
            k: v for line in self.env_data.splitlines() for k, v in (line.split("=", 1),)
        }
        for context in (
            patch.multiple(engine, STATE_DIR=self.state, ENV_PATH=self.env_file),
            patch.multiple(server, ALLOW_LOCALHOST=False, CONTAINER_NAME="", ALLOWED_LOGINS_FILE=self.stage / "allowlist"),
            patch.dict(os.environ, {}, clear=True),
        ):
            context.start()
            self.addCleanup(context.stop)

    def request(self, listener, login=None, payload=None, *, content_type="application/json"):
        url = f"http://127.0.0.1:{listener.server_port}/api/settings/connections"
        headers = {"Content-Type": content_type}
        if login is not None:
            headers["Tailscale-User-Login"] = login
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(url, data=body, headers=headers, method="PUT" if body is not None else "GET")
        try:
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_http_settings_require_owner_and_redact_api_keys(self):
        listener = ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)

        for user in (None, "member@example.org"):
            self.assertEqual(self.request(listener, user)[0], 403)
            self.assertEqual(self.request(listener, user, {"values": {"LLM_API_KEY": "try-admin"}})[0], 403)
        status, body = self.request(listener, "OWNER@example.org")
        self.assertEqual(status, 200)
        self.assertEqual(body["values"]["LLM_BASE_URL"], "https://first.example.org/v1")
        self.assertTrue(body["configured"]["LLM_API_KEY"])
        self.assertTrue(body["configured"]["NOTES_DESK_HERMES_API_KEY"])
        self.assertNotIn("old-llm-fixture-key", str(body))
        self.assertNotIn("old-hermes-fixture-key", str(body))

        self.assertEqual(self.request(listener, "owner@example.org", {}, content_type="text/plain")[0], 415)
        self.assertEqual(self.request(listener, "owner@example.org", {"values": {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "member@example.org"}})[0], 400)
        status, body = self.request(listener, "owner@example.org", {"values": {"GROQ_API_KEY": "new-groq-fixture-key"}})
        self.assertEqual(status, 200)
        self.assertTrue(body["configured"]["GROQ_API_KEY"])
        self.assertNotIn("new-groq-fixture-key", str(body))
        self.assertEqual(stat.S_IMODE((self.state / settings.SETTINGS_FILE).stat().st_mode), 0o600)
        self.assertEqual(self.env_file.read_text(), self.env_data)

    def test_url_change_requires_key_replacement_or_clear_and_never_replays_alias(self):
        owner = "owner@example.org"

        def save(values, clear=()):
            return settings.service_settings(owner, False, write=True, payload={"values": values, "clear": list(clear)})

        self.assertEqual(save({"LLM_BASE_URL": "https://first.example.org/other", "LLM_API_KEY": ""})[0], 409)
        self.assertEqual(save({"NOTES_DESK_HERMES_BASE_URL": "https://hermes.example.org/v1"})[0], 409)
        self.assertEqual(save({"LLM_BASE_URL": "https://second.example.org/v1"}, ["LLM_API_KEY"])[0], 200)
        cfg = settings.effective_settings(self.state, {**self.baseline, "OPENAI_API_KEY": "fallback-to-block"})
        self.assertEqual(cfg["LLM_API_KEY"], "")
        self.assertEqual(cfg["LLM_BASE_URL"], "https://second.example.org/v1")
        self.assertEqual(save({"NOTES_DESK_HERMES_BASE_URL": "https://hermes.example.org/v1",
                               "NOTES_DESK_HERMES_API_KEY": "replacement-hermes-fixture"})[0], 200)
        self.assertEqual(save({"NOTES_DESK_HERMES_API_KEY": ""})[0], 200)
        self.assertEqual(save({"LLM_API_KEY": "replacement-llm-fixture"})[0], 200)
        updated_env = {**self.baseline, "LLM_BASE_URL": "https://third.example.org/v1", "API_SERVER_KEY": "new-env-key"}
        cfg = settings.effective_settings(self.state, updated_env)
        self.assertEqual(cfg["LLM_API_KEY"], "replacement-llm-fixture")
        self.assertEqual(cfg["LLM_BASE_URL"], "https://second.example.org/v1")
        self.assertEqual(cfg["NOTES_DESK_HERMES_API_KEY"], "replacement-hermes-fixture")
        self.assertEqual(save({}, ["NOTES_DESK_HERMES_API_KEY"])[0], 200)
        cfg = settings.effective_settings(self.state, updated_env)
        self.assertEqual(cfg["NOTES_DESK_HERMES_API_KEY"], "")
        self.assertNotIn("API_SERVER_KEY", cfg)

    def test_legacy_sensitive_url_and_new_install_permissions(self):
        with patch.dict(os.environ, {"LLM_BASE_URL": "https://secret-user:secret-pass@example.org/v1",
                                     "NOTES_DESK_HERMES_BASE_URL": "http://example.org/v1?token=old-auth-key",
                                     "NOTES_DESK_SETTINGS_ADMIN_LOGIN": "operator@example.org"}):
            self.assertEqual(settings.service_settings("owner@example.org", False)[0], 403)
            status, result = settings.service_settings("operator@example.org", False)
            self.assertEqual(status, 200)
            self.assertEqual(result["values"]["LLM_BASE_URL"], "")
            self.assertEqual(result["values"]["NOTES_DESK_HERMES_BASE_URL"], "")
            self.assertNotIn("old-auth-key", str(result))
            self.assertNotIn("secret-pass", str(result))
        self.env_file.write_text("")
        self.assertEqual(settings.service_settings("owner@example.org", False)[0], 403)
        self.assertEqual(settings.service_settings("", True)[0], 200)
        status, _ = settings.service_settings("", True, write=True, payload={"values": {"LLM_BASE_URL": "https://x/?token=secrets"}})
        self.assertEqual(status, 400)

    def test_host_service_forwards_only_explicit_admin_identity_to_worker(self):
        completed = SimpleNamespace(returncode=0, stdout='[200,{"ok":true}]\n')
        with (
            patch.object(server, "CONTAINER_NAME", "fixture-container"),
            patch.object(server.subprocess, "run", return_value=completed) as worker,
        ):
            self.assertEqual(server._call_engine(settings.service_settings, "owner@example.org", False)[0], 200)
            self.assertFalse(any("SETTINGS_ADMIN_LOGIN=" in arg for arg in worker.call_args.args[0]))
            self.assertFalse(any("HERMES_TUTOR_LOGIN=" in arg for arg in worker.call_args.args[0]))
            with patch.dict(os.environ, {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "owner@example.org",
                                         "NOTES_DESK_HERMES_TUTOR_LOGIN": "hermes@example.org",
                                         "LLM_API_KEY": "example-secret"}):
                server._call_engine(settings.service_settings, "owner@example.org", False)
            command = worker.call_args.args[0]
            self.assertIn("NOTES_DESK_SETTINGS_ADMIN_LOGIN=owner@example.org", command)
            self.assertIn("NOTES_DESK_HERMES_TUTOR_LOGIN=hermes@example.org", command)
            self.assertFalse(any("example-secret" in arg for arg in command))

    def test_blank_process_credentials_retain_file_values_until_settings_clear(self):
        baseline = {**self.baseline, "GEMINI_API_KEY": "legacy-gemini", "GROQ_API_KEY": "legacy-groq"}
        self.env_file.write_text("".join(f"{key}={value}\n" for key, value in baseline.items()))
        with patch.dict(os.environ, dict.fromkeys(("OMNIROUTE_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"), "")):
            status, initial = settings.service_settings("owner@example.org", False)
            self.assertEqual(status, 200)
            self.assertTrue(all(initial["configured"][key] for key in ("LLM_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")))
            status, current = settings.service_settings(
                "owner@example.org", False, write=True, payload={"clear": ["LLM_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"]},
            )
            self.assertEqual(status, 200)
            self.assertFalse(any(current["configured"][key] for key in ("LLM_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")))

    def test_parallel_partial_writes_preserve_each_runtime_setting(self):
        owner = "owner@example.org"
        updates = {
            "NOTES_DESK_FAST_MODEL": "new-fast/model", "OPENAI_EMBEDDING_MODEL": "embed",
            "NOTES_DESK_JEV": "1", "NOTES_DESK_GOOGLE_MEET_DAYS": "90",
            "NOTES_DESK_GOOGLE_MEET_LIMIT": "45", "NOTES_DESK_GOOGLE_MEET_PROVIDER": "google",
        }
        with ThreadPoolExecutor(max_workers=len(updates)) as executor:
            results = executor.map(
                lambda pair: settings.service_settings(owner, False, write=True, payload={"values": dict([pair])}),
                updates.items(),
            )
            self.assertTrue(all(status == 200 for status, _ in results))
        current = settings.effective_settings(self.state, self.baseline)
        self.assertEqual({name: current[name] for name in updates}, updates)
        for name, value in (("NOTES_DESK_GOOGLE_MEET_LIMIT", "2001"), ("NOTES_DESK_GOOGLE_MEET_DAYS", "0"),
                            ("NOTES_DESK_JEV", "always"), ("NOTES_DESK_GOOGLE_MEET_SOURCE", "invalid")):
            status, _ = settings.service_settings(owner, False, write=True, payload={"values": {name: value}})
            self.assertEqual(status, 400)

    def test_composio_direct_meet_reader_uses_saved_credentials_and_supports_clear(self):
        owner = "owner@example.org"
        key = "secret-composio-fixture"
        configured = {
            "NOTES_DESK_GOOGLE_MEET_PROVIDER": "composio",
            "COMPOSIO_API_KEY": key,
            "NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID": "drive-account",
            "NOTES_DESK_COMPOSIO_DOCS_ACCOUNT_ID": "docs-account",
            "NOTES_DESK_COMPOSIO_MEET_ACCOUNT_ID": "meet-account",
            "NOTES_DESK_COMPOSIO_USER_ID": "synthetic-user",
        }
        status, body = settings.service_settings(owner, False, write=True, payload={"values": configured})
        self.assertEqual(status, 200)
        self.assertTrue(body["configured"]["COMPOSIO_API_KEY"])
        self.assertNotIn(key, str(body))
        self.assertEqual(body["values"]["NOTES_DESK_COMPOSIO_DOCS_ACCOUNT_ID"], "docs-account")

        def probe(_engine, reader, _args, _since, _stats, provider):
            self.assertEqual(provider, "composio")
            for service in ("drive", "docs", "meet"):
                self.assertEqual(reader(f"https://{service}.googleapis.com/v1/fixture", service), {"ok": True})

        with (
            patch.dict(os.environ, {"HERMES_HOME": str(self.stage)}),
            patch.object(google_meet_sync, "collect", side_effect=probe),
            patch.object(google_meet_sync, "remote_json", return_value={"status": 200, "data": {"ok": True}}) as upstream,
            patch("builtins.print") as printed,
        ):
            self.assertEqual(google_meet_sync.main(["--check"]), 0)
            self.assertEqual(json.loads(printed.call_args.args[0])["provider"], "composio")
        for request, service in zip(upstream.call_args_list, ("drive", "docs", "meet"), strict=True):
            self.assertEqual(request.args[0], "https://backend.composio.dev/api/v3.1/tools/execute/proxy")
            self.assertEqual(request.kwargs["headers"], {"x-api-key": key})
            self.assertEqual(request.kwargs["body"], {
                "connected_account_id": f"{service}-account", "user_id": "synthetic-user",
                "method": "GET", "endpoint": f"https://{service}.googleapis.com/v1/fixture",
            })

        clear = {"clear": ["COMPOSIO_API_KEY", "NOTES_DESK_COMPOSIO_DOCS_ACCOUNT_ID", "NOTES_DESK_COMPOSIO_USER_ID"]}
        with patch.dict(os.environ, {"COMPOSIO_API_KEY": "legacy-composio-fixture", "NOTES_DESK_COMPOSIO_USER_ID": "legacy-id"}):
            status, body = settings.service_settings(owner, False, write=True, payload=clear)
            runtime = engine.runtime_config()
        self.assertEqual(status, 200)
        self.assertFalse(body["configured"]["COMPOSIO_API_KEY"])
        self.assertEqual(runtime["COMPOSIO_API_KEY"], "")
        self.assertEqual(runtime["NOTES_DESK_COMPOSIO_DOCS_ACCOUNT_ID"], "")
        self.assertEqual(runtime["NOTES_DESK_COMPOSIO_USER_ID"], "")
        self.assertEqual(runtime["NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID"], "drive-account")
