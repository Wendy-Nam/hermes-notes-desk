import tempfile
import unittest
from pathlib import Path

from scripts.korean_pdf_ocr import korean_pages, merge_page


def result(lines):
    return {
        "boxes": [
            [[x, y], [x + 20, y], [x + 20, y + 4], [x, y + 4]] for x, y, _ in lines
        ],
        "texts": [text for _, _, text in lines],
        "scores": [0.97] * len(lines),
    }


class KoreanPdfOcrTest(unittest.TestCase):
    def test_keeps_recognized_letters_and_borrows_only_spacing(self):
        value = merge_page(
            result([(1, 1, "세계공용어로서사용한다 2009")]),
            "세계 공용어로서 사용한다 2004",
        )
        self.assertEqual(value, "세계 공용어로서 사용한다 2009")

    def test_reads_separated_columns_top_to_bottom(self):
        rows = [
            (x, y, word + str(y))
            for y in range(1, 7)
            for x, word in [(5, "left"), (70, "right")]
        ]
        self.assertEqual(
            merge_page(result(rows), "").split(),
            [word + str(y) for word in ("left", "right") for y in range(1, 7)],
        )

    def test_keeps_a_more_complete_fallback(self):
        self.assertEqual(
            merge_page(
                result([(0, 0, "누락")]),
                "기존 복사본에는 더 많은 내용이 담겨 있습니다.",
            ),
            "기존 복사본에는 더 많은 내용이 담겨 있습니다.",
        )

    def test_preserves_small_english_lines_missing_from_otherwise_full_page(self):
        line = "Find the correct answer to each exercise before the next meeting."
        baseline = line + "\nDo not skip."
        self.assertEqual(merge_page(result([(0, 0, line)]), baseline), baseline)

    def test_optional_runtime_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp, korean_pages(Path(tmp)) as enhance:
            self.assertEqual(enhance(Path(tmp) / "page.png", "원문"), "원문")
