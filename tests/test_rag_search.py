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
            rerank.reset_mock()
            with patch.object(engine, "llm_chat", return_value=("Secondary operator on Thursday. [1]", "fake")) as answer:
                grounded = engine.rag_ask("Quasar Handoff", top_k=1)
            self.assertEqual(rerank.call_args.args[0], "Quasar Handoff")
            self.assertEqual(grounded["citations"][0]["item_id"], "source_document")
            self.assertIn("secondary operator on Thursday", str(answer.call_args))

    def test_title_only_matches_use_title_as_evidence(self):
        self.add_source("reference", "SpecificUniqueTitle", "Body of the document does not contain the searched word.")
        hit, = engine.rag_search("SpecificUniqueTitle", top_k=1)
        self.assertEqual((hit["section_hint"], hit["snippet"], hit["item_id"]), ("제목", "SpecificUniqueTitle", "reference"))
        self.assertEqual(engine.rag_search("WhollyAbsentToken"), [])

    def test_gemini_cooldown_serves_keyword_evidence_without_calling_provider(self):
        self.add_source("text_ready", "Lexical test", "The Quasar Handoff has a designated operator on Thursday.")
        with closing(engine.get_db()) as conn, conn:
            conn.execute("INSERT INTO rag_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                "summary", "text_ready", "view:detailed", "", 0,
                "A general review of training activities and handoff schedules.", "old",
                engine._pack_vec([1.0, 0.0]), 2, "fixture", "2031-01-01",
            ))
            conn.execute("INSERT INTO rag_retry_schedule VALUES ('provider', ?, ?)", (120, 1))
        with (
            patch.object(engine, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
            patch.object(engine.time, "time", return_value=100) as clock,
            patch.object(engine, "embed_texts", return_value=([[1.0, 0.0]], "fixture")) as provider,
        ):
            hit, = engine.rag_search("Quasar Handoff")
            self.assertEqual((hit["match_type"], hit["item_id"]), ("fts", "text_ready"))
            self.assertIn("designated operator", hit["text"])
            provider.assert_not_called()
            clock.return_value = 120
            self.assertTrue(engine.rag_search("Quasar Handoff"))
            provider.assert_called_once()

    def test_current_note_tutor_reranks_scoped_evidence_and_keeps_current_view(self):
        source = self.add_source("current", "Current Note", "Beginning of the document. " * 600
                                 + "\n\nFinalizing the Quasar Handoff requires a designated operator.")
        (source / "views" / "detailed.md").write_text("## Selection\n\nChosen existing view passage.", encoding="utf-8")
        engine.index_item("current")
        self.add_source("other", "Other Note", "Quasar Handoff is private to another workspace note.")
        with (
            patch("notes_jev.rerank_passages", side_effect=lambda q, hits, limit: hits[:limit]) as rerank,
            patch.object(engine, "llm_chat", return_value=("근거 [3]", "fixture")) as model,
        ):
            result = engine.ask_tutor("current", "Quasar Handoff", quote="Chosen existing view passage.",
                                      cite=True, view_key="detailed")
        query, hits, _ = rerank.call_args.args
        self.assertIn("Quasar Handoff", query)
        self.assertEqual([hit["item_id"] for hit in hits], ["current"])
        self.assertEqual(result["citations"][0]["view_key"], "raw")
        self.assertIn("designated operator", result["citations"][0]["snippet"])
        self.assertIn("Chosen existing view passage.", str(model.call_args))
        self.assertNotIn("private to another workspace", str(model.call_args))

    def test_glossary_aliases_use_active_rows_from_real_settings_shape(self):
        self.add_source("group_a", "Review", "하나빛 검토 결과를 확인했습니다.")
        payload = {"settings": {"people": [
            {"name": "하나빛", "aliases": ["루멘담당"]},
            {"name": "하나빛", "aliases": ["숨긴별칭"], "hidden": True},
        ]}}
        with patch.object(engine, "load_glossary", return_value=payload):
            hit, = engine.rag_search("루멘담당은")
            self.assertEqual(hit["item_id"], "group_a")
            self.assertFalse(engine.rag_search("숨긴별칭"))

    def test_current_note_without_embeddings_can_rerank_separate_timed_passages(self):
        first = "[00:03] Quasar Handoff was raised as a discussion item."
        later = "[00:59] Quasar Handoff now has a confirmed owner."
        transcript = f"{first}\n\n{'Intervening explanation. ' * 45}\n\n{later}"
        source = self.add_source("scoped_recording", "Fixture recording", transcript,
                                 kind="transcript", category="meeting")
        (source / "refined.md").write_text(transcript, encoding="utf-8")
        engine.index_item("scoped_recording")
        self.add_source("outside_scope", "Other recording", "Quasar Handoff was discussed elsewhere.")

        with (
            patch.object(engine, "embed_texts") as embed,
            patch("notes_jev._ask", return_value="p1") as ranker,
        ):
            hits = engine.rag_search("Quasar Handoff", item_ids=["scoped_recording"], top_k=2)
        embed.assert_not_called()
        state, _, purpose = ranker.call_args.args
        self.assertEqual(purpose, "notes.rag")
        self.assertIn(first, state["passages"]["p0"])
        self.assertIn(later, state["passages"]["p1"])
        self.assertEqual([hit["item_id"] for hit in hits], ["scoped_recording", "scoped_recording"])
        citation = engine._rag_passage_citation(hits[0], 1, hits[0]["text"])
        self.assertEqual((citation["view_key"], citation["timestamp"]), ("refined", "00:59"))
        self.assertIn(later, citation["snippet"])

    def test_chunk_hints_never_use_the_next_passage_timestamp(self):
        text = "## 배경\n첫 구간과 이어지는 설명입니다.\n[00:13] 발표자가 다음 주제를 소개했다.\n[00:42] 끝 설명입니다."
        chunks = engine._split_chunks_with_hints(text, max_chars=36, overlap=0)
        self.assertEqual([hint for hint, _ in chunks], ["배경", "[00:13]", "[00:42]"])
        for hint, content in chunks:
            if hint.startswith("["):
                self.assertIn(hint, content)

    def test_global_fts_links_matching_turn_and_keeps_neighboring_context(self):
        first = "**Speaker A** [00:04]\nWe started the review before the final presentation."
        later = "**Speaker B** [00:18]\nThe Quasar Handoff requires a second operator on Thursday."
        script = f"{first}\n\n{later}\n\n**Speaker A** [00:32]\nThe meeting then returned to the schedule."
        source = self.add_source("recording", "Synthetic recording", script, kind="transcript", category="meeting")
        (source / "refined.md").write_text(script, encoding="utf-8")
        audio = engine.INBOX_DIR / "sample.wav"
        audio.parent.mkdir(exist_ok=True)
        audio.touch()
        engine.save_meta("recording", {**engine.load_meta("recording"), "audio_path": str(audio)})
        engine.index_item("recording")

        hit, = engine.rag_search("Quasar Handoff", top_k=1)
        self.assertIn(first, hit["text"])
        citation = engine._rag_passage_citation(hit, 1, hit["text"])
        self.assertEqual((citation["view_key"], citation["timestamp"], citation["has_audio"]),
                         ("refined", "00:18", True))
        self.assertEqual(citation["snippet"], later)

        hit, = engine.rag_search("presentation Thursday", top_k=1)
        citation = engine._rag_passage_citation(hit, 1, hit["text"])
        self.assertEqual(citation["view_key"], "refined")
        self.assertEqual(citation["timestamp"], "")
        self.assertFalse(citation["has_audio"])

        with closing(engine.get_db()) as conn, conn:
            conn.execute("INSERT INTO rag_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                "previous_summary", "recording", "view:detailed", "", 0,
                "Introduction to the presentation and a recap of general procedures.", "old",
                engine._pack_vec([1.0, 0.0]), 2, "fixture", "2030-01-02",
            ))
        with patch.object(engine, "embed_texts", return_value=([[1.0, 0.0]], "fixture")):
            hits = engine.rag_search("Quasar Handoff", top_k=4)
        self.assertEqual({hit["source_kind"] for hit in hits}, {"view:detailed", "fts_fallback"})
        self.assertEqual([hit.get("timestamp") for hit in hits if hit["match_type"] == "fts"], ["00:18"])

    def test_korean_stopwords_and_glossary_alias_expansion_improve_precision(self):
        self.add_source(
            "irrelevant_find_all",
            "코딩 실습",
            '화자가 "이 컴퓨터에 있는 영수증 파일을 전부 찾아줘"라고 예시를 들었다.',
            kind="transcript",
            category="lecture",
        )
        self.add_source(
            "relevant_unfair",
            "예시 운영 회의",
            "이어서 Sample Speaker은 팀의 발표 순서가 바뀐 과정을 두고 부당함을 토로했다 (00:12:03).",
            kind="transcript",
            category="meeting",
        )
        glossary = {
            "settings": {
                "people": [
                    {"key": "sample", "name": "가상인물", "aliases": ["솔방울", "Sample Speaker", "가상"]},
                ],
                "organizations": [],
            }
        }
        with patch.object(engine, "load_glossary", return_value=glossary):
            hits = engine.rag_search("솔방울가상인물가 부당함을 느꼈을 상황을 전부 찾아줘", top_k=8)
        self.assertEqual([h["item_id"] for h in hits], ["relevant_unfair"])
        self.assertIn("부당함을 토로했다", hits[0]["text"])

    def test_person_evidence_requires_relevant_attributed_source_and_keeps_turn_time(self):
        glossary = {"settings": {"people": [
            {"name": "문가람", "aliases": ["가람"]},
            {"name": "Garam Moon", "aliases": ["가람"]},
        ]}}
        scripts = {
            "mention": "### 00:12:10\n동료：문가람님이 캘린더 주소를 공유했습니다.",
            "other": "### 00:12:10\n다른 화자：제가 그런 억울한 기분이 들었어요. 문가람님도 들었나요?",
            "reported_other": "### 00:12:10\nGaram Moon：제가 듣기로 다른 팀원이 억울했다고 합니다.",
            "example": "### 00:12:10\nGaram Moon：예를 들면 제가 억울하다고 말하는 사람이 있다고 가정하죠.",
            "negated": "### 00:12:10\nGaram Moon：저는 계약을 다시 논의해서 억울하지도 않습니다.",
            "script_evidence": (
                "### 00:01:30\n동료：문가람님이 캘린더를 공유했어요.\n\n"
                "### 00:12:10\n동료：다음 안건은 업무 분담입니다.\n"
                "Garam Moon：제가 맡지 않은 일까지 책임져야 했어요. 몹시 억울했어요.\n"
                "동료：일정은 다음 주입니다."
            ),
            "context_evidence": "### 00:20:35\nGaram Moon：저한테 계약을 그대로 서명하라고 강요해서 이유를 물었습니다.",
        }
        for note_id, script in scripts.items():
            source = self.add_source(note_id, note_id, script, kind="transcript", category="meeting")
            (source / "refined.md").write_text(script, encoding="utf-8")
            engine.save_meta(note_id, {**engine.load_meta(note_id), "source_type": "google_meet"})
            engine.index_item(note_id)
        with (
            patch.object(engine, "load_glossary", return_value=glossary),
            patch.object(engine, "embed_texts", side_effect=OSError("Unavailable")) as embed,
        ):
            hits = engine.rag_search("문가람이 억울했을 파트들을 찾아줘")
            self.assertEqual([h["item_id"] for h in hits], ["script_evidence", "context_evidence"])
            direct, situation = hits
            self.assertEqual((direct["view_key"], direct["timestamp"], direct["evidence_label"]),
                             ("refined", "00:12:10", "당사자의 직접 표현"))
            self.assertIn("Garam Moon：제가 맡지 않은 일", direct["citation_snippet"])
            self.assertEqual(situation["evidence_label"], "당사자가 겪었다고 말한 상황")
            self.assertFalse(engine.rag_search("문가람이 불안했던 부분을 찾아줘"))
            self.assertFalse(engine.rag_search("문가람이 억울했던 부분을 찾아줘", item_ids=["mention"]))
            result = engine.rag_ask("문가람이 불안했던 부분을 찾아줘")
            self.assertEqual(result["citations"], [])
            self.assertNotIn("인덱싱", result["answer"])
        embed.assert_not_called()

    def test_strict_injustice_search_reranks_only_attributed_concrete_harm(self):
        glossary = {"settings": {"people": [{"name": "하늘별", "aliases": ["루멘"]}]}}
        texts = {
            "harm_one": "제가 많이 억울했어요. 지난달 급여를 못 받았어요.",
            "harm_two": "저는 프로젝트에서 배제됐어요. 맡았던 일을 넘겼습니다.",
            "minor": "제가 부당함을 느꼈어요. 발표 순서가 바뀌었어요.",
            "other_person": "제가 억울했어요. 다른 사람이 프로젝트에서 배제됐어요.",
            "hypothetical": "제가 만약 프로젝트에서 배제됐다면 부당함을 느꼈을 거예요.",
        }
        for item_id, text in texts.items():
            folder = self.add_source(item_id, "비공개 예시 자료", text, kind="transcript", category="meeting")
            (folder / "refined.md").write_text(f"**하늘별** [00:15]\n\n{text}", encoding="utf-8")
            engine.index_item(item_id)
        query = "루멘/하늘별이 깊은 부당함을 느꼈을 법한 수준의 구간들만 찾아줘"

        def judge(state, questions, purpose):
            payload = str(state) + str(questions)
            for private in ("비공개 예시 자료", "하늘별", "루멘", "지난달", "프로젝트"):
                self.assertNotIn(private, payload)
            self.assertEqual(purpose, "notes.rag.evidence")
            return {key: {"noul": 0.91 if "lost job" in row["consequences"][0] else 0.71}
                    for key, row in state["candidates"].items()}

        with (
            patch.object(engine, "load_glossary", return_value=glossary),
            patch("notes_jev._ask_answers", side_effect=judge) as decide,
            patch.object(engine, "llm_chat") as answer,
        ):
            hits = engine.rag_search(query)
            self.assertEqual([hit["item_id"] for hit in hits], ["harm_two", "harm_one"])
            self.assertEqual([hit["timestamp"] for hit in hits], ["00:15", "00:15"])
            decide.assert_called_once()
            missing = engine.rag_ask(query, item_ids=["minor", "other_person", "hypothetical"])
            self.assertFalse(missing["citations"])
            self.assertIn("구체적인 근거를 찾지 못했습니다", missing["answer"])
            scoped = engine.ask_tutor("minor", query, cite=True, quote=texts["minor"])
            self.assertFalse(scoped["citations"])
            decide.assert_called_once()
            answer.assert_not_called()

        with (
            patch.object(engine, "load_glossary", return_value=glossary),
            patch("notes_jev._ask_answers", return_value=None),
        ):
            hits = engine.rag_search(query)
            self.assertEqual([hit["item_id"] for hit in hits], ["harm_one", "harm_two"])


    def test_scope_excludes_interviews_and_prefers_lessons(self):
        self.add_source("iv", "PM 면접", "협업 장점 협업 장점 협업 장점", kind="transcript", category="memo")
        self.add_source("meet", "주간 회의", "협업 장점 이야기", kind="transcript", category="meeting")
        self.add_source("lesson", "토요반 수업", "협업 장점", kind="transcript", category="tutoring_out")
        with patch("notes_jev.rerank_passages", side_effect=lambda q, hits, limit: hits[:limit]):
            base = [h["item_id"] for h in engine.rag_search("협업 장점")]
            scoped = [h["item_id"] for h in engine.rag_search(
                "협업 장점", scope={"exclude": {"면접"}, "prefer": {"tutoring_out"}})]
        self.assertIn("iv", base)
        self.assertNotIn("iv", scoped)
        self.assertEqual(scoped[0], "lesson")

