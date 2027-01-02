import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import DEFAULT, patch

import server


class ServerSecurityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.item_dir = directory / "sample"
        self.item_dir.mkdir()
        self.body_methods = []
        body_methods = self.body_methods

        class RecordingHandler(server.NotesHandler):
            def read_json_body(self, *args, **kwargs):
                body_methods.append(self.command)
                return super().read_json_body(*args, **kwargs)

            def log_message(self, *_):
                pass

        configuration = patch.multiple(
            server, ALLOW_LOCALHOST=True, ALLOWED_LOGINS_FILE=directory / "allowed-logins",
            BASE_PATH="/notes", PUBLIC_ORIGIN=None,
        )
        configuration.start()
        self.addCleanup(configuration.stop)
        self.engine = patch.multiple(
            server.ne, ITEMS_DIR=directory, item_available=lambda item: item == "sample",
            set_workspace_preferences=DEFAULT, save_local_glossary=DEFAULT, delete_visual=DEFAULT,
        )
        self.mutations = self.engine.start()
        self.addCleanup(self.engine.stop)
        self.mutations["set_workspace_preferences"].return_value = {"saved": True}
        self.mutations["save_local_glossary"].return_value = {"saved": True}
        self.mutations["delete_visual"].return_value = True
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def request(self, method, path, payload=None, headers=None):
        if payload is not None:
            payload = json.dumps(payload)
            headers = {"Content-Type": "application/json", **(headers or {})}
        client = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            client.request(method, path, payload, headers or {})
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            client.close()

    def test_library_source_is_opt_in_and_does_not_expose_external_ids(self):
        meta = self.item_dir / 'meta.json'
        def result(query='?library=1'):
            with patch.object(server.ne, 'search_items', return_value=[dict(id='sample', kind='transcript')]):
                code, _, data = self.request('GET', '/notes/api/items' + query)
            self.assertEqual(code, 200)
            return json.loads(data)['items'][0]
        meta.write_text('{"plaud_id":"private-id"}')
        self.assertNotIn('source_type', result(''))
        self.assertEqual(result(), dict(id='sample',kind='transcript',source_type='plaud',has_audio=False))
        meta.write_text('{"source_type":"google_meet","plaud_id":"unused"}')
        self.assertEqual(result()['source_type'], 'google_meet')
        meta.write_text('bad metadata')
        self.assertNotIn('source_type', result())

    def test_remove_saved_question_requires_origin_item_and_exact_id(self):
        route = '/notes/api/items/sample/unpin-qa'
        body = {'qa_id': 'c0ffee00'}
        with patch.object(server, '_call_engine', return_value={'ok': True, 'qa_count': 0, 'qas': []}) as call:
            self.assertEqual(self.request('POST', route, body, {'Origin': 'https://other.invalid'})[0], 403)
            self.assertEqual(self.request('POST', route.replace('sample', 'missing'), body)[0], 404)
            for invalid in (None, [], '', 'c0ffee00/', 'all'):
                self.assertEqual(self.request('POST', route, {'qa_id': invalid})[0], 400)
            call.assert_not_called()
            self.assertEqual(self.request('POST', route, body)[0], 200)
            call.assert_called_once_with(server.ne.unpin_qa, 'sample', 'c0ffee00')
            call.side_effect = ValueError
            self.assertEqual(self.request('POST', route, body)[0], 409)

    def test_organizer_respects_write_guard_and_login(self):
        with patch.object(server.ne, 'STATE_DIR', self.item_dir):
            route = '/notes/api/organizer'
            record = dict(action='create', name='Demo')
            self.assertEqual(self.request('POST', route, record, {'Origin':'https://other.invalid'})[0], 403)
            self.assertEqual(self.body_methods, [])
            self.assertEqual(self.request('POST', route, record)[0], 200)
            self.assertEqual(json.loads(self.request('GET', route)[2])['projects'][0]['name'], 'Demo')
            self.assertEqual(json.loads(self.request('GET', route, headers={'Tailscale-User-Login':'second'})[2])['projects'], [])
            self.assertEqual(self.request('POST', route, record)[0], 409)
            self.assertEqual(self.request('POST', route, {'action':'delete'})[0], 400)

    def test_mutations_reject_other_browser_origins_before_body_or_engine(self):
        operations = (
            ("POST", "/api/settings/preferences", {"recommend_recording_template": True}),
            ("PUT", "/api/glossary", {"terms": ["example"]}),
            ("DELETE", "/api/items/sample/diagrams", {"kind": "asset", "filename": "sample.html"}),
        )
        for method, path, payload in operations:
            with self.subTest(method=method):
                status, _, _ = self.request(method, path, payload, {
                    "Host": "notes.example", "Origin": "https://different.example",
                    "Sec-Fetch-Site": "cross-site",
                })
                self.assertEqual(status, 403)
        self.assertEqual(self.body_methods, [])
        for mutation in self.mutations.values():
            mutation.assert_not_called()

    def test_accepts_host_preserving_proxy_loopback_cli_and_configured_proxy(self):
        route = "/notes/api/settings/preferences"
        payload = {"recommend_recording_template": True}
        headers = {
            "Host": "notes.workspace.ts.net", "Origin": "https://notes.workspace.ts.net",
            "Sec-Fetch-Site": "same-origin", "Tailscale-User-Login": "fixture",
            "X-Forwarded-Host": "ignored.example", "X-Forwarded-Proto": "http",
        }
        self.assertEqual(self.request("POST", route, payload, headers)[0], 200)
        del headers["Sec-Fetch-Site"]
        self.assertEqual(self.request("POST", route, payload, headers)[0], 200)
        self.assertEqual(self.request("POST", route, payload, {
            "Referer": f"http://127.0.0.1:{self.http.server_port}/notes",
        })[0], 200)
        self.assertEqual(self.request("POST", route, payload)[0], 200)
        with patch.object(server, "PUBLIC_ORIGIN", ("https", "workspace.example", 443)):
            self.assertEqual(self.request("POST", route, payload, {
                "Host": "backend.internal:8767", "Origin": "https://workspace.example",
            })[0], 200)

    def test_rejects_null_origin_same_site_and_forwarded_authority(self):
        route = "/api/settings/preferences"
        payload = {"recommend_recording_template": True}
        for headers in (
            {"Origin": "null", "Sec-Fetch-Site": "same-origin"},
            {"Origin": "https://workspace.example", "Host": "workspace.example", "Sec-Fetch-Site": "same-site"},
            {"Origin": "https://workspace.example:8443", "Host": "workspace.example", "Sec-Fetch-Site": "same-origin"},
            {"Origin": "https://workspace.example", "Host": "backend.internal", "X-Forwarded-Host": "workspace.example",
             "X-Forwarded-Proto": "https", "Forwarded": "host=workspace.example;proto=https"},
            {"Content-Type": "text/plain; charset=UTF-8"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("POST", route, payload, headers)[0], 403)
        self.assertEqual(self.body_methods, [])

    def test_generated_diagram_policy_follows_both_app_path_variants(self):
        diagrams = self.item_dir / "diagrams"
        diagrams.mkdir()
        (diagrams / "sample.html").write_text("<html><p>Sample diagram</p></html>", encoding="utf-8")
        (diagrams / "view_sample.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        (diagrams / "sample.mmd").write_text("flowchart TD\nA --> B", encoding="utf-8")
        for mount in ("", "/notes"):
            for name, mime in server.DIAGRAM_MEDIA_TYPES.items():
                filename = "view_sample.svg" if name == ".svg" else "sample" + name
                with self.subTest(mount=mount, file=filename):
                    status, headers, _ = self.request("GET", f"{mount}/api/diagrams/sample/{filename}")
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Content-Type"], mime)
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    policy = headers["Content-Security-Policy"]
                    self.assertIn("sandbox", policy)
                    self.assertIn("default-src 'none'", policy)
                    self.assertIn("frame-ancestors 'self'", policy)
                    self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        status, headers, _ = self.request("GET", "/notes")
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Security-Policy", headers)

    def test_generated_diagram_cannot_be_served_through_a_pages_folder_alias(self):
        diagrams = self.item_dir / "diagrams"
        diagrams.mkdir()
        (diagrams / "sample.html").write_text("<html><p>Sample diagram</p></html>", encoding="utf-8")
        try:
            (self.item_dir / "pages").symlink_to(diagrams, target_is_directory=True)
        except OSError:
            self.skipTest("Directory symlinks are unavailable")
        self.assertEqual(self.request("GET", "/api/pages/sample/sample.html")[0], 404)
