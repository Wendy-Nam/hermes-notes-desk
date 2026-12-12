import json
import os
import stat
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import connection_settings as settings
import monid_client  # noqa: F401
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

    def request(self, listener, login=None, payload=None, *, content_type="application/json", probe=False, discover=False):
        url = f"http://127.0.0.1:{listener.server_port}/api/settings/connections"
        if probe:
            url += "/test"
        elif discover:
            url += "/models"
        headers = {"Content-Type": content_type}
        if content_type != "application/json":
            headers["Sec-Fetch-Site"] = "same-origin"
        if login is not None:
            headers["Tailscale-User-Login"] = login
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(url, data=body, headers=headers,
                          method="POST" if probe or discover else ("PUT" if body is not None else "GET"))
        try:
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def listen(self, handler):
        listener = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        return listener

    def probe_fixture(self, reply, status=200, headers=None, delay=0):
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers, body))
                time.sleep(delay)
                self.send_response(status)
                for name, value in (headers or {"Content-Type": "application/json; charset=UTF-8"}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                try:
                    self.wfile.write(reply)
                except BrokenPipeError:
                    pass

            def log_message(self, *_args):
                pass

        listener = self.listen(Provider)
        return f"http://127.0.0.1:{listener.server_port}/v1", requests

    def model_fixture(self, reply_to):
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers))
                status, reply, headers = reply_to(self.path)
                payload = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except BrokenPipeError:
                    pass

            def log_message(self, *_args):
                pass

        listener = self.listen(Provider)
        return f"http://127.0.0.1:{listener.server_port}/v1", requests

    def test_public_jev_permission_matches_explicit_installation_policy_on_form_save(self):
        for raw, public in (("false", "0"), ("yes", "1"), ("true", "1"), ("", "inherit")):
            with self.subTest(raw=raw):
                baseline = {"NOTES_DESK_JEV_PRIVATE": raw}
                selected = settings._public_settings(settings._resolve(baseline, {}))["values"]["NOTES_DESK_JEV_PRIVATE"]
                self.assertEqual(selected, public)
                result = settings._patch_settings(self.state, baseline, {"values": {"PLAUD_LANG": "en"}})
                self.assertEqual(result["values"]["NOTES_DESK_JEV_PRIVATE"], public)

    def test_jev_draft_probe_key_rotation_and_clear(self):
        login = "owner@example.org"
        listener = self.listen(server.NotesHandler)
        draft = {"provider": "jev", "values": {"JEV_API_KEY": "sample-candidate"}}
        with patch("notes_jev.probe_connection", return_value={"provider": "Jev"}) as probe:
            self.assertEqual(self.request(listener, login, draft, probe=True)[0], 200)
            probe.assert_called_once_with("sample-candidate")
            self.assertFalse((self.state / settings.SETTINGS_FILE).exists())
        for key in ("test-first", "test-second"):
            status, public = self.request(listener, login, {"values": {"JEV_API_KEY": key}})
            self.assertEqual(status, 200)
            self.assertTrue(public["configured"]["JEV_API_KEY"])
            self.assertNotIn(key, json.dumps(public))
        self.assertEqual(engine.runtime_config()["JEV_API_KEY"], "test-second")
        self.request(listener, login, {"clear": ["JEV_API_KEY"]})
        self.assertFalse(self.request(listener, login)[1]["configured"]["JEV_API_KEY"])
        self.assertEqual(self.request(listener, login, {"provider": "jev"}, probe=True)[0], 400)

    def test_gemini_probes_draft_and_stored_keys_without_disclosing_them(self):
        owner = "owner@example.org"
        old_key, new_key = "old-gemini-fixture", "new-gemini-fixture"
        self.env_file.write_text(self.env_data + f"GEMINI_API_KEY={old_key}\n")
        endpoint, calls = self.model_fixture(lambda path: (200, {"models": [{"name": new_key}]}, {}))
        listener = self.listen(server.NotesHandler)
        draft = {"provider": "gemini", "values": {"GEMINI_API_KEY": f" {new_key} "}}
        stored = {"provider": "gemini"}
        with patch.object(settings, "_GEMINI_API_URL", endpoint):
            self.assertEqual(self.request(listener, "member@example.org", draft, probe=True)[0], 403)
            self.assertFalse(calls)
            status, reply = self.request(listener, owner, draft, probe=True)
            self.assertEqual(status, 200)
            self.assertNotIn(new_key, json.dumps(reply))
            self.assertFalse((self.state / settings.SETTINGS_FILE).exists())
            self.assertEqual(self.request(listener, owner, stored, probe=True)[0], 200)
            self.assertEqual([h["x-goog-api-key"] for _, h in calls], [new_key, old_key])
            for path, headers in calls:
                self.assertEqual(path, "/v1/models?pageSize=1")
                self.assertIsNone(headers["Authorization"])
            status, public = self.request(listener, owner, {"values": {"GEMINI_API_KEY": new_key}})
            self.assertEqual(status, 200)
            self.assertTrue(public["configured"]["GEMINI_API_KEY"])
            self.assertNotIn(new_key, json.dumps(public))
            self.assertEqual(engine.runtime_config()["GEMINI_API_KEY"], new_key)
            self.assertEqual(self.request(listener, owner, {"clear": ["GEMINI_API_KEY"]})[0], 200)
            self.assertEqual(self.request(listener, owner, stored, probe=True)[0], 400)
            self.assertFalse(self.request(listener, owner)[1]["configured"]["GEMINI_API_KEY"])
            self.assertEqual(len(calls), 2)

    def test_gemini_probe_hides_provider_error_body_and_disallows_extra_settings(self):
        key = "invalid-gemini-fixture"
        endpoint, calls = self.model_fixture(lambda path: (400, {"error": key}, {}))
        listener = self.listen(server.NotesHandler)
        payload = {"provider": "gemini", "values": {"GEMINI_API_KEY": key}}
        owner = "owner@example.org"
        with patch.object(settings, "_GEMINI_API_URL", endpoint):
            status, reply = self.request(listener, owner, payload, probe=True)
            self.assertEqual(status, 502)
            self.assertNotIn(key, json.dumps(reply))
            self.assertIn("Gemini API", reply["error"])
            payload["values"]["LLM_BASE_URL"] = "https://example.org/v1"
            self.assertEqual(self.request(listener, owner, payload, probe=True)[0], 400)
            self.assertEqual(len(calls), 1)

    def test_monid_secret_masking_enabled_flag_and_clear(self):
        owner = "owner@example.org"
        key = "monid-fixture-key"
        listener = self.listen(server.NotesHandler)
        status, public = self.request(listener, owner, {"values": {
            "MONID_API_KEY": key, "NOTES_DESK_MONID_ENABLED": "1",
        }})
        self.assertEqual(status, 200)
        self.assertTrue(public["configured"]["MONID_API_KEY"])
        self.assertEqual(public["values"]["NOTES_DESK_MONID_ENABLED"], "1")
        self.assertNotIn(key, json.dumps(public))
        runtime = engine.runtime_config()
        self.assertEqual(runtime["MONID_API_KEY"], key)
        self.assertEqual(runtime["NOTES_DESK_MONID_ENABLED"], "1")
        self.assertEqual(self.request(listener, owner, {"values": {"NOTES_DESK_MONID_ENABLED": "2"}})[0], 400)
        status, public = self.request(listener, owner, {"clear": ["MONID_API_KEY"]})
        self.assertEqual(status, 200)
        self.assertFalse(public["configured"]["MONID_API_KEY"])
        self.assertNotIn(key, json.dumps(public))
        self.assertEqual(engine.runtime_config()["MONID_API_KEY"], "")

    def test_monid_probes_draft_and_stored_keys_without_disclosing_them(self):
        owner = "owner@example.org"
        old_key, new_key = "old-monid-fixture", "new-monid-fixture"
        self.env_file.write_text(self.env_data + f"MONID_API_KEY={old_key}\n")
        listener = self.listen(server.NotesHandler)
        draft = {"provider": "monid", "values": {
            "MONID_API_KEY": f" {new_key} ", "NOTES_DESK_MONID_ENABLED": "1",
        }}
        with patch("monid_client.probe", return_value=True) as probe:
            self.assertEqual(self.request(listener, "member@example.org", draft, probe=True)[0], 403)
            probe.assert_not_called()
            status, reply = self.request(listener, owner, draft, probe=True)
            self.assertEqual(status, 200)
            self.assertEqual(reply["provider"], "monid")
            self.assertNotIn(new_key, json.dumps(reply))
            self.assertFalse((self.state / settings.SETTINGS_FILE).exists())
            self.assertEqual(self.request(listener, owner, {"provider": "monid"}, probe=True)[0], 200)
            self.assertEqual([call.args[0] for call in probe.call_args_list], [new_key, old_key])
        status, public = self.request(listener, owner, {"values": {"MONID_API_KEY": new_key}})
        self.assertEqual(status, 200)
        self.assertTrue(public["configured"]["MONID_API_KEY"])
        self.assertNotIn(new_key, json.dumps(public))
        self.assertEqual(engine.runtime_config()["MONID_API_KEY"], new_key)
        with patch("monid_client.probe", return_value=True) as probe:
            self.assertEqual(self.request(listener, owner, {"provider": "monid"}, probe=True)[0], 200)
            probe.assert_called_once_with(new_key)
        self.assertEqual(self.request(listener, owner, {"clear": ["MONID_API_KEY"]})[0], 200)
        with patch("monid_client.probe", return_value=True) as probe:
            self.assertEqual(self.request(listener, owner, {"provider": "monid"}, probe=True)[0], 400)
            probe.assert_not_called()
        self.assertFalse(self.request(listener, owner)[1]["configured"]["MONID_API_KEY"])

    def test_monid_probe_rejects_extra_fields_and_hides_failure(self):
        key = "invalid-monid-fixture"
        listener = self.listen(server.NotesHandler)
        owner = "owner@example.org"
        payload = {"provider": "monid", "values": {"MONID_API_KEY": key}}
        with patch("monid_client.probe", return_value=False) as probe:
            status, reply = self.request(listener, owner, payload, probe=True)
            self.assertEqual(status, 502)
            self.assertIn("Monid", reply["error"])
            self.assertNotIn(key, json.dumps(reply))
            probe.assert_called_once_with(key)
            extra = {"provider": "monid", "values": {"MONID_API_KEY": key, "LLM_BASE_URL": "https://example.org/v1"}}
            self.assertEqual(self.request(listener, owner, extra, probe=True)[0], 400)
            self.assertEqual(probe.call_count, 1)
            with_model = {**payload, "model_field": "NOTES_DESK_MONID_ENABLED"}
            self.assertEqual(self.request(listener, owner, with_model, probe=True)[0], 400)
            self.assertEqual(probe.call_count, 1)
            enabled = {"provider": "monid", "values": {"MONID_API_KEY": key, "NOTES_DESK_MONID_ENABLED": "1"}}
            self.assertEqual(self.request(listener, owner, enabled, probe=True)[0], 502)
            self.assertEqual(probe.call_count, 2)

    def test_image_provider_defaults_to_omniroute_through_model_api(self):
        config = settings._resolve(self.baseline, {})
        self.assertEqual(config["NOTES_DESK_IMAGE_PROVIDER"], "omniroute")
        resolved = settings.resolved_image_connection(config)
        self.assertEqual(resolved, {
            "provider": "omniroute",
            "base_url": "https://first.example.org/v1",
            "api_key": "old-llm-fixture-key",
            "model": "gpt-image-2",
        })
        bogus = settings.resolved_image_connection({**config, "NOTES_DESK_IMAGE_PROVIDER": "bogus"})
        self.assertEqual(bogus["provider"], "omniroute")
        self.assertEqual(bogus["base_url"], resolved["base_url"])
        public = settings._public_settings(config)
        self.assertEqual(public["values"]["NOTES_DESK_IMAGE_PROVIDER"], "omniroute")
        self.assertEqual(public["values"]["NOTES_DESK_IMAGE_BASE_URL"], "")
        self.assertFalse(public["configured"]["NOTES_DESK_IMAGE_API_KEY"])
        self.assertNotIn("old-llm-fixture-key", json.dumps(public))

    def test_image_custom_provider_masks_secret_and_binds_key_to_base(self):
        owner = "owner@example.org"
        key = "image-fixture-key"
        listener = self.listen(server.NotesHandler)
        status, public = self.request(listener, owner, {"values": {
            "NOTES_DESK_IMAGE_PROVIDER": "custom",
            "NOTES_DESK_IMAGE_BASE_URL": "https://images.example.org/v1",
            "NOTES_DESK_IMAGE_API_KEY": key,
            "NOTES_DESK_IMAGE_MODEL": "custom-image-model",
        }})
        self.assertEqual(status, 200)
        self.assertEqual(public["values"]["NOTES_DESK_IMAGE_PROVIDER"], "custom")
        self.assertEqual(public["values"]["NOTES_DESK_IMAGE_BASE_URL"], "https://images.example.org/v1")
        self.assertEqual(public["values"]["NOTES_DESK_IMAGE_MODEL"], "custom-image-model")
        self.assertTrue(public["configured"]["NOTES_DESK_IMAGE_API_KEY"])
        self.assertNotIn(key, json.dumps(public))
        resolved = settings.resolved_image_connection(engine.runtime_config())
        self.assertEqual(resolved, {
            "provider": "custom",
            "base_url": "https://images.example.org/v1",
            "api_key": key,
            "model": "custom-image-model",
        })
        status, reply = self.request(listener, owner, {"values": {
            "NOTES_DESK_IMAGE_BASE_URL": "https://other-images.example.org/v1",
        }})
        self.assertEqual(status, 409)
        self.assertNotIn(key, json.dumps(reply))
        status, public = self.request(listener, owner, {"clear": ["NOTES_DESK_IMAGE_API_KEY"]})
        self.assertEqual(status, 200)
        self.assertFalse(public["configured"]["NOTES_DESK_IMAGE_API_KEY"])
        self.assertEqual(settings.resolved_image_connection(engine.runtime_config())["api_key"], "")
        self.assertEqual(self.request(listener, owner, {"values": {
            "NOTES_DESK_IMAGE_BASE_URL": "https://other-images.example.org/v1",
        }})[0], 200)

    def test_image_probe_omniroute_reports_configured_base_without_http(self):
        endpoint, calls = self.model_fixture(lambda path: (200, {"data": [{"id": "unused"}]}, {}))
        listener = self.listen(server.NotesHandler)
        owner = "owner@example.org"
        payload = {"provider": "image", "values": {
            "NOTES_DESK_IMAGE_PROVIDER": "omniroute", "NOTES_DESK_IMAGE_MODEL": "gpt-image-2",
        }}
        status, reply = self.request(listener, owner, payload, probe=True)
        self.assertEqual(status, 200)
        self.assertEqual((reply["provider"], reply["image_provider"]), ("image", "omniroute"))
        self.assertEqual(calls, [])
        self.assertEqual(endpoint.startswith("http://127.0.0.1:"), True)
        payload["values"]["LLM_BASE_URL"] = "https://example.org/v1"
        self.assertEqual(self.request(listener, owner, payload, probe=True)[0], 400)
        self.assertEqual(calls, [])
        self.assertEqual(self.request(listener, owner,
                                       {"provider": "image", "model_field": "NOTES_DESK_IMAGE_MODEL"},
                                       probe=True)[0], 400)
        self.assertEqual(calls, [])

    def test_image_probe_custom_uses_draft_then_stored_key_without_leaking(self):
        owner = "owner@example.org"
        draft_key = "draft-image-fixture-key"
        addr, calls = self.model_fixture(lambda path: (200, {"data": [{"id": "custom-image-model"}]}, {}))
        listener = self.listen(server.NotesHandler)
        draft = {"provider": "image", "values": {
            "NOTES_DESK_IMAGE_PROVIDER": "custom",
            "NOTES_DESK_IMAGE_BASE_URL": addr,
            "NOTES_DESK_IMAGE_API_KEY": draft_key,
            "NOTES_DESK_IMAGE_MODEL": "custom-image-model",
        }}
        self.assertEqual(self.request(listener, "member@example.org", draft, probe=True)[0], 403)
        self.assertEqual(calls, [])
        status, reply = self.request(listener, owner, draft, probe=True)
        self.assertEqual(status, 200)
        self.assertEqual((reply["provider"], reply["image_provider"]), ("image", "custom"))
        self.assertNotIn(draft_key, json.dumps(reply))
        self.assertFalse((self.state / settings.SETTINGS_FILE).exists())
        self.assertEqual([(path, headers.get("Authorization")) for path, headers in calls],
                         [("/v1/models", f"Bearer {draft_key}")])
        status, public = self.request(listener, owner, {"values": draft["values"]})
        self.assertEqual(status, 200)
        self.assertTrue(public["configured"]["NOTES_DESK_IMAGE_API_KEY"])
        self.assertNotIn(draft_key, json.dumps(public))
        status, reply = self.request(listener, owner, {"provider": "image"}, probe=True)
        self.assertEqual(status, 200)
        self.assertEqual(calls[-1][1].get("Authorization"), f"Bearer {draft_key}")
        other_addr, other_calls = self.model_fixture(lambda path: (200, {"data": []}, {}))
        status, reply = self.request(listener, owner, {"provider": "image", "values": {
            "NOTES_DESK_IMAGE_PROVIDER": "custom", "NOTES_DESK_IMAGE_BASE_URL": other_addr,
        }}, probe=True)
        self.assertEqual(status, 409)
        self.assertNotIn(draft_key, json.dumps(reply))
        self.assertEqual(other_calls, [])

    def test_image_probe_custom_failure_hides_key_and_rejects_bad_models(self):
        owner = "owner@example.org"
        key = "invalid-image-fixture-key"
        cases = (
            ((401, {"error": key}, {}), 502, "이미지 API에 연결하지 못했습니다"),
            ((200, {"unsupported": True}, {}), 502, "모델 목록을 받지 못했습니다"),
        )
        for fixture_reply, expected, fragment in cases:
            with self.subTest(fragment=fragment):
                addr, calls = self.model_fixture(lambda path, reply=fixture_reply: reply)
                listener = self.listen(server.NotesHandler)
                payload = {"provider": "image", "values": {
                    "NOTES_DESK_IMAGE_PROVIDER": "custom",
                    "NOTES_DESK_IMAGE_BASE_URL": addr,
                    "NOTES_DESK_IMAGE_API_KEY": key,
                }}
                status, reply = self.request(listener, owner, payload, probe=True)
                self.assertEqual(status, expected)
                self.assertIn(fragment, reply["error"])
                self.assertNotIn(key, json.dumps(reply))
                self.assertEqual(len(calls), 1)
                extra = {"provider": "image", "values": {**payload["values"], "GEMINI_API_KEY": key}}
                self.assertEqual(self.request(listener, owner, extra, probe=True)[0], 400)
                self.assertEqual(len(calls), 1)

    def test_model_discovery_follows_only_opaque_pagination_and_masks_credentials(self):
        key = "actual-candidate-fixture-key"

        def respond(path):
            if path == "/v1/models":
                return 200, {"data": [{"id": "vendor/한국어"}, {"id": "x-model"}, {"id": key},
                                        {"id": "old-llm-fixture-key"}, {"id": 20}, {"id": "line\nfeed"}],
                             "has_more": True, "last_id": "opaque/다음?x=1",
                             "next": "https://example.org/sensitive"}, {}
            return 200, {"data": [{"id": "x-model"}, {"id": "other vendor model"}],
                         "has_more": True, "next_cursor": "https://example.org/tampered"}, {}

        addr, calls = self.model_fixture(respond)
        web = self.listen(server.NotesHandler)
        body = {"provider": "model", "values": {"LLM_BASE_URL": addr, "LLM_API_KEY": key}}
        self.assertEqual(self.request(web, "guest@example.org", body, discover=True)[0], 403)
        self.assertEqual(calls, [])
        status, result = self.request(web, "owner@example.org", body, discover=True)
        self.assertEqual((status, result["provider"], result["models"]),
                         (200, "model", ["vendor/한국어", "x-model", "other vendor model"]))
        self.assertEqual([path for path, _ in calls], ["/v1/models", "/v1/models?after=opaque%2F%EB%8B%A4%EC%9D%8C%3Fx%3D1"])
        self.assertTrue(all(headers["Authorization"] == f"Bearer {key}" for _, headers in calls))
        self.assertFalse(self.state.exists())

    def test_model_discovery_checks_current_draft_and_bound_hermes_account(self):
        addr, calls = self.model_fixture(lambda path: (200, {"data": [{"id": "연습튜터"}]}, {}))
        web = self.listen(server.NotesHandler)
        owner = "owner@example.org"
        body = {"provider": "model", "values": {"LLM_BASE_URL": addr}}
        self.assertEqual(self.request(web, owner, body, discover=True)[0], 409)
        self.assertEqual(calls, [])
        status, result = self.request(web, owner, {**body, "clear": ["LLM_API_KEY"]}, discover=True)
        self.assertEqual((status, result["models"]), (200, ["연습튜터"]))
        self.assertNotIn("Authorization", calls[-1][1])
        body = {"provider": "hermes", "values": {"NOTES_DESK_HERMES_BASE_URL": addr}}
        with patch.dict(os.environ, {"NOTES_DESK_HERMES_BASE_URL": addr, "NOTES_DESK_HERMES_API_KEY": "bound-hermes-key"}):
            status, result = self.request(web, owner, body, discover=True)
            self.assertEqual((status, result["models"], result["provider"]), (200, ["연습튜터"], "hermes"))
            self.assertEqual(calls[-1][1]["Authorization"], "Bearer bound-hermes-key")
            history = list(calls)
            with patch.dict(os.environ, {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "operator@example.org"}):
                self.assertEqual(self.request(web, "operator@example.org", body, discover=True)[0], 403)
            self.assertEqual(history, calls)
        self.assertFalse(self.state.exists())

    def test_model_discovery_accepts_large_catalog_metadata_and_flags_a_capped_list(self):
        data = [{"id": f"model-{index}", "description": "large provider catalog metadata " * 14}
                for index in range(11_046)]
        self.assertGreater(len(json.dumps({"data": data}).encode()), 5_000_000)
        addr, calls = self.model_fixture(lambda path: (200, {"data": data}, {}))
        web = self.listen(server.NotesHandler)
        body = {"provider": "model", "values": {"LLM_BASE_URL": addr, "LLM_API_KEY": "catalog-fixture-key"}}
        status, result = self.request(web, "owner@example.org", body, discover=True)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"ok": True, "provider": "model", "models": [row["id"] for row in data]})
        with patch.object(settings, "_MODELS_MAX_RESULTS", 512):
            status, result = self.request(web, "owner@example.org", body, discover=True)
        self.assertEqual(status, 200)
        self.assertEqual(result["models"], [f"model-{index}" for index in range(512)])
        self.assertTrue(result["truncated"])
        with patch.object(settings, "_MODELS_MAX_RESULT_BYTES", 22):
            status, result = self.request(web, "owner@example.org", body, discover=True)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"ok": True, "provider": "model", "models": ["model-0", "model-1"], "truncated": True})
        self.assertEqual([path for path, _ in calls], ["/v1/models"] * 3)

    def test_model_discovery_leaves_manual_input_available_on_provider_errors(self):
        web = self.listen(server.NotesHandler)
        target, redirected = self.model_fixture(lambda path: (200, {"data": [{"id": "leaked"}]}, {}))
        cases = (
            (302, {}, {"Location": target + "/models"}, 1024, 502),
            (401, {"error": "credential-fixture"}, {}, 1024, 502),
            (200, {"unsupported": True}, {}, 1024, 502),
            (200, {"data": [{"id": "big" * 240}]}, {}, 64, 502),
            (200, {"data": []}, {}, 1024, 200),
        )
        for code, document, headers, max_bytes, expected in cases:
            with self.subTest(code=code, document=document, max_bytes=max_bytes):
                addr, calls = self.model_fixture(lambda path: (code, document, headers))
                body = {"provider": "model", "values": {"LLM_BASE_URL": addr, "LLM_API_KEY": "credential-fixture"}}
                with patch.object(settings, "_MODELS_MAX_BYTES", max_bytes):
                    status, result = self.request(web, "owner@example.org", body, discover=True)
                self.assertEqual(status, expected)
                self.assertEqual(len(calls), 1)
                if expected == 502:
                    self.assertIn("직접 입력", result["error"])
                    self.assertNotIn("credential-fixture", str(result))
                else:
                    self.assertEqual(result["models"], [])
        self.assertEqual(redirected, [])

    def test_saved_base_model_only_changes_inherited_detail_and_deep_tiers(self):
        owner = "owner@example.org"
        status, _ = settings.service_settings(owner, False, write=True,
                                               payload={"values": {"NOTES_DESK_FAST_MODEL": "selected-base"}})
        self.assertEqual(status, 200)
        runtime = engine.runtime_config()
        for tier in ("DETAIL", "DEEP"):
            self.assertEqual(runtime[f"NOTES_DESK_{tier}_MODEL"], "selected-base")
        for tier in ("VISION", "IMAGE"):
            name = f"NOTES_DESK_{tier}_MODEL"
            self.assertEqual(runtime[name], settings.DEFAULTS[name])
        # Explicit legacy installation tiers and previously saved tier choices stay independent.
        explicit = settings.DEFAULTS["NOTES_DESK_FAST_MODEL"]
        with patch.dict(os.environ, {"NOTES_DESK_DETAIL_MODEL": explicit}):
            self.assertEqual(engine.runtime_config()["NOTES_DESK_DETAIL_MODEL"], explicit)
            status, _ = settings.service_settings(owner, False, write=True,
                                                   payload={"values": {"NOTES_DESK_DEEP_MODEL": "saved-deep"}})
            self.assertEqual(status, 200)
            status, _ = settings.service_settings(owner, False, write=True,
                                                   payload={"values": {"NOTES_DESK_FAST_MODEL": "new-base"}})
            self.assertEqual(status, 200)
            runtime = engine.runtime_config()
            self.assertEqual((runtime["NOTES_DESK_DETAIL_MODEL"], runtime["NOTES_DESK_DEEP_MODEL"]),
                             (explicit, "saved-deep"))

    def test_model_probe_uses_exact_draft_stream_model_redacts_response_and_never_saves(self):
        sse = (
            'data: {"model":"reported-model","choices":[{"delta":{"content":"draft-key-value"}}]}\n\n'
            'data: {"model":"reported-model","choices":[{"delta":{"content":" old-llm-fixture-key 응답."}}]}\n\n'
            'data: [DONE]\n\n'
        ).encode()
        addr, provider_calls = self.probe_fixture(sse, headers={"Content-Type": "text/event-stream"})
        listener = self.listen(server.NotesHandler)
        selected = "NOTES_DESK_DETAIL_MODEL"
        body = {"provider": "model", "model_field": selected, "values": {
            "LLM_BASE_URL": addr, "LLM_API_KEY": "draft-key-value", selected: "target-model",
        }}
        self.assertEqual(self.request(listener, "unbound@example.org", body, probe=True)[0], 403)
        self.assertEqual(self.request(listener, "owner@example.org", body, probe=True, content_type="text/plain")[0], 415)
        self.assertEqual(provider_calls, [])
        status, result = self.request(listener, "owner@example.org", body, probe=True)
        self.assertEqual(status, 200)
        self.assertEqual((result["model"], result["response_model"]), ("target-model", "reported-model"))
        self.assertIn("[가림]", result["reply"])
        self.assertNotIn("old-llm-fixture-key", str(result))
        self.assertNotIn("draft-key-value", str(result))
        self.assertEqual(len(provider_calls), 1)
        path, headers, payload = provider_calls[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer draft-key-value")
        self.assertEqual((payload["model"], payload["stream"]), ("target-model", True))
        self.assertEqual(len(payload["messages"]), 1)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.env_file.read_text(), self.env_data)

    def test_probe_blocks_stale_endpoint_key_and_honors_clear_without_writing(self):
        addr, provider_calls = self.probe_fixture(b'{"choices":[{"message":{"content":"Connection OK"}}]}')
        listener = self.listen(server.NotesHandler)
        owner = "owner@example.org"
        self.assertEqual(self.request(listener, owner, {"values": {"LLM_BASE_URL": "https://other.example.org/v1",
                                                                   "LLM_API_KEY": "new-operator-key"}})[0], 200)
        saved = (self.state / settings.SETTINGS_FILE).read_bytes()
        body = {"provider": "model", "values": {"LLM_BASE_URL": addr, "LLM_API_KEY": ""}}
        self.assertEqual(self.request(listener, owner, body, probe=True)[0], 409)
        self.assertEqual(self.request(listener, owner, {"provider": "model", "values": {}}, probe=True)[0], 400)
        self.assertEqual(provider_calls, [])
        status, result = self.request(listener, owner, {**body, "clear": ["LLM_API_KEY"]}, probe=True)
        self.assertEqual((status, result["reply"]), (200, "Connection OK"))
        self.assertNotIn("Authorization", provider_calls[0][1])
        self.assertEqual((self.state / settings.SETTINGS_FILE).read_bytes(), saved)

    def test_hermes_probe_requires_fresh_key_for_a_different_operator_and_isolates_session(self):
        response = b'{"model":"native-model","choices":[{"message":{"content":"Hermes test OK"}}]}'
        addr, provider_calls = self.probe_fixture(response)
        listener = self.listen(server.NotesHandler)
        env = {"NOTES_DESK_SETTINGS_ADMIN_LOGIN": "operator@example.org", "NOTES_DESK_HERMES_BASE_URL": addr,
               "NOTES_DESK_HERMES_API_KEY": "inherited-private-key"}
        body = {"provider": "hermes", "values": {"NOTES_DESK_HERMES_BASE_URL": addr, "NOTES_DESK_HERMES_MODEL": "hermes-demo"}}
        with patch.dict(os.environ, env):
            self.assertEqual(self.request(listener, "operator@example.org", body, probe=True)[0], 403)
            self.assertEqual(provider_calls, [])
            body["values"]["NOTES_DESK_HERMES_API_KEY"] = "candidate-key"
            for _ in range(2):
                status, result = self.request(listener, "operator@example.org", body, probe=True)
                self.assertEqual((status, result["model"], result["response_model"]), (200, "hermes-demo", "native-model"))
        sessions = []
        for _, headers, payload in provider_calls:
            self.assertEqual(headers["Authorization"], "Bearer candidate-key")
            sessions.append(headers["X-Hermes-Session-Id"])
            self.assertNotIn("X-Hermes-Session-Key", headers)
            self.assertFalse(payload["stream"])
            self.assertFalse(payload["store"])
        self.assertEqual(len(set(sessions)), 2)
        self.assertTrue(all(session.startswith("notes-desk-probe-") for session in sessions))
        self.assertFalse(self.state.exists())

        failing, _ = self.probe_fixture(response, headers={"Content-Type": "application/json",
                                                            "X-Hermes-Completed": "false"})
        body["values"]["NOTES_DESK_HERMES_BASE_URL"] = failing
        status, result = self.request(listener, "owner@example.org", body, probe=True)
        self.assertEqual(status, 502)
        self.assertNotIn("Hermes test OK", str(result))

    def test_probe_rejects_redirect_incomplete_response_invalid_auth_and_timeout(self):
        listener = self.listen(server.NotesHandler)
        target, redirected = self.probe_fixture(b'{"choices":[{"message":{"content":"unexpected redirect"}}]}')
        cases = (
            (b"", 307, {"Location": target + "/chat/completions"}, 0, 502),
            (b'{"error":"secret candidate-key"}', 401, None, 0, 502),
            (b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n', 200,
             {"Content-Type": "text/event-stream"}, 0, 502),
            (b'{"choices":[{"message":{"content":"provider response"}}]}', 200, None, 0.3, 504),
        )
        for response, code, headers, delay, expected in cases:
            with self.subTest(code=code, headers=headers, delay=delay):
                address, requests = self.probe_fixture(response, code, headers, delay)
                draft = {"provider": "model", "values": {"LLM_BASE_URL": address, "LLM_API_KEY": "candidate-key"}}
                with patch.object(settings, "_PROBE_TIMEOUT", 0.15 if delay else 1):
                    status, result = self.request(listener, "owner@example.org", draft, probe=True)
                self.assertEqual(status, expected, result)
                self.assertNotIn("candidate-key", str(result))
                self.assertEqual(len(requests), 1)
        self.assertEqual(redirected, [])
        self.assertFalse(self.state.exists())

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


class AiConnectionTabsMarkupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent.parent
        cls.index = (root / "index.html").read_text(encoding="utf-8")

    def test_ai_connection_tabs_are_seven_with_merged_gemini_image_label(self):
        start = self.index.index("const aiConnectionTabs = [")
        tabs = self.index[start:self.index.index("];", start)]
        expected = [
            '["tutor", "튜터"]',
            '["model", "모델 연결"]',
            '["gemini", "영상/이미지"]',
            '["youtube", "크롤링"]',
            '["advanced", "고급"]',
        ]
        positions = [tabs.index(entry) for entry in expected]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(tabs.count('["'), 5)
        self.assertNotIn('["monid",', tabs)
        self.assertNotIn('["image",', tabs)
        self.assertNotIn('["hermes",', tabs)
        self.assertNotIn('["jev",', tabs)
        self.assertNotIn('id="connectionTutorBackend"', self.index)

    def test_gemini_and_image_sections_share_one_panel(self):
        self.assertEqual(self.index.count('data-ai-panel="gemini"'), 1)
        self.assertNotIn('data-ai-panel="image"', self.index)
        self.assertLess(self.index.index('id="geminiConnection"'), self.index.index('id="imageConnection"'))
        self.assertIn('renderGeminiConnection(card.querySelector("#geminiConnection"), data);', self.index)
        self.assertIn('renderImageConnection(card.querySelector("#imageConnection"), data);', self.index)
        # Main form is hidden only for the merged 영상/이미지 tab; the crawling
        # (youtube) tab keeps the form visible exactly as before.
        self.assertIn('toggleAttribute("hidden", selected === "gemini")', self.index)
        self.assertIn('(selected === "model" && key === "hermes")', self.index)
        self.assertIn('(selected === "advanced" && key === "jev")', self.index)
        self.assertNotIn('selected === "monid"', self.index)
        self.assertNotIn('selected === "youtube"', self.index)

    def test_monid_section_lives_inside_crawling_panel(self):
        start = self.index.index("function connectionYoutubeMarkup")
        end = self.index.index("function connectionAdvancedMarkup", start)
        youtube = self.index[start:end]
        self.assertIn('data-ai-panel="youtube"', youtube)
        self.assertIn("Monid (소셜 수집)", youtube)
        self.assertIn('id="monidConnection"', youtube)
        self.assertNotIn('data-ai-panel="monid"', self.index)
        self.assertIn('renderMonidConnection(card.querySelector("#monidConnection"), data);', self.index)
