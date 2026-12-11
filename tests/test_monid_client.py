import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import doc_ingest as di  # noqa: E402
import monid_client  # noqa: E402

KEY = "monid-fixture-key"


class FakePost:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, path, payload, key):
        self.calls.append((path, payload, key))
        return self.handler(path, payload)


class MonidClientTests(unittest.TestCase):
    def patched(self, handler):
        fake = FakePost(handler)
        return patch.object(monid_client, "_post", side_effect=fake), fake

    def test_discover_inspect_run_payload_shapes(self):
        patcher, fake = self.patched(lambda path, payload: {"ok": path})
        with patcher:
            self.assertEqual(monid_client.discover("tiktok transcript", KEY), {"ok": "/discover"})
            monid_client.inspect("litescrape", "/tiktok/transcript", KEY)
            monid_client.run_endpoint("litescrape", "/tiktok/transcript", {"url": "https://x"}, KEY)
        self.assertEqual(fake.calls, [
            ("/discover", {"query": "tiktok transcript"}, KEY),
            ("/inspect", {"provider": "litescrape", "endpoint": "/tiktok/transcript"}, KEY),
            ("/run", {"provider": "litescrape", "endpoint": "/tiktok/transcript", "input": {"url": "https://x"}}, KEY),
        ])

    def test_post_sends_bearer_with_timeout_and_hides_key_on_http_error(self):
        response = MagicMock(status=200)
        response.read.return_value = b'{"ok": true}'
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        with patch.object(monid_client, "urlopen", return_value=response) as opener:
            self.assertEqual(monid_client._post("/discover", {"query": "ping"}, KEY), {"ok": True})
        request = opener.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(json.loads(request.data), {"query": "ping"})
        self.assertEqual(opener.call_args.kwargs["timeout"], 30)

        failure = HTTPError("https://api.monid.ai/v1/discover", 401, "Unauthorized", hdrs=None, fp=io.BytesIO(b"secret body"))
        with patch.object(monid_client, "urlopen", side_effect=failure):
            with self.assertRaises(RuntimeError) as caught:
                monid_client._post("/discover", {"query": "ping"}, KEY)
        self.assertIn("401", str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn("secret body", str(caught.exception))

    def test_build_input_picks_url_like_property_from_inspected_schema(self):
        cases = [
            ({"input_schema": {"type": "object", "properties": {"video_url": {"type": "string"}}}}, "video_url"),
            ({"schema": {"properties": {"videoUrl": {"type": "string"}}}}, "videoUrl"),
            ({"properties": {"link": {}, "lang": {}}}, "link"),
            ({"properties": {"url_or_id": {}}}, "url_or_id"),
            ({"input_schema": {"url": {"type": "string"}, "lang": {"type": "string"}}}, "url"),
            ({"parameters": [{"name": "target_url"}, {"name": "lang"}]}, "target_url"),
            ({}, "url"),
        ]
        for schema, prop in cases:
            with self.subTest(prop=prop):
                self.assertEqual(monid_client._build_input(schema, "https://example.test/v"), {prop: "https://example.test/v"})

    def test_tiktok_preferred_inspect_builds_input_and_extracts_timed_text(self):
        url = "https://www.tiktok.com/@user/video/123"

        def handler(path, payload):
            if path == "/inspect":
                self.assertEqual(payload, {"provider": "litescrape", "endpoint": "/tiktok/transcript"})
                return {"input_schema": {"properties": {"video_url": {"type": "string"}, "lang": {}}}}
            if path == "/run":
                self.assertEqual(payload["input"], {"video_url": url})
                return {"result": {"segments": [
                    {"start": 0, "text": "첫 문장"},
                    {"start": 65.4, "text": "second line"},
                ]}}
            raise AssertionError(path)

        patcher, fake = self.patched(handler)
        with patcher:
            text = monid_client.fetch_tiktok_transcript(url, KEY)
        self.assertEqual(text, "[00:00] 첫 문장\n[01:05] second line")
        self.assertEqual([call[0] for call in fake.calls], ["/inspect", "/run"])

    def test_tiktok_fallback_discover_picks_healthy_transcript_candidate(self):
        url = "https://www.tiktok.com/@user/video/123"

        def handler(path, payload):
            if path == "/discover":
                self.assertEqual(payload, {"query": "tiktok transcript"})
                return {"candidates": [
                    {"provider": "cheapbad", "endpoint": "/tiktok/transcript", "price": 0.00001, "health": "down"},
                    {"provider": "generic", "endpoint": "/tiktok/video", "price": 0.00001, "health": "ok"},
                    {"provider": "good", "endpoint": "/tiktok/captions", "price": 0.001, "health": {"status": "ok"}},
                ]}
            if path == "/inspect":
                if payload["provider"] == "litescrape":
                    raise RuntimeError("Monid API request failed (HTTP 500)")
                return {"properties": {"url": {"type": "string"}}}
            if path == "/run":
                self.assertEqual((payload["provider"], payload["endpoint"]), ("good", "/tiktok/captions"))
                self.assertEqual(payload["input"], {"url": url})
                return {"data": {"transcript": "fallback spoken"}}
            raise AssertionError(path)

        patcher, fake = self.patched(handler)
        with patcher:
            self.assertEqual(monid_client.fetch_tiktok_transcript(url, KEY), "fallback spoken")
        run_calls = [payload for path, payload, _ in fake.calls if path == "/run"]
        self.assertEqual(len(run_calls), 1)

    def test_extract_spoken_text_variants(self):
        cases = [
            ({"result": {"transcript": "line one\nline two"}}, "line one\nline two"),
            ([{"timestamp": "00:05", "text": "five"}], "[00:05] five"),
            ({"captions": [{"text": "alpha"}, {"text": "beta"}]}, "alpha beta"),
            ({"content": "body text"}, "body text"),
            ({"data": {"body": "nested body"}}, "nested body"),
            (["hello", "world"], "hello world"),
            ({}, ""),
        ]
        for data, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(monid_client.extract_spoken_text(data), expected)

    def test_tiktok_no_text_raises_without_key(self):
        def handler(path, payload):
            if path == "/inspect":
                return {"properties": {"url": {}}}
            if path == "/run":
                return {}
            if path == "/discover":
                return {"candidates": []}
            raise AssertionError(path)

        patcher, _ = self.patched(handler)
        with patcher:
            with self.assertRaises(RuntimeError) as caught:
                monid_client.fetch_tiktok_transcript("https://www.tiktok.com/@user/video/1", KEY)
        self.assertIn("TikTok", str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))

    def test_reddit_preferred_normalizes_title_body_comments(self):
        url = "https://www.reddit.com/r/test/comments/abc/title/"
        post_body = "게시물 본문입니다."

        def handler(path, payload):
            if path == "/inspect":
                self.assertEqual(payload, {"provider": "litescrape", "endpoint": "/reddit/post"})
                return {"properties": {"url": {"type": "string"}}}
            if path == "/run":
                self.assertEqual(payload["input"], {"url": url})
                return {
                    "title": "제목입니다",
                    "selftext": post_body,
                    "author": "alice",
                    "score": 12,
                    "comments": [
                        {"author": "bob", "score": 3, "body": "첫 댓글"},
                        {"author": {"name": "carol"}, "upvotes": 7, "text": "둘째 댓글"},
                    ],
                }
            raise AssertionError(path)

        patcher, _ = self.patched(handler)
        with patcher:
            markdown = monid_client.fetch_reddit_post(url, KEY)
        self.assertIn("# 제목입니다", markdown)
        self.assertIn(post_body, markdown)
        self.assertEqual(markdown.count(post_body), 1)
        self.assertIn("**bob**", markdown)
        self.assertIn("3 points", markdown)
        self.assertIn("첫 댓글", markdown)
        self.assertIn("**carol**", markdown)
        self.assertIn("7 points", markdown)
        self.assertIn("둘째 댓글", markdown)
        self.assertIn("## Comments", markdown)

    def test_reddit_fallback_anyapi_via_discover(self):
        url = "https://old.reddit.com/r/test/comments/xyz/post/"

        def handler(path, payload):
            if path == "/discover":
                self.assertEqual(payload, {"query": "reddit post"})
                return {"endpoints": [
                    {"provider": "litescrape", "endpoint": "/reddit/post", "price": 0.00015, "health": "ok"},
                    {"provider": "anyapi", "endpoint": "/reddit.post", "price": 0.0002, "health": "ok"},
                ]}
            if path == "/inspect":
                if payload["provider"] == "litescrape":
                    raise RuntimeError("Monid API request failed (HTTP 503)")
                return {"properties": {"link": {"type": "string"}}}
            if path == "/run":
                self.assertEqual((payload["provider"], payload["endpoint"]), ("anyapi", "/reddit.post"))
                self.assertEqual(payload["input"], {"link": url})
                return {"post": {"title": "AnyAPI 제목", "body": "본문", "comments": [
                    {"username": "dave", "points": 1, "content": "댓글"},
                ]}}
            raise AssertionError(path)

        patcher, fake = self.patched(handler)
        with patcher:
            markdown = monid_client.fetch_reddit_post(url, KEY)
        self.assertIn("# AnyAPI 제목", markdown)
        self.assertIn("본문", markdown)
        self.assertIn("**dave**", markdown)
        run_calls = [payload for path, payload, _ in fake.calls if path == "/run"]
        self.assertEqual(len(run_calls), 1)

    def test_probe_only_discovers_and_never_runs(self):
        patcher, fake = self.patched(lambda path, payload: {"candidates": []})
        with patcher:
            self.assertTrue(monid_client.probe(KEY))
        self.assertEqual(fake.calls, [("/discover", {"query": "ping"}, KEY)])

        def failing(path, payload):
            raise RuntimeError("Monid API request failed (HTTP 401)")

        patcher, fake = self.patched(failing)
        with patcher:
            self.assertFalse(monid_client.probe(KEY))
        self.assertEqual([call[0] for call in fake.calls], ["/discover"])

        with patch.object(monid_client, "_post") as post:
            self.assertFalse(monid_client.probe(""))
            post.assert_not_called()


