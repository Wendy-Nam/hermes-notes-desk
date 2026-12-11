"""Configured connections take effect without re-importing the worker."""
import base64
import io
import json
import os
import tempfile
import threading
import unittest
import subprocess
import sys
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import notes_engine as engine
import notes_jev
import doc_ingest
from connection_settings import service_settings
from scripts import google_meet_sync, plaud_sync


class ConnectionRuntimeTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        hidden = self.home / "state"
        paths = patch.multiple(engine, STATE_DIR=hidden, ENV_PATH=self.home / ".env",
                               DB_PATH=hidden / "index.db", ITEMS_DIR=hidden / "items",
                               STUDY_DIR=self.home / "study", INBOX_DIR=self.home / "inbox",
                               DATA_DIR=self.home)
        paths.start()
        self.addCleanup(paths.stop)
        private = patch.object(engine, "private_config_dir", return_value=self.home / "config")
        private.start()
        self.addCleanup(private.stop)

    def save(self, values=None, clear=None):
        payload = {"values": values or {}, "clear": clear or []}
        status, response = service_settings("", True, payload=payload, write=True)
        self.assertEqual(status, 200, response)

    def api_provider(self, *, redirect_to="", single_completion=False):
        calls = []
        png = io.BytesIO()
        Image.new("RGB", (2, 2), color="green").save(png, format="PNG")
        encoded = base64.b64encode(png.getvalue()).decode()

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                calls.append((self.path, self.headers.get("Authorization"), {}))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers.get("Authorization"), body))
                if redirect_to:
                    self.send_response(302, "upstream-private-probe")
                    self.send_header("Location", redirect_to)
                    self.end_headers()
                    return
                self.send_response(200)
                if single_completion:
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b'{"choices":[{"message":{"content":"single reply"}}]}')
                    return
                session_id = self.headers.get("X-Hermes-Session-Id")
                if session_id:
                    self.send_header("X-Hermes-Session-Id", session_id)
                self.end_headers()
                if self.path.endswith("/embeddings"):
                    self.wfile.write(b'{"data":[{"embedding":[1,2],"index":0}]}')
                elif self.path.endswith("/images/generations"):
                    self.wfile.write(json.dumps({"data": [{"b64_json": encoded}]}).encode())
                elif session_id:
                    self.wfile.write(b'{"choices":[{"message":{"content":"Hermes answer"}}]}')
                else:
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"model answer"}}]}\n\ndata: [DONE]\n')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/v1", calls

    def test_model_api_returning_one_json_reply_to_stream_request(self):
        base, calls = self.api_provider(single_completion=True)
        self.save({"LLM_BASE_URL": base, "NOTES_DESK_FAST_MODEL": "json-model"})
        self.assertEqual(engine.llm_chat([{"role": "user", "content": "hello"}], allow_fallback=False),
                         ("single reply", "json-model"))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2]["stream"])

    def test_saved_model_transport_and_images_use_current_endpoint_model_and_key(self):
        base, calls = self.api_provider()
        engine.ENV_PATH.write_text(f"LLM_BASE_URL={base}\nOMNIROUTE_API_KEY=old-baseline\n")
        self.save({"LLM_API_KEY": "first-key", "NOTES_DESK_FAST_MODEL": "fast-one"})
        messages = [{"role": "user", "content": "hello"}]
        self.assertEqual(engine.llm_chat(messages), ("model answer", "fast-one"))
        self.save({
            "LLM_API_KEY": "second-key", "NOTES_DESK_FAST_MODEL": "fast-two",
            "NOTES_DESK_DETAIL_MODEL": "detail-two", "NOTES_DESK_VISION_MODEL": "vision-two",
            "NOTES_DESK_DEEP_MODEL": "deep-two", "NOTES_DESK_IMAGE_MODEL": "image-two",
        })
        for tier in ("fast", "detail", "deep"):
            self.assertEqual(engine.llm_chat(messages, tier=tier)[1], f"{tier}-two")
        page = self.home / "page.png"
        Image.new("RGB", (2, 2)).save(page)
        self.assertEqual(doc_ingest._describe_page_image(page, 1), "model answer")
        self.assertTrue(engine._provider_image("overview").startswith(b"\x89PNG"))
        self.assertEqual([row[:2] for row in calls], [
            ("/v1/chat/completions", "Bearer first-key"),
            *[("/v1/chat/completions", "Bearer second-key")] * 4,
            ("/v1/images/generations", "Bearer second-key"),
        ])
        self.assertEqual([row[2]["model"] for row in calls], ["fast-one", "fast-two", "detail-two", "deep-two", "vision-two", "image-two"])
        self.save(clear=["LLM_API_KEY"])
        engine.llm_chat(messages)
        self.assertEqual(calls[-1][1], None)

    def test_image_generation_routes_by_provider(self):
        llm_base, llm_calls = self.api_provider()
        image_base, image_calls = self.api_provider()
        self.save({
            "LLM_BASE_URL": llm_base, "LLM_API_KEY": "llm-image-key",
            "NOTES_DESK_IMAGE_MODEL": "llm-image-model",
        })
        self.assertTrue(engine._provider_image("poster").startswith(b"\x89PNG"))
        self.assertEqual([(row[0], row[1], row[2]["model"]) for row in llm_calls],
                         [("/v1/images/generations", "Bearer llm-image-key", "llm-image-model")])
        self.assertEqual(image_calls, [])
        self.save({
            "NOTES_DESK_IMAGE_PROVIDER": "custom", "NOTES_DESK_IMAGE_BASE_URL": image_base,
            "NOTES_DESK_IMAGE_API_KEY": "custom-image-key", "NOTES_DESK_IMAGE_MODEL": "custom-image",
        })
        self.assertTrue(engine._provider_image("poster").startswith(b"\x89PNG"))
        self.assertEqual([(row[0], row[1], row[2]["model"]) for row in image_calls],
                         [("/v1/images/generations", "Bearer custom-image-key", "custom-image")])
        self.assertEqual(len(llm_calls), 1)

    def test_provider_redirect_does_not_send_model_or_image_request_to_other_origin(self):
        target, receiving = self.api_provider()
        start, origin = self.api_provider(redirect_to=target + "/leak")
        self.save({"LLM_BASE_URL": start, "LLM_API_KEY": "restricted-token"})
        with patch.object(engine.time, "sleep"), self.assertRaisesRegex(RuntimeError, "HTTP 302") as text_failure:
            engine.llm_chat([{"role": "user", "content": "Private question"}], allow_fallback=False)
        with self.assertRaises(engine.VisualImageError):
            engine._provider_image("Private image prompt")
        self.assertNotIn("upstream-private-probe", str(text_failure.exception))
        self.assertTrue(all(request[1] == "Bearer restricted-token" for request in origin))
        self.assertEqual(receiving, [])

    def test_blank_process_secret_keeps_installation_file_value_except_explicit_saved_clear(self):
        base, calls = self.api_provider()
        engine.ENV_PATH.write_text(f"LLM_BASE_URL={base}\nLLM_API_KEY=file-value\n")
        with patch.dict(os.environ, {"LLM_API_KEY": "", "OMNIROUTE_API_KEY": "legacy-value"}):
            engine.llm_chat([{"role": "user", "content": "probe"}])
            self.assertEqual(calls[-1][1], "Bearer file-value")
            self.save(clear=["LLM_API_KEY"])
            engine.llm_chat([{"role": "user", "content": "probe"}])
            self.assertIsNone(calls[-1][1])

    def test_hermes_profile_and_answers_use_saved_connection(self):
        base, calls = self.api_provider()
        self.save({
            "NOTES_DESK_HERMES_BASE_URL": base, "NOTES_DESK_HERMES_API_KEY": "hermes-test-key",
            "NOTES_DESK_HERMES_MODEL": "named-profile", "NOTES_DESK_HERMES_DISPLAY_NAME": "개인 튜터",
        })
        self.assertEqual(engine.hermes_tutor_profile(check_connection=True)["name"], "개인 튜터")
        answer, backend = engine._answer_with_hermes(
            "인사", "", "누구인가요?", [], {"session_id": "chat", "request_id": "next", "account_scope": "owner"},
        )
        self.assertEqual((answer, backend), ("Hermes answer", "hermes"))
        self.assertIn(("/v1/models", "Bearer hermes-test-key", {}), calls)
        self.assertEqual(calls[-1][:2], ("/v1/chat/completions", "Bearer hermes-test-key"))
        self.assertEqual(calls[-1][2]["model"], "named-profile")

    def test_embedding_models_and_credential_clears_change_requests(self):
        base, calls = self.api_provider()
        self.save({
            "LLM_BASE_URL": base, "LLM_API_KEY": "embedding-openai-key", "OPENAI_EMBEDDING_MODEL": "vector-openai",
            "NOTES_DESK_EMBED_MODEL": "vector-gemini", "GEMINI_API_KEY": "embedding-gemini-key",
        })
        payload = b'{"embeddings":[{"values":[1,2]}]}'
        with patch.object(engine._DIRECT_OPENER, "open", return_value=io.BytesIO(payload)) as read:
            self.assertEqual(engine.embed_texts(["sample"]), ([[1, 2]], "vector-gemini"))
            request = read.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/vector-gemini:batchEmbedContents"))
        self.assertEqual(request.get_header("X-goog-api-key"), "embedding-gemini-key")
        self.assertNotIn("embedding-gemini-key", request.full_url)
        self.save(clear=["GEMINI_API_KEY"])
        self.assertEqual(engine.embed_texts(["sample"]), ([[1, 2]], "vector-openai"))
        self.assertEqual(calls[-1][:2], ("/v1/embeddings", "Bearer embedding-openai-key"))
        self.save({
            "GEMINI_API_KEY": "embedding-gemini-key",
            "NOTES_DESK_EMBED_PROVIDER": "openai",
            "OPENAI_EMBEDDING_MODEL": "gemini/gemini-embedding-001",
        })
        self.assertEqual(engine.embed_texts(["sample"]), ([[1, 2]], "gemini/gemini-embedding-001"))
        self.assertEqual(calls[-1][2]["dimensions"], engine.EMBED_DIM)
        self.save(clear=["LLM_API_KEY"])
        self.assertEqual(engine.embed_texts(["sample"]), ([], ""))

    def test_same_model_at_new_address_uses_lexical_search_until_manual_reindex(self):
        original, _ = self.api_provider()
        replacement, calls = self.api_provider()
        self.save({"LLM_BASE_URL": original, "LLM_API_KEY": "old-key", "OPENAI_EMBEDDING_MODEL": "same-alias"})
        item = "sample_note"
        folder = engine.item_dir(item)
        (folder / "raw.txt").write_text("The lexical term Quasar appears in this test recording.")
        engine.save_meta(item, {"title": "Recorded test", "kind": "transcript", "category": "meeting"})
        engine.index_item(item)
        self.assertTrue(engine.index_item_embeddings(item)["ok"])
        self.assertEqual(engine.rag_search("ZZZNotIndexed987")[0]["match_type"], "semantic")
        self.save({"LLM_BASE_URL": replacement, "LLM_API_KEY": "new-key"})
        self.assertEqual(engine.rag_search("ZZZNotIndexed987"), [])
        self.assertEqual(engine.rag_search("Quasar")[0]["match_type"], "fts")
        self.assertEqual(engine.retry_missing_rag_index()["attempted"], 0)
        with patch.object(engine.time, "sleep"):
            self.assertEqual(engine.build_rag_index()["chunks_written"], 1)
        self.assertEqual(engine.rag_search("ZZZNotIndexed987")[0]["match_type"], "semantic")
        self.assertEqual(engine.rag_status()["embed_model"], "same-alias")
        self.assertTrue(all(request[1] == "Bearer new-key" for request in calls))

    def test_capture_language_meet_scheduler_and_optional_jev_use_saved_values(self):
        self.save({
            "GROQ_API_KEY": "groq-test-key", "PLAUD_GROQ_MODEL": "selected-whisper", "PLAUD_LANG": "en",
            "NOTES_DESK_GOOGLE_MEET_PROVIDER": "composio", "NOTES_DESK_GOOGLE_MEET_SOURCE": "drive",
            "NOTES_DESK_GOOGLE_MEET_DAYS": "26", "NOTES_DESK_GOOGLE_MEET_LIMIT": "5", "NOTES_DESK_JEV": "1",
        })
        with patch.object(plaud_sync._DIRECT_OPENER, "open", return_value=io.BytesIO(b'{"text":"sample"}')) as opened:
            result = plaud_sync.transcribe_verbose(b"audio", "clip.mp3", plaud_sync.groq_key())
        self.assertEqual(result, ("sample", []))
        request = opened.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer groq-test-key")
        self.assertIn(b'name="model"\r\n\r\nselected-whisper', request.data)
        self.assertIn(b'name="language"\r\n\r\nen', request.data)
        with redirect_stdout(io.StringIO()), patch.object(google_meet_sync, "composio_reader", return_value=object()), \
             patch.object(google_meet_sync, "collect") as collect:
            self.assertEqual(google_meet_sync.main(["--check"]), 0)
        args = collect.call_args.args[2]
        self.assertEqual((args.provider, args.source, args.days, args.limit), ("composio", "drive", 26, 5))
        client_path = self.home / "plugins/_shared/jev_client.py"
        client_path.parent.mkdir(parents=True)
        client_path.touch()
        client = Mock(PRIVATE_JEV_ALLOWED=True)
        client.ask.return_value = {"selection": {"choice": "selected"}}
        with patch.object(notes_jev, "_load_client", return_value=client):
            self.assertEqual(notes_jev._ask({}, {}, "qa"), "selected")
            self.save({"NOTES_DESK_JEV": "0"})
            self.assertIsNone(notes_jev._ask({}, {}, "qa"))

    def test_new_worker_process_reads_private_connection_settings(self):
        base, calls = self.api_provider()
        self.save({"LLM_BASE_URL": base, "LLM_API_KEY": "worker-key", "NOTES_DESK_FAST_MODEL": "worker-model"})
        command = (
            "import notes_engine as engine; "
            "answer, model = engine.llm_chat([{'role':'user','content':'worker prompt'}]); "
            "print(model)"
        )
        env = {**os.environ, "NOTES_DESK_STATE_DIR": str(engine.STATE_DIR), "NOTES_DESK_ENV_PATH": str(engine.ENV_PATH)}
        model = subprocess.check_output([sys.executable, "-c", command], env=env, text=True, timeout=8)
        self.assertEqual(model.strip(), "worker-model")
        self.assertEqual(calls[-1][:2], ("/v1/chat/completions", "Bearer worker-key"))

    def test_composio_direct_reader_uses_saved_key_and_account_without_hermes_helper(self):
        self.save({"COMPOSIO_API_KEY": "composio-current", "NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID": "drive-current"})
        endpoint = "https://www.googleapis.com/drive/v3/files"
        with patch.object(google_meet_sync, "remote_json", return_value={"status": 200, "data": {"files": []}}) as remote:
            reader = google_meet_sync.composio_reader(engine.runtime_config(), self.home)
            reader(endpoint, "drive")
        self.assertEqual(remote.call_args.kwargs["headers"], {"x-api-key": "composio-current"})
        self.assertEqual(remote.call_args.kwargs["body"]["connected_account_id"], "drive-current")
