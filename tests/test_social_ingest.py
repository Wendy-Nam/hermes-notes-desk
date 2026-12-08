import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import doc_ingest as di  # noqa: E402


class SocialIngestTests(unittest.TestCase):
    def test_hosts_map_to_platforms(self):
        self.assertEqual(di._SOCIAL_HOSTS["www.instagram.com"], "instagram")
        self.assertEqual(di._SOCIAL_HOSTS["vm.tiktok.com"], "tiktok")
        self.assertEqual(di._SOCIAL_HOSTS["twitter.com"], "x")
        self.assertEqual(di._SOCIAL_HOSTS["threads.net"], "threads")
        self.assertEqual(di._SOCIAL_HOSTS["fb.watch"], "facebook")

    def test_x_picks_highest_bitrate_mp4(self):
        item = {"extendedEntities": {"media": [{"video_info": {"variants": [
            {"content_type": "application/x-mpegURL", "url": "https://v/x.m3u8"},
            {"content_type": "video/mp4", "bitrate": 256000, "url": "https://v/low.mp4"},
            {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://v/high.mp4"}]}}]}}
        self.assertEqual(di._x_video(item), "https://v/high.mp4")

    def test_text_post_without_video_skips_gemini(self):
        item = {"author": {"name": "NASA"}, "fullText": "First line\nmore"}
        with patch.object(di.ne, "runtime_config", return_value={"APIFY_API_TOKEN": "t", "GEMINI_API_KEY": "g"}), \
             patch.object(di, "_apify_run", return_value=[item]) as run, \
             patch.object(di, "_gemini_upload_video") as upload:
            title, body, extra = di.extract_social("https://x.com/NASA/status/1", "x")
        run.assert_called_once()
        upload.assert_not_called()
        self.assertEqual(title, "NASA: First line")
        self.assertIn("## 게시물 본문", body)
        self.assertNotIn("video", extra)

    def test_missing_token_explains_where_to_set_it(self):
        with patch.object(di.ne, "runtime_config", return_value={}):
            with self.assertRaisesRegex(ValueError, "Apify"):
                di.extract_social("https://www.instagram.com/p/x/", "instagram")


if __name__ == "__main__":
    unittest.main()
