import json
import io
import os
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import doc_ingest


ROOT = Path(__file__).resolve().parents[1]


class SourceImportTest(unittest.TestCase):
    def test_markdown_survives_restart_without_provider_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "library"
            source = Path(tmp) / "lesson.md"
            source.write_text("# 복습\n\n내일 복습할 내용입니다.\n", encoding="utf-8")
            env = {"PATH": os.defpath, "HOME": tmp, "NOTES_DESK_DATA_DIR": str(data)}
            title = '1교시: "복습"'
            def run_cli(*args):
                output = subprocess.check_output(
                    [sys.executable, *args], cwd=ROOT, env=env, text=True, timeout=10,
                )
                return json.loads(output)

            imported = run_cli("doc_ingest.py", "file", str(source), title, "--source-only")
            run_cli("notes_engine.py", "sync-index")
            rows = run_cli("notes_engine.py", "search", "내일")

            self.assertEqual([row["id"] for row in rows], [imported["item_id"]])
            self.assertEqual(rows[0]["title"], title)
            self.assertEqual(rows[0]["views"], [])
            self.assertIn(source.read_text(encoding="utf-8"), Path(imported["md_path"]).read_text(encoding="utf-8"))

    def test_configured_vault_folders_are_read_only_and_keep_existing_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.defpath, "HOME": tmp, "NOTES_DESK_DATA_DIR": tmp}
            fixture = """
import os
from pathlib import Path
import notes_engine as engine

engine.ensure_dirs()
root = engine.DATA_DIR / "vaults" / "work-wiki"
legacy = engine.STUDY_DIR / "same-name.md"
legacy.write_text("Original learning note", encoding="utf-8")
assert engine.sync_index()["imported"] == 1
initial = engine.search_items("Original learning")[0]["id"]
transcripts = root / "recordings"
materials = root / "materials"
transcripts.mkdir()
materials.mkdir()
outside = engine.DATA_DIR / "private"
outside.mkdir()
(outside / "private.md").write_text("private content never imported", encoding="utf-8")
(root / "escape").symlink_to(outside, target_is_directory=True)
(materials / "link.md").symlink_to(outside / "private.md")
raw = transcripts / "transcript.md"
raw.write_text("## 전사본\\n\\n[00:01] Imported transcript", encoding="utf-8")
extra = materials / legacy.name
extra.write_text("Different learning note", encoding="utf-8")

def service(**kwargs):
    return engine.service_vault_imports("", True, **kwargs)

def set_folders(a, b):
    return service(write=True, payload={"transcript": a, "study": b})

assert service()[1]["folders"]["study"]["path"] == str(engine.STUDY_DIR.resolve())
assert set_folders("recordings", "escape")[0] == 400
assert set_folders("recordings", "../private")[0] == 400
assert set_folders("recordings", str(outside))[0] == 400
assert set_folders("recordings", "recordings")[0] == 400
assert set_folders("recordings", str(materials))[0] == 200
assert (engine.STATE_DIR / "vault-imports.json").stat().st_mode & 0o777 == 0o600
status, redacted = engine.service_vault_imports("viewer@example.test", False)
assert status == 200 and not redacted["editable"] and "path" not in redacted["folders"]["study"]
assert engine.service_vault_imports("viewer@example.test", False, write=True, payload={})[0] == 403
assert engine.sync_index()["imported"] == 2
new = engine.search_items("Different learning")[0]["id"]
assert new != initial
assert engine.search_items("Original learning")[0]["id"] == initial
assert not engine.search_items("private content never imported")
assert engine.load_meta(new)["vault_import_read_only"]
assert not engine._sync_study_source(engine.load_meta(new), "replacement")
assert extra.read_text() == "Different learning note"
assert engine.STUDY_DIR == legacy.parent
assert engine.INBOX_DIR != transcripts

materials.rename(root / "previous-materials")
materials.symlink_to(outside, target_is_directory=True)
assert not service()[1]["folders"]["study"]["readable"]
assert engine.sync_index()["imported"] == 1
assert set_folders("", "")[0] == 200
assert engine.sync_index()["imported"] == 1
assert engine.search_items("Different learning")[0]["id"] == new
"""
            subprocess.run([sys.executable, "-c", fixture], cwd=ROOT, env=env, check=True, timeout=10)

    def test_source_filter_follows_legacy_references_before_applying_search_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.defpath, "HOME": tmp, "NOTES_DESK_DATA_DIR": tmp}
            fixture = '''
import notes_engine as engine

engine.ensure_dirs()
(engine.STUDY_DIR / "legacy.md").write_text(
    "---\\nitem_id: study_legacy\\ntitle: Earlier document\\ncreated: 2026-01-01\\n"
    "source_ref: https://example.test/lesson.pdf?download=1\\n---\\nQuasar rehearsal.\\n",
    encoding="utf-8",
)
(engine.STUDY_DIR / "note.md").write_text(
    "---\\nitem_id: study_note\\ntitle: Recent note\\ncreated: 2026-02-01\\nsource_type: md\\n---\\n"
    "Quasar rehearsal.\\n",
    encoding="utf-8",
)
engine.sync_index()
assert [row["id"] for row in engine.search_items("Quasar", kind="study", limit=1)] == ["study_note"]
matched = engine.search_items("Quasar", kind="study", source_category="pdf", limit=1)
assert [(row["id"], row["source_category"]) for row in matched] == [("study_legacy", "pdf")]
assert "<mark>Quasar</mark>" in matched[0]["raw_snip"]
assert not engine.search_items("missing", kind="study", source_category="pdf")
'''
            subprocess.run([sys.executable, "-c", fixture], cwd=ROOT, env=env, check=True, timeout=10)


