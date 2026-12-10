import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.korean_pdf_ocr import correct_regions, korean_pages, merge_page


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

    def test_joins_aligned_page_numbers_to_contents_rows(self):
        entries = [(5, i * 14, f"Chapter {i}") for i in range(1, 7)]
        references = [(120, i * 14 + 1, str(i * 5)) for i in range(1, 7)]
        rows = [(5, 0, "Contents"), *entries, *references]
        self.assertEqual(
            merge_page(result(rows), "").splitlines(),
            ["Contents", *(f"Chapter {i} {i * 5}" for i in range(1, 7))],
        )

    def test_leaves_misaligned_number_column_unpaired(self):
        entries = [(5, i * 14, f"Chapter {i}") for i in range(1, 7)]
        references = [(120, i * 14 + 7, str(i * 5)) for i in range(1, 7)]
        rows = [*entries, *references]
        self.assertEqual(merge_page(result(rows), "").splitlines(), [row[2] for row in rows])

    def test_reads_uneven_columns_before_pairing_section_references(self):
        left = [(5, i * 14, f"Left {i}") for i in range(1, 17)]
        right = [(150, i * 14, f"Right {i}") for i in range(1, 7)]
        # The first folio sits well to the right of its heading, but falls
        # immediately before the next column.
        refs = [(110, 14, "p.12"), (215, 14, "p.34")]
        rows = sorted([*left, *right, *refs], key=lambda row: (row[1], row[0]))
        baseline = "\n".join(
            ["Left 1 p.12", *(row[2] for row in left[1:]),
             "Right 1", "p.34", *(row[2] for row in right[1:])]
        )
        lines = merge_page(result(rows), baseline).splitlines()
        self.assertEqual(lines[:2], ["Left 1 p.12", "Left 2"])
        self.assertEqual(lines[15:19], ["Left 16", "", "Right 1 p.34", "Right 2"])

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

    def test_region_retry_changes_only_the_aligned_low_confidence_text(self):
        originals = [
            "신청서 제출 전 접주 안내를 확인하세요.",
            "승인서 제출 전 접주 안내를 확인하세요.",
            "계약서 제출 전 접주 안내를 확인하세요.",
        ]
        baseline = "\n\n".join(originals)
        tsv_rows = [
            "level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext",
        ]
        retry = {"boxes": [], "texts": [], "scores": []}
        for n, text in enumerate(originals, 1):
            left, top = 20, 50 * n
            right = left
            for token in text.split():
                conf = 45 if token == "접주" and n != 2 else 96
                width = len(token) * 12
                tsv_rows.append(f"5\t1\t1\t{n}\t{right}\t{top}\t{width}\t18\t{conf}\t{token}")
                right += width + 6
            # A low-confidence word in another part of the scan is not evidence.
            top += 500 if n == 3 else 0
            retry["boxes"].append([[left, top], [right, top], [right, top + 18], [left, top + 18]])
            retry["texts"].append(text.replace("접주", "접수"))
            retry["scores"].append(0.97)

        expected = [originals[0].replace("접주", "접수"), *originals[1:]]
        self.assertEqual(
            correct_regions(baseline, "\n".join(tsv_rows), {}, retry),
            "\n\n".join(expected),
        )

    def test_optional_runtime_unavailable(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"NOTES_DESK_OCR_RUNTIME": tmp}),
            korean_pages(Path(tmp)) as read,
        ):
            self.assertEqual(read(Path(tmp) / "page.png"), {})
            self.assertEqual(read(Path(tmp) / "page.png", retry=True), {})
