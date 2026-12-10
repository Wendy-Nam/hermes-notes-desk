import hashlib
import json
import tempfile
import unittest
from email.message import Message
from contextlib import closing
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

    def test_search_status_counts_only_current_clean_vectors_in_scope(self):
        self.add_note("clean", "Clean recording with a complete set of vectors.")
        self.add_note("dirty", "Edited recording with old vectors in storage.")
        self.add_note("keywords-only", "A source-only document prepared for keyword search.", kind="study")
        with patch.object(engine, "embed_texts", side_effect=self.embeddings):
            engine.index_item_embeddings("clean")
            engine.index_item_embeddings("dirty")
        engine.mark_rag_dirty("dirty")
        with closing(engine.get_db()) as db, db:
            db.execute("INSERT INTO rag_retry_schedule VALUES ('provider', 1200, 1)")
        settings = {"GEMINI_API_KEY": "fixture-key", "NOTES_DESK_EMBED_MODEL": "test-model"}
        with patch.object(engine, "runtime_config", return_value=settings), patch.object(engine.time, "time", return_value=1100):
            whole = engine.rag_status()
            memo = engine.rag_status(category="memo")
            study = engine.rag_status(category="study")
        self.assertEqual((whole["total_items"], whole["keyword_indexed_items"], whole["indexed_items"]), (3, 3, 2))
        self.assertEqual((memo["total_items"], memo["semantic_indexed_items"], memo["pending_refresh_items"]), (2, 1, 1))
        self.assertEqual((study["keyword_indexed_items"], study["semantic_indexed_items"]), (1, 0))
        self.assertEqual((memo["semantic_pending_items"], study["semantic_pending_items"]), (1, 0))
        self.assertEqual(whole["provider_retry_after"], 1200)
        with patch.object(engine, "runtime_config", return_value={**settings, "NOTES_DESK_EMBED_MODEL": "new-model"}):
            self.assertEqual(engine.rag_status()["semantic_indexed_items"], 0)
            self.assertIsNone(engine.rag_status()["provider_retry_after"])
        with patch.object(engine, "runtime_config", return_value={}):
            self.assertFalse(engine.rag_status()["semantic_configured"])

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

    def test_edit_429_keeps_other_chunks_and_retries_partial_index(self):
        item_id = "edited"
        self.add_note(item_id, "Recording original retained for unaffected script context.")
        note = engine.item_dir(item_id)
        (note / "views" / "detailed.md").write_text("Previously indexed detailed note with older terminology.")
        engine.index_item(item_id)
        with patch.object(engine, "embed_texts", side_effect=self.embeddings):
            self.assertEqual(engine.index_item_embeddings(item_id)["chunks"], 2)

        limited = HTTPError("https://example.test", 429, "Rate limited", {}, None)
        with patch.object(engine, "embed_texts", side_effect=limited) as embed:
            saved = engine.save_view_edit(
                item_id, "detailed", "Edited detailed note includes updated terminology.", _defer_embeddings=True,
            )
            self.assertTrue(saved["ok"])
            embed.assert_not_called()
            self.assertEqual(engine.rag_status()["pending_refresh_items"], 1)
            with closing(engine.get_db()) as db:
                self.assertEqual(
                    [row["source_kind"] for row in db.execute("SELECT source_kind FROM rag_chunks WHERE item_id = ?", (item_id,))],
                    ["source"],
                )
            self.assertEqual(engine.retry_note_embeddings(item_id)["status"], "rate_limited")
            self.assertEqual(engine.retry_note_embeddings(item_id)["status"], "deferred")
            embed.assert_called_once()

        with patch.object(engine.time, "time", return_value=10**12), patch.object(
            engine, "embed_texts", side_effect=self.embeddings,
        ) as embed:
            self.assertEqual(engine.retry_missing_rag_index(limit=1)["indexed"], 1)
            self.assertTrue(embed.call_args.kwargs["scheduled_retry"])
            self.assertEqual(engine.rag_status()["pending_refresh_items"], 0)
            self.assertEqual(engine.retry_missing_rag_index()["attempted"], 0)
        with closing(engine.get_db()) as db:
            indexed = dict(db.execute("SELECT source_kind, text FROM rag_chunks WHERE item_id = ?", (item_id,)))
        self.assertIn("updated terminology", indexed["view:detailed"])
        self.assertIn("Recording original", indexed["source"])

    def test_reindex_does_not_clear_a_newer_dirty_generation(self):
        item_id = "edited-again"
        self.add_note(item_id, "Sufficient dialogue to survive concurrent index refresh.")
        self.assertTrue(engine.mark_rag_dirty(item_id))
        self.assertFalse(engine.mark_rag_dirty("missing"))

        def requeue(batch, **kwargs):
            self.assertTrue(engine.mark_rag_dirty(item_id))
            return self.embeddings(batch, **kwargs)

        with patch.object(engine, "embed_texts", side_effect=requeue):
            self.assertTrue(engine.index_item_embeddings(item_id)["skipped"])
        self.assertEqual(engine.rag_status()["pending_refresh_items"], 1)
        self.assertTrue(engine.delete_item(item_id))
        self.assertEqual(engine.rag_status()["pending_refresh_items"], 0)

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
