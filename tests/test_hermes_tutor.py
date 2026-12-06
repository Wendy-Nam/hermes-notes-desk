import io
import json
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

import hermes_tutor


class HermesTutorTransportTest(unittest.TestCase):
    def setUp(self):
        self.config = {"NOTES_DESK_HERMES_API_KEY": "private-test-token"}
        self.messages = [{"role": "system", "content": "Use supplied notes."},
                         {"role": "user", "content": "어떤 내용이었어?"}]

    def test_native_session_continuity_owner_memory_and_turn_deduplication(self):
        seen = []

        def receive(request, *, timeout):
            seen.append((request, json.loads(request.data)))
            response = io.BytesIO(json.dumps({"choices": [{"message": {"content": " 답변 "}}]}).encode())
            response.headers = Message()
            response.headers["X-Hermes-Session-Id"] = request.get_header("X-hermes-session-id")
            return response

        with patch.object(hermes_tutor._OPENER, "open", side_effect=receive):
            for session, request_id, owner in [
                ("chat-a", "turn-a", "owner-a"), ("chat-a", "turn-a", "owner-a"),
                ("chat-a", "turn-b", "owner-a"), ("chat-b", "turn-a", "owner-a"),
                ("chat-c", "turn-a", "owner-b"),
            ]:
                self.assertEqual(hermes_tutor.answer(
                    self.messages, session_id=session, request_id=request_id, account_scope=owner, config=self.config,
                ), "답변")
        requests = [row[0] for row in seen]
        self.assertEqual(requests[0].full_url, hermes_tutor.DEFAULT_BASE_URL + "/chat/completions")
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer private-test-token")
        self.assertEqual(seen[0][1], {"model": "hermes-agent", "messages": self.messages, "stream": False})
        session_ids = [req.get_header("X-hermes-session-id") for req in requests]
        turn_keys = [req.get_header("Idempotency-key") for req in requests]
        memory_keys = [req.get_header("X-hermes-session-key") for req in requests]
        self.assertEqual(len(set(session_ids[:3])), 1)
        self.assertEqual(len(set(session_ids)), 3)
        self.assertEqual(turn_keys[0], turn_keys[1])
        self.assertEqual(len(set(turn_keys)), 4)
        self.assertEqual(len(set(memory_keys[:4])), 1)
        self.assertNotEqual(memory_keys[-1], memory_keys[0])
        self.assertNotIn("owner-a", memory_keys[0])
        self.assertNotIn("chat-a", session_ids[0])

    def test_profile_name_from_gateway_and_private_display_override(self):
        catalog = {"data": [{"id": "Atlas", "owned_by": "hermes", "parent": None},
                            {"id": "fast", "owned_by": "hermes", "parent": "Atlas"}]}
        with patch.object(hermes_tutor._OPENER, "open", return_value=io.BytesIO(json.dumps(catalog).encode())) as read:
            self.assertEqual(hermes_tutor.profile_info(self.config), {"name": "Atlas", "available": True})
            self.assertTrue(read.call_args.args[0].full_url.endswith("/v1/models"))
            override = {**self.config, "NOTES_DESK_HERMES_DISPLAY_NAME": "수리"}
            self.assertEqual(hermes_tutor.profile_info(override)["name"], "수리")
            read.assert_called_once()
        with patch.object(hermes_tutor._OPENER, "open", side_effect=OSError("offline")):
            self.assertFalse(hermes_tutor.profile_info(override, check_connection=True)["available"])

    def test_named_profile_and_credential_scope(self):
        config = {
            "NOTES_DESK_HERMES_BASE_URL": "https://operator.example/p/tutor/v1/",
            "NOTES_DESK_HERMES_API_KEY": "profile-token",
            "NOTES_DESK_HERMES_MODEL": "tutor",
        }
        self.assertEqual(hermes_tutor._endpoint(config), (
            "https://operator.example/p/tutor/v1/chat/completions", "profile-token", "tutor",
        ))
        self.assertEqual(hermes_tutor._endpoint({"API_SERVER_KEY": "local-token"})[1], "local-token")
        cases = [
            {"NOTES_DESK_HERMES_BASE_URL": "https://operator.example/v1", "API_SERVER_KEY": "local-token"},
            {"NOTES_DESK_HERMES_BASE_URL": "file:///tmp/v1", "NOTES_DESK_HERMES_API_KEY": "profile-token"},
            {"NOTES_DESK_HERMES_BASE_URL": "https://user@operator.example/v1", "NOTES_DESK_HERMES_API_KEY": "profile-token"},
            {"NOTES_DESK_HERMES_BASE_URL": "http://localhost:bad/v1", "NOTES_DESK_HERMES_API_KEY": "profile-token"},
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(hermes_tutor.HermesTutorError):
                hermes_tutor._endpoint(case)

    def test_missing_native_session_and_upstream_failures_are_safe(self):
        response = io.BytesIO(b'{"choices":[{"message":{"content":"Answer without Hermes continuity"}}]}')
        response.headers = Message()
        internal_error = urllib.error.HTTPError(
            "https://private.example/v1", 403, "secret data", Message(), io.BytesIO(b"secret data")
        )
        partial = io.BytesIO(b'{"choices":[{"message":{"content":"This result was incomplete"}}]}')
        partial.headers = Message()
        partial.headers["X-Hermes-Session-Id"] = "notes-desk-" + hermes_tutor._digest("s")
        partial.headers["X-Hermes-Completed"] = "false"
        for upstream in (response, internal_error, partial):
            with self.subTest(upstream=type(upstream).__name__), patch.object(hermes_tutor._OPENER, "open") as mock:
                if isinstance(upstream, Exception):
                    mock.side_effect = upstream
                else:
                    mock.return_value = upstream
                with self.assertRaises(hermes_tutor.HermesTutorError) as error:
                    hermes_tutor.answer(self.messages, session_id="s", request_id="r", config=self.config)
                self.assertNotIn("secret", str(error.exception))
                self.assertNotIn("private.example", str(error.exception))