class RagScopeTest(TestCase):
    def test_constraint_only_followups_inherit_topic_and_accumulate_filters(self):
        history = [
            {"role": "user", "content": "너가 생각하는 코치의 코칭 장점은 뭐야? 관련된 기록들만 쭉 찾아와서 분석해봐"},
            {"role": "assistant", "content": "답변"},
            {"role": "user", "content": "음? 전반적으로 여러 노트를 다 봐줘. 특히 수업."},
            {"role": "assistant", "content": "답변"},
        ]
        query, scope = engine._rag_scope("면접 말구!", history)
        self.assertNotIn("면접", query)
        self.assertIn("장점", query)
        self.assertEqual(scope["exclude"], {"면접"})
        self.assertEqual(scope["prefer"], {"tutoring_out", "lecture"})

    def test_substantive_question_does_not_inherit_and_only_filter(self):
        query, scope = engine._rag_scope("파이프라인 리뷰 방법을 수업만 보고 알려줘",
                                         [{"role": "user", "content": "면접 말고"}])
        self.assertEqual(scope, {"only": {"tutoring_out", "lecture"}})
        self.assertIn("파이프라인", query)
        self.assertEqual(engine._rag_scope("조금만 더 자세히 파이프라인 리뷰 설명")[1], {})
        self.assertEqual(engine._rag_scope("이거 말고 다른 예시 있어?")[1], {})