class MonidDocIngestRoutingTests(unittest.TestCase):
    def test_monid_platform_hosts(self):
        for host in ("tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com", "tiktok.co.uk", "www.tiktok.co.uk"):
            self.assertEqual(di._monid_platform(host), "tiktok", host)
        for host in ("reddit.com", "www.reddit.com", "old.reddit.com", "np.reddit.com", "redd.it"):
            self.assertEqual(di._monid_platform(host), "reddit", host)
        for host in ("tiktok.com.evil.com", "nottiktok.com", "www.youtube.com", "example.com", "fake-reddit.com"):
            self.assertIsNone(di._monid_platform(host), host)

    def test_tiktok_uses_monid_when_enabled(self):
        url = "https://www.tiktok.com/@user/video/123"
        stages = []
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"MONID_API_KEY": KEY, "NOTES_DESK_MONID_ENABLED": "1"}),
            patch.object(di.monid_client, "fetch_tiktok_transcript", return_value="[00:00] spoken line") as fetch,
            patch.object(di, "extract_social") as social,
            patch.object(di, "extract_web_article") as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}) as finalize,
        ):
            result = di.ingest_url(url, templates=(), _on_preview=stages.append)
        self.assertTrue(result["ok"])
        fetch.assert_called_once_with(url, KEY)
        social.assert_not_called()
        web.assert_not_called()
        kwargs = finalize.call_args.kwargs
        self.assertIn("spoken line", kwargs["title"])
        self.assertIn("## 자막", kwargs["raw_text"])
        self.assertIn(url, kwargs["raw_text"])
        self.assertEqual(kwargs["extra"]["source_type"], "tiktok")
        self.assertTrue(kwargs["extra"]["method"].startswith("monid:"))

    def test_reddit_uses_monid_when_enabled(self):
        url = "https://www.reddit.com/r/test/comments/abc/title/"
        markdown = "# Reddit 제목\n\nSource: " + url + "\n\n본문\n\n## Comments\n\n- **bob** 3 points: 댓글"
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"MONID_API_KEY": KEY, "NOTES_DESK_MONID_ENABLED": "true"}),
            patch.object(di.monid_client, "fetch_reddit_post", return_value=markdown) as fetch,
            patch.object(di, "extract_web_article") as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}) as finalize,
        ):
            di.ingest_url(url, templates=())
        fetch.assert_called_once_with(url, KEY)
        web.assert_not_called()
        kwargs = finalize.call_args.kwargs
        self.assertEqual(kwargs["title"], "Reddit 제목")
        self.assertEqual(kwargs["raw_text"], markdown)
        self.assertEqual(kwargs["extra"]["source_type"], "reddit")

    def test_disabled_reddit_uses_web_and_never_monid(self):
        url = "https://www.reddit.com/r/test/comments/abc/title/"
        fixture = ("Web title", "웹 본문", {"source_type": "web"})
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"MONID_API_KEY": KEY, "NOTES_DESK_MONID_ENABLED": "0"}),
            patch.object(di.monid_client, "fetch_reddit_post") as fetch,
            patch.object(di, "extract_web_article", return_value=fixture) as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}) as finalize,
        ):
            di.ingest_url(url, templates=())
        fetch.assert_not_called()
        web.assert_called_once_with(url)
        self.assertEqual(finalize.call_args.kwargs["raw_text"], "웹 본문")

    def test_disabled_tiktok_keeps_existing_social_path(self):
        url = "https://www.tiktok.com/@user/video/123"
        fixture = ("Social title", "SNS 본문", {"source_type": "tiktok"})
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"MONID_API_KEY": KEY, "NOTES_DESK_MONID_ENABLED": "0"}),
            patch.object(di.monid_client, "fetch_tiktok_transcript") as fetch,
            patch.object(di, "extract_social", return_value=fixture) as social,
            patch.object(di, "extract_web_article") as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}),
        ):
            di.ingest_url(url, templates=())
        fetch.assert_not_called()
        social.assert_called_once_with(url, "tiktok")
        web.assert_not_called()

    def test_enabled_without_key_never_calls_monid(self):
        url = "https://redd.it/abc123"
        fixture = ("Web title", "웹 본문", {"source_type": "web"})
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"NOTES_DESK_MONID_ENABLED": "1"}),
            patch.object(di.monid_client, "fetch_reddit_post") as fetch,
            patch.object(di, "extract_web_article", return_value=fixture) as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}),
        ):
            di.ingest_url(url, templates=())
        fetch.assert_not_called()
        web.assert_called_once_with(url)

    def test_monid_failure_falls_back_to_web_fetch(self):
        url = "https://www.tiktok.com/@user/video/123"
        fixture = ("Web title", "웹 본문", {"source_type": "web"})
        stages = []
        with (
            patch.object(di.ne, "ensure_dirs"),
            patch.object(di.ne, "runtime_config", return_value={"MONID_API_KEY": KEY, "NOTES_DESK_MONID_ENABLED": "1"}),
            patch.object(di.monid_client, "fetch_tiktok_transcript", side_effect=RuntimeError("TikTok 자막을 가져오지 못했습니다.")),
            patch.object(di, "extract_social") as social,
            patch.object(di, "extract_web_article", return_value=fixture) as web,
            patch.object(di, "_finalize_study_item", return_value={"ok": True}) as finalize,
        ):
            di.ingest_url(url, templates=(), _on_preview=stages.append)
        web.assert_called_once_with(url)
        social.assert_not_called()
        self.assertTrue(any("웹 문서로 다시 시도" in stage for stage in stages), stages)
        self.assertEqual(finalize.call_args.kwargs["raw_text"], "웹 본문")


if __name__ == "__main__":
    unittest.main()
