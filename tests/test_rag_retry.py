import hashlib
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import notes_engine as engine


class RagRetryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = Path(temp.name)
        config = patch.multiple(
            engine,
            STATE_DIR=state,
            ITEMS_DIR=state / "items",
            DB_PATH=state / "index.db",
            INBOX_DIR=state / "inbox",
            STUDY_DIR=state / "study",
        )
        config.start()
        self.addCleanup(config.stop)

    def add_note(self, item_id, text, *, kind="transcript"):
        folder = engine.item_dir(item_id)
        (folder / "raw.txt").write_text(text, encoding="utf-8")
        (folder / "meta.json").write_text(json.dumps({
            "id": item_id, "kind": kind, "category": "study" if kind == "study" else "memo", "title": item_id,
        }), encoding="utf-8")
        engine.index_item(item_id)

    @staticmethod
    def embeddings(texts, **_):
        return [[1.0, 0.0] for _ in texts], "test-model"

    def test_rate_limit_cooldown_persists_and_only_missing_notes_are_retried(self):
        self.add_note("existing", "An existing note with enough content to be embedded.")
        self.add_note("empty", "Too short.")
        self.add_note("pending-a", "First document still needs to be indexed for vector search.")
        self.add_note("pending-b", "Second document still needs to be indexed for vector search.")
        with patch.object(engine, "embed_texts", side_effect=self.embeddings):
            engine.index_item_embeddings("existing")

        headers = Message()
        headers["Retry-After"] = "1800"
        limited = HTTPError("https://example.test", 429, "Rate limited", headers, None)
        with patch.object(engine.time, "time", return_value=1000), patch.object(
            engine, "embed_texts", side_effect=limited,
        ) as embed:
            first = engine.retry_missing_rag_index()
            self.assertEqual((first["status"], first["retry_after"], first["attempted"]), ("rate_limited", 2800, 1))
            self.assertEqual(engine.retry_missing_rag_index()["status"], "deferred")
            embed.assert_called_once()
            self.assertTrue(embed.call_args.kwargs["scheduled_retry"])

        with patch.object(engine.time, "time", return_value=2800), patch.object(
            engine, "embed_texts", side_effect=self.embeddings,
        ) as embed:
            recovered = engine.retry_missing_rag_index(limit=1)
            self.assertEqual(recovered["indexed"], 1)
            self.assertEqual(engine.retry_missing_rag_index()["indexed"], 1)
            self.assertEqual(engine.retry_missing_rag_index()["attempted"], 0)
            self.assertEqual(embed.call_count, 2)
            self.assertEqual(engine.rag_status()["indexed_items"], 3)

    def test_document_error_does_not_keep_other_notes_from_indexing(self):
        self.add_note("broken", "Content to exercise an embedding validation error response.")
        self.add_note("working", "A different document with enough content to be indexed.")
        invalid = HTTPError("https://example.test", 400, "Bad request", {}, None)
        with patch.object(engine, "embed_texts", side_effect=[invalid, ([[1.0]], "test-model")]) as embed:
            result = engine.retry_missing_rag_index()
            self.assertEqual((result["failed"], result["indexed"]), (1, 1))
            self.assertEqual(engine.retry_missing_rag_index()["attempted"], 0)
            self.assertEqual(embed.call_count, 2)

    def test_source_only_study_requires_an_explicit_build(self):
        self.add_note("source-only", "This study document was imported for local keyword search.", kind="study")
        self.add_note("with-notes", "This study document had explicitly generated AI study notes.", kind="study")
        (engine.item_dir("with-notes") / "views" / "study_guide.md").write_text(
            "The generated study guide can be included in the scheduled retry.", encoding="utf-8",
        )
        engine.index_item("with-notes")
        with patch.object(engine, "embed_texts", side_effect=self.embeddings) as embed:
            self.assertEqual(engine.retry_missing_rag_index()["indexed"], 1)
            embed.assert_called_once()
            self.assertTrue(all(text.startswith("with-notes") for text in embed.call_args.args[0]))
            with patch.object(engine.time, "sleep"):
                engine.build_rag_index()
            self.assertEqual(embed.call_count, 2)
            self.assertTrue(all(text.startswith("source-only") for text in embed.call_args.args[0]))
            self.assertEqual(engine.rag_status()["indexed_items"], 2)

    @unittest.skipIf(engine.fcntl is None, "POSIX file locks required")
    def test_scheduler_does_not_compete_with_another_embedding_writer(self):
        self.add_note("pending", "This document already has an embedding writer running.")
        with patch.object(engine, "embed_texts") as embed:
            with engine._rag_index_lock("scheduled-retry", blocking=True):
                self.assertEqual(engine.retry_missing_rag_index()["status"], "already_running")
            lock_name = hashlib.sha256(b"pending").hexdigest()
            with engine._rag_index_lock(lock_name, blocking=True):
                self.assertEqual(engine.retry_missing_rag_index()["attempted"], 0)
            embed.assert_not_called()
