from contextlib import closing
import tempfile
from collections import Counter
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import notes_engine as engine


class RagSearchTest(TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        config = patch.multiple(engine, STATE_DIR=root, DB_PATH=root / "index.db", ITEMS_DIR=root / "items",
                                STUDY_DIR=root / "study", INBOX_DIR=root / "inbox")
        config.start()
        self.addCleanup(config.stop)

    def add_source(self, item_id, title, text, kind="study", category="study"):
        folder = engine.item_dir(item_id)
        (folder / "raw.txt").write_text(text, encoding="utf-8")
        engine.save_meta(item_id, {"title": title, "kind": kind, "category": category})
        engine.index_item(item_id)
        return folder

    def test_returns_source_only_passage_alongside_unrelated_vectors_with_filters(self):
        source = self.add_source("source_document", "Imported meeting record", (
            "Context unrelated to the lookup. " * 110
            + "\nThe Quasar Handoff rollout uses the designated secondary operator on Thursday."
        ))
        (source / "views" / "executive.md").write_text("Quasar appears here without the other keywords.", encoding="utf-8")
        engine.index_item("source_document")
        self.add_source("embedded_other", "Other recording", "Long transcript of an unrelated recording. " * 90,
                        kind="transcript", category="lecture")
        with closing(engine.get_db()) as conn, conn:
            for idx in range(4):
                conn.execute("INSERT INTO rag_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                    f"original_chunk_{idx}", "embedded_other", "qa", "", idx,
                    f"Unrelated passage number {idx} only backed by semantic indexing.", "hash",
                    engine._pack_vec([1.0, 0.0]), 2, "fixture", "2026-12-06",
                ))
        with patch.object(engine, "embed_texts", return_value=([[1.0, 0.0]], "fixture")) as embed, \
             patch("notes_jev.rerank_passages", side_effect=lambda q, hits, limit: hits[:limit]) as rerank:
            hits = engine.rag_search("Quasar Handoff", top_k=8)
            self.assertEqual([h["item_id"] for h in hits], ["source_document", "embedded_other", "embedded_other"])
            self.assertEqual(Counter(h["match_type"] for h in hits), {"fts": 1, "semantic": 2})
            self.assertEqual(hits[0]["chunk_id"], "source_document")
            self.assertEqual(hits[0]["section_hint"], "원본")
            self.assertIn("secondary operator on Thursday", hits[0]["text"])
            self.assertNotIn("without the other keywords", hits[0]["text"])
            self.assertTrue(all(h["chunk_id"].startswith("original_chunk_") for h in hits[1:]))
            self.assertEqual(rerank.call_args.args[0], "Quasar Handoff")
            self.assertEqual(engine.rag_search("Quasar Handoff", top_k=1)[0]["item_id"], "source_document")
            embed.reset_mock()
            matches = engine.rag_search("Quasar Handoff", kind="study", category="study", item_ids=["source_document"])
            self.assertEqual([h["chunk_id"] for h in matches], ["source_document"])
            embed.assert_not_called()
            misses = engine.rag_search("Quasar Handoff", category="wrong", item_ids=["source_document"])
            self.assertFalse(misses)
            with patch.object(engine, "llm_chat", return_value=("Secondary operator on Thursday. [1]", "fake")) as answer:
                grounded = engine.rag_ask("Quasar Handoff", top_k=1)
            self.assertEqual(grounded["citations"][0]["item_id"], "source_document")
            self.assertIn("secondary operator on Thursday", str(answer.call_args))

    def test_title_only_matches_use_title_as_evidence(self):
        self.add_source("reference", "SpecificUniqueTitle", "Body of the document does not contain the searched word.")
        hit, = engine.rag_search("SpecificUniqueTitle", top_k=1)
        self.assertEqual((hit["section_hint"], hit["snippet"], hit["item_id"]), ("제목", "SpecificUniqueTitle", "reference"))
        self.assertEqual(engine.rag_search("WhollyAbsentToken"), [])

    def test_chunk_hints_never_use_the_next_passage_timestamp(self):
        text = "## 배경\n첫 구간과 이어지는 설명입니다.\n[00:13] 발표자가 다음 주제를 소개했다.\n[00:42] 끝 설명입니다."
        chunks = engine._split_chunks_with_hints(text, max_chars=36, overlap=0)
        self.assertEqual([hint for hint, _ in chunks], ["배경", "[00:13]", "[00:42]"])
        for hint, content in chunks:
            if hint.startswith("["):
                self.assertIn(hint, content)
