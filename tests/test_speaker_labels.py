import unittest

import notes_engine as engine


class SpeakerLabelTest(unittest.TestCase):
    def test_labels_and_junk_lines_are_cleaned(self):
        self.assertEqual(engine._clean_speaker_labels(["화자1(면접관)", "지원자(GTM 엔지니어 지원자)"]), ["면접관", "지원자"])
        text = ("1. 정밀 교정된 대화 텍스트 전문 검토 완료.\n\n**화자1 (면접관)** [12:26]\nQ. 저희 공고는?\n---\n"
                "**Next Action:**\n`git status` 실행하여 확인.\n`**지원자**` [57:36] 내년에는 **중요**")
        out = engine._normalize_speakers(text, ["면접관", "지원자"])
        self.assertEqual(engine._normalize_speakers("**지원者** 네", ["면접관", "지원자"]), "**지원자** 네")
        self.assertEqual(out, "\n**면접관** [12:26]\n저희 공고는?\n**지원자** [57:36] 내년에는 **중요**")


    def test_related_search_syllables_are_glued(self):
        self.assertEqual(engine._tidy_related("컨 시언 스 파트너스 기업 정보"), "컨시언스파트너스 기업 정보")
        self.assertEqual(engine._tidy_related("릴리스 AI 사용법"), "릴리스 AI 사용법")


if __name__ == "__main__":
    unittest.main()