class PublicUrlImportTest(unittest.TestCase):
    @staticmethod
    def dns_record(address, port=443):
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))

    def test_public_connection_uses_the_validated_numeric_sockaddr(self):
        socket_obj = Mock()
        target = self.dns_record("93.184.216.34")
        with (
            patch.object(doc_ingest.socket, "getaddrinfo", return_value=[target]) as resolve,
            patch.object(doc_ingest.socket, "socket", return_value=socket_obj),
        ):
            self.assertIs(doc_ingest._connect_public("www.example.test", 443, doc_ingest.time.monotonic() + 10),
                          socket_obj)
        resolve.assert_called_once_with("www.example.test", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        socket_obj.connect.assert_called_once_with(target[4])

    def test_dns_validation_rejects_any_nonpublic_record_before_connecting(self):
        records = [self.dns_record("93.184.216.34"), self.dns_record("192.0.2.40")]
        with (
            patch.object(doc_ingest.socket, "getaddrinfo", return_value=records),
            patch.object(doc_ingest.socket, "socket") as create,
        ):
            with self.assertRaises(ValueError):
                doc_ingest._connect_public("mixed.example.test", 443, doc_ingest.time.monotonic() + 10)
        create.assert_not_called()

    def test_https_redirect_pins_each_connection_and_keeps_original_tls_hostname(self):
        first = Mock(status=302)
        first.getheader.return_value = "https://docs.example.test/final?lang=ko"
        second = Mock(status=200, length=10, fp=None)
        second.read1.side_effect = [b"hello page", b""]
        responses = [first, second]

        def connection(*_args):
            result = Mock()
            result.getresponse.return_value.__enter__ = Mock(return_value=responses.pop(0))
            result.getresponse.return_value.__exit__ = Mock(return_value=False)
            return result

        sockets = [Mock(), Mock()]
        context = Mock()
        context.wrap_socket.return_value.fileno.return_value = 5
        with (
            patch.object(doc_ingest.http.client, "HTTPConnection", side_effect=connection) as http,
            patch.object(doc_ingest, "_connect_public", side_effect=sockets) as dial,
            patch.object(doc_ingest.ssl, "create_default_context", return_value=context),
        ):
            self.assertEqual(doc_ingest._fetch_public("https://example.test/page", max_bytes=20), b"hello page")
        self.assertEqual([args[:2] for args, _ in dial.call_args_list], [("example.test", 443), ("docs.example.test", 443)])
        self.assertEqual(http.call_args_list, [call("example.test", 443), call("docs.example.test", 443)])
        self.assertEqual(context.wrap_socket.call_args_list,
                         [call(sockets[0], server_hostname="example.test"),
                          call(sockets[1], server_hostname="docs.example.test")])

    def test_url_dispatch_uses_exact_host_names_and_rejects_credentials(self):
        fixture = ("Example", "Reference body", {"source_type": "web"})
        with (
            patch.object(doc_ingest.ne, "ensure_dirs"),
            patch.object(doc_ingest, "_finalize_study_item", return_value={"ok": True}),
            patch.object(doc_ingest, "extract_web_article", return_value=fixture) as article,
            patch.object(doc_ingest, "extract_youtube") as youtube,
            patch.object(doc_ingest, "extract_github") as github,
        ):
            article_url = "https://www.example.test/reading/youtube.com/guide"
            doc_ingest.ingest_url(article_url)
            article.assert_called_once_with(article_url)
            with self.assertRaises(ValueError):
                doc_ingest.ingest_url("https://account@example.test/notes")
            youtube.assert_not_called()
            github.assert_not_called()
        self.assertEqual(doc_ingest._youtube_watch("https://youtu.be/UCs7ABCD123?t=42"),
                         "https://www.youtube.com/watch?v=UCs7ABCD123")
        with self.assertRaises(ValueError):
            doc_ingest._youtube_watch("https://example.test/UCs7ABCD123")

    def test_github_uses_public_archive_without_git_or_link_traversal(self):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr("owner-project-main/README.md", "# 공개 문서")
            link = zipfile.ZipInfo("owner-project-main/docs/linked.md")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "README.md")
        with (
            patch.object(doc_ingest, "_fetch_public", return_value=blob.getvalue()) as fetch,
            patch.object(doc_ingest.subprocess, "run") as execute,
        ):
            repo, body, meta = doc_ingest.extract_github("https://github.com/owner/project/tree/main")
            with self.assertRaises(ValueError):
                doc_ingest.extract_github("https://example.test/owner/project")
            with self.assertRaises(ValueError):
                doc_ingest.extract_github("https://github.com/owner/project/issues/1")
        execute.assert_not_called()
        self.assertEqual(fetch.call_args.args[0], "https://api.github.com/repos/owner/project/zipball")
        self.assertEqual(fetch.call_args.kwargs["hosts"], {"api.github.com", "codeload.github.com"})
        self.assertEqual((repo, meta["files"]), ("owner/project", 1))
        self.assertIn("공개 문서", body)
        self.assertNotIn("linked.md", body)

    def test_youtube_subtitles_use_only_canonical_video_and_protected_subprocess_flags(self):
        def run(args, **kwargs):
            if "--dump-single-json" in args:
                return SimpleNamespace(stdout=json.dumps({"title": "교육 영상 fixture", "duration": 20}))
            out = Path(args[args.index("-o") + 1]).parent / "sub.ko.vtt"
            out.write_text("WEBVTT\n00:01.000 --> 00:20.000\n" + "공개 교육 자막 fixture. " * 16)
            return SimpleNamespace(stdout="")

        with (
            patch.object(doc_ingest.shutil, "which", return_value="/bin/sh"),
            patch.object(doc_ingest, "_youtube_proxy") as proxy,
            patch.object(doc_ingest.subprocess, "run", side_effect=run) as execute,
            patch.dict(os.environ, {"TEST_SECRET": "preserve outside yt-dlp"}),
        ):
            proxy.return_value.__enter__.return_value = "http://127.0.0.1:20180"
            title, body, meta = doc_ingest.extract_youtube("https://youtu.be/UCs7ABCD123?t=1", transcribe_audio=False)
        self.assertEqual((title, meta["method"]), ("교육 영상 fixture", "subtitles"))
        self.assertIn("공개 교육 자막 fixture", body)
        self.assertEqual(execute.call_count, 2)
        for args, kwargs in execute.call_args_list:
            argv = args[0]
            self.assertEqual(argv[-2:], ["--", "https://www.youtube.com/watch?v=UCs7ABCD123"])
            self.assertEqual(argv[argv.index("--proxy") + 1], "http://127.0.0.1:20180")
            self.assertTrue({"--ignore-config", "--no-plugin-dirs", "--no-playlist"} <= set(argv))
            self.assertNotIn("TEST_SECRET", kwargs["env"])
