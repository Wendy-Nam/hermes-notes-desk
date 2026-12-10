import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import doc_ingest


_REAL_WHICH = shutil.which

try:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
except ImportError:
    PdfWriter = None


@unittest.skipUnless(PdfWriter, "PDF import requires pypdf")
class PdfIngestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.item = self.root / "item"
        (self.item / "pages").mkdir(parents=True)
        self.calls = []

    def write_pdf(self, page_types):
        writer = PdfWriter()
        for kind in page_types:
            page = writer.add_blank_page(width=612, height=792)
            if kind == "blank":
                continue
            content = DecodedStreamObject()
            data = b""
            if kind in {"native", "mixed"}:
                text = (
                    b"Native text remains accurate and correct in this document"
                    if kind == "native" else b"Running header and digital page caption extend past thirty two characters"
                )
                data += b"BT /F0 12 Tf 20 750 Td (" + text + b") Tj ET "
                font = DictionaryObject({
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                })
                page[NameObject("/Resources")] = DictionaryObject({
                    NameObject("/Font"): DictionaryObject({NameObject("/F0"): font}),
                })
            if kind in {"image", "mixed"}:
                data += b"q 40 0 0 40 0 0 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \x00 EI Q"
            content.set_data(data)
            page[NameObject("/Contents")] = writer._add_object(content)
        path = self.root / "-sample.pdf"
        with path.open("wb") as stream:
            writer.write(stream)
        return path

    def process(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[0] == "tesseract":
            if args[1] == "--list-langs":
                return subprocess.CompletedProcess(args, 0, "eng\nkor\nosd\n")
            page = Path(args[1]).stem.removeprefix("ocr-")
            return subprocess.CompletedProcess(args, 0, f"{page}쪽 한국어 본문과 English content\n\f")
        if args[0] == "pdftoppm":
            if "-singlefile" in args:
                Image.new("L", (2, 2), 0).save(f"{args[-1]}.png")
            else:
                Path(f"{args[-1]}-1.png").touch()
        return subprocess.CompletedProcess(args, 0, "")

    def extract(self, path, *, gemini_ocr=None, **options):
        with (
            patch.dict(os.environ, {"NOTES_DESK_OCR_RUNTIME": str(self.root / "no-runtime")}),
            patch.object(doc_ingest.ne, "item_dir", return_value=self.item),
            patch.object(doc_ingest, "configured_pdf_ocr", return_value=gemini_ocr),
            patch.object(doc_ingest.shutil, "which", side_effect=lambda name: (
                name if name in {"tesseract", "pdftoppm"} else None if name == "pdftotext" else _REAL_WHICH(name)
            )),
            patch.object(doc_ingest.subprocess, "run", side_effect=self.process),
        ):
            return doc_ingest.extract_pdf(path, "study_example", **options)

    def test_scanned_pages_are_ocrd_after_preview_limit_without_templates(self):
        source = self.write_pdf(["image"] * 27)
        progress = []
        with patch.object(doc_ingest, "_describe_page_image") as vision:
            text, meta = self.extract(source, vision_cap=0, on_progress=progress.append)
        self.assertEqual(meta["pdf_ocr"], {
            "recognized_pages": list(range(1, 28)), "unreadable_pages": [], "blank_pages": [],
        })
        self.assertIn("## [p.27]\n27쪽 한국어 본문과 English content", text)
        self.assertIn("0/27쪽", progress[0])
        self.assertIn("27/27쪽", progress[-1])
        vision.assert_not_called()
        ocr = [call for call, _ in self.calls if call[0] == "tesseract" and call[1] != "--list-langs"]
        self.assertEqual(len(ocr), 27)
        self.assertTrue(all("kor+eng" in call and "preserve_interword_spaces=1" in call for call in ocr))
        self.assertTrue(all(not Path(call[1]).exists() for call in ocr))
        preview = [call for call, _ in self.calls if call[0] == "pdftoppm" and "-singlefile" not in call]
        self.assertEqual(preview[0][preview[0].index("-l") + 1], "24")

    def test_native_and_blank_pages_need_no_ocr_and_mixed_page_keeps_caption(self):
        text, meta = self.extract(self.write_pdf(["native", "blank", "mixed"]), vision_cap=0)
        self.assertIn("Native text remains accurate", text)
        self.assertIn("## [p.2]\n\n## [p.3]", text)
        self.assertIn("extend past thirty two characters\n\n[이미지 문자 인식]\n3쪽 한국어", text)
        self.assertEqual(meta["pdf_ocr"], {"recognized_pages": [3], "unreadable_pages": [], "blank_pages": [2]})

    def test_scan_without_ocr_tools_does_not_create_empty_note(self):
        path = self.write_pdf(["image"])
        with patch.object(doc_ingest.shutil, "which", side_effect=lambda name: (
            None if name in {"tesseract", "pdftoppm", "pdftotext"} else _REAL_WHICH(name)
        )):
            with self.assertRaisesRegex(ValueError, "본문을 찾지 못했습니다.*Tesseract"):
                doc_ingest.extract_pdf(path, "study_example", vision_cap=0)

    def test_genuinely_blank_document_reports_no_text(self):
        with self.assertRaisesRegex(ValueError, "본문을 찾지 못했습니다"):
            self.extract(self.write_pdf(["blank"]), vision_cap=0)
        self.assertEqual(self.calls, [])

    def test_rendered_white_scan_is_blank_not_unreadable(self):
        successful_process = self.process

        def process(args, **kwargs):
            if args[0] == "pdftoppm" and args[-1].endswith("ocr-2"):
                Image.new("L", (2, 2), 255).save(f"{args[-1]}.png")
                return subprocess.CompletedProcess(args, 0, "")
            return successful_process(args, **kwargs)

        self.process = process
        text, meta = self.extract(self.write_pdf(["native", "image", "image"]), vision_cap=0)
        self.assertIn("## [p.2]\n\n## [p.3]", text)
        self.assertEqual(meta["pdf_ocr"], {"recognized_pages": [3], "unreadable_pages": [], "blank_pages": [2]})
        self.assertNotIn("warning", meta)

    def test_scan_with_tiny_noise_and_no_words_is_blank(self):
        successful_process = self.process

        def process(args, **kwargs):
            if args[0] == "pdftoppm" and args[-1].endswith("ocr-2"):
                image = Image.new("L", (1000, 1000), 255)
                image.putpixel((150, 400), 167)
                image.save(f"{args[-1]}.png")
                return subprocess.CompletedProcess(args, 0, "")
            if args[0] == "tesseract" and "ocr-2.png" in args[1]:
                return subprocess.CompletedProcess(args, 0, "")
            return successful_process(args, **kwargs)

        self.process = process
        _, meta = self.extract(self.write_pdf(["native", "image"]), vision_cap=0)
        self.assertEqual(meta["pdf_ocr"], {"recognized_pages": [], "unreadable_pages": [], "blank_pages": [2]})

    def test_partial_ocr_failure_is_reported_without_dropping_native_text(self):
        successful_process = self.process

        def process(args, **kwargs):
            if args[0] == "tesseract" and "ocr-2.png" in args[1]:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return successful_process(args, **kwargs)

        self.process = process
        text, meta = self.extract(self.write_pdf(["native", "image"]), vision_cap=0)
        self.assertIn("Native text remains accurate", text)
        self.assertIn("## [p.2]", text)
        self.assertEqual(meta["pdf_ocr"]["unreadable_pages"], [2])
        self.assertIn("2쪽", meta["warning"])

    def test_low_quality_scan_is_retried_without_reprocessing_good_or_blank_pages(self):
        good = [
            "이 안내문은 각 단계에서 준비할 항목을 설명합니다.",
            "신청에 필요한 서류를 미리 확인해 주세요.",
            "작성한 신청서는 정해진 날짜까지 제출하세요.",
            "문의 사항은 담당 부서에 전달해 주세요.",
        ]
        damaged = [good[0], "신청에 필요한 94083가나다를 미리 확인해 주세요.", *good[2:]]
        alternate_fallback = [*damaged[:2], "작성한 신청서는 이미 담당 부서에 제출했습니다.", damaged[3]]
        calls = []
        normal_process = self.process

        def page_result(lines, confidence):
            return {
                "boxes": [
                    [[10, y], [610, y], [610, y + 24], [10, y + 24]]
                    for y in range(10, 40 * len(lines) + 10, 40)
                ],
                "texts": lines,
                "scores": [confidence] * len(lines),
            }

        def recognize(image, *, retry=False):
            page = int(image.stem.removeprefix("ocr-"))
            calls.append((page, retry))
            if page == 2:
                return page_result(good, 0.97)
            if retry:
                # A seemingly confident result is not enough if it drops lines.
                return page_result(good if page == 3 else [good[0]], 0.97)
            return page_result(damaged, 0.82)

        def process(args, **kwargs):
            if args[0] == "pdftoppm" and "-singlefile" in args:
                page = int(Path(args[-1]).stem.removeprefix("ocr-"))
                Image.new("L", (750, 260), 255 if page == 5 else 175).save(f"{args[-1]}.png")
                return subprocess.CompletedProcess(args, 0, "")
            if args[0] == "tesseract" and args[1] != "--list-langs":
                page = int(Path(args[1]).stem.removeprefix("ocr-"))
                lines = {2: good, 3: damaged, 4: alternate_fallback}[page]
                return subprocess.CompletedProcess(args, 0, "\n".join(lines))
            return normal_process(args, **kwargs)

        self.process = process
        with patch.object(doc_ingest, "korean_pages", return_value=nullcontext(recognize)):
            text, meta = self.extract(self.write_pdf(["native", "image", "image", "image", "image"]), vision_cap=0)

        self.assertEqual(sorted(calls), [(2, False), (3, False), (3, True), (4, False), (4, True)])
        self.assertIn("## [p.3]\n" + "\n".join(good), text)
        self.assertIn("## [p.4]\n" + "\n".join(damaged), text)
        self.assertEqual(meta["pdf_ocr"]["recognized_pages"], [2, 3, 4])
        self.assertEqual(meta["pdf_ocr"]["blank_pages"], [5])
        self.assertEqual(meta["pdf_ocr"]["retried_pages"], [3, 4])
        self.assertEqual(meta["pdf_ocr"]["improved_pages"], [3])
        self.assertIn(4, meta["pdf_ocr"]["review_pages"])

    def test_tesseract_fallback_retries_empty_scan_without_optional_worker(self):
        normal_process = self.process
        modes = []
        recovered = "희미한 글자가 두 번째 문자 인식에서 복구됐습니다."

        def process(args, **kwargs):
            if args[0] == "tesseract" and args[1] != "--list-langs":
                psm = args[args.index("--psm") + 1]
                modes.append(psm)
                return subprocess.CompletedProcess(args, 0, recovered if psm == "11" else "")
            return normal_process(args, **kwargs)

        self.process = process
        with patch.object(doc_ingest, "korean_pages", return_value=nullcontext(lambda image, **kwargs: {})):
            text, meta = self.extract(self.write_pdf(["image"]), vision_cap=0)

        self.assertEqual(modes, ["3", "11"])
        self.assertIn(recovered, text)
        self.assertEqual(meta["pdf_ocr"]["retried_pages"], [1])
        self.assertEqual(meta["pdf_ocr"]["improved_pages"], [1])
        self.assertEqual(meta["pdf_ocr"]["unreadable_pages"], [])

    def test_gemini_reads_only_review_pages_and_keeps_uncertain_or_failed_pages_listed(self):
        source = self.write_pdf(["native", "image", "blank", "image", "mixed", "image"])
        local = (
            "Read the application guide before you reserve an appointment. "
            "Bring your receipt and identification to the front desk. "
            "The staff will check th0se documents during the appointment."
        )
        corrected = local.replace("th0se", "those")
        originals = {2: "Local OCR already read this page correctly.", 4: local, 5: local, 6: local}
        local_review = {"retried_pages": [4, 5, 6], "review_pages": [4, 5, 6]}
        seen = []
        progress = []

        def gemini_read(image):
            self.assertTrue(image.is_file())
            seen.append(image)
            page = int(image.stem.removeprefix("page-"))
            if page == 6:
                raise TimeoutError()
            return corrected, page == 5

        with patch.object(doc_ingest, "_pdf_ocr_pages", return_value=(originals, set(), "", local_review)):
            text, meta = self.extract(source, gemini_ocr=gemini_read, vision_cap=0, preview_cap=1, on_progress=progress.append)

        self.assertEqual(sorted(p.stem for p in seen), ["page-4", "page-5", "page-6"])
        self.assertFalse(any(path.exists() for path in seen))
        self.assertIn("Native text remains accurate", text)
        self.assertIn("## [p.2]\nLocal OCR already read this page correctly.", text)
        self.assertIn(f"## [p.4]\n{corrected}", text)
        self.assertIn(f"extend past thirty two characters\n\n[이미지 문자 인식]\n{corrected}", text)
        self.assertIn(f"## [p.6]\n{local}", text)
        self.assertEqual(meta["pdf_ocr"]["blank_pages"], [3])
        self.assertEqual(meta["pdf_ocr"]["gemini_attempted_pages"], [4, 5, 6])
        self.assertEqual(meta["pdf_ocr"]["gemini_applied_pages"], [4, 5])
        self.assertEqual(meta["pdf_ocr"]["gemini_failed_pages"], [6])
        self.assertEqual(meta["pdf_ocr"]["review_pages"], [5, 6])
        self.assertIn("3/3쪽", progress[-1])

    def test_gemini_can_recover_an_unreadable_page_without_requesting_a_diagram_summary(self):
        source = self.write_pdf(["image"])
        recovered = "The receipt was printed behind the dark cover."
        with (
            patch.object(doc_ingest, "_pdf_ocr_pages", return_value=({1: ""}, set(), "", {"review_pages": [1]})),
            patch.object(doc_ingest, "_describe_page_image") as describe,
        ):
            text, meta = self.extract(source, gemini_ocr=lambda path: (recovered, False), vision_cap=1)
        describe.assert_not_called()
        self.assertIn(recovered, text)
        self.assertEqual(meta["pdf_ocr"]["recognized_pages"], [1])
        self.assertEqual(meta["pdf_ocr"]["unreadable_pages"], [])
        self.assertEqual(meta["pdf_ocr"]["review_pages"], [])

    def test_gemini_transcription_with_low_coverage_or_an_inserted_page_heading_is_rejected(self):
        baseline = (
            "등록 기간보다 일찍 모든 지원 서류를 준비해 주세요. 제출처가 바뀌었으니 안내문을 확인하세요. "
            "문의는 담당 창구로 부탁합니다. 마감 기한을 지켜 주시면 담당자가 서류를 검토합니다. "
        ) * 3
        self.assertFalse(doc_ingest._gemini_ocr_matches_local(baseline[:40], baseline))
        self.assertFalse(doc_ingest._gemini_ocr_matches_local("기차 노선 공사 보고와 여름철 요금 변경 안내. " * 12, baseline))
        self.assertFalse(doc_ingest._gemini_ocr_matches_local(f"## [p.100]\n{baseline}", baseline))
        self.assertTrue(doc_ingest._gemini_ocr_matches_local(baseline.replace("지원 서류", "신청 서류"), baseline))

    def test_flat_colored_divider_skips_retry_but_visible_ink_does_not(self):
        normal_process = self.process

        def process(args, **kwargs):
            if args[0] == "pdftoppm" and "-singlefile" in args:
                image = Image.new("L", (300, 600), 134)
                image.paste(255, (0, 0, 10, 600))
                if args[-1].endswith("ocr-3"):
                    image.paste(15, (140, 180, 145, 184))
                image.save(f"{args[-1]}.png")
                return subprocess.CompletedProcess(args, 0, "")
            if args[0] == "tesseract" and args[1] != "--list-langs":
                return subprocess.CompletedProcess(args, 0, "")
            return normal_process(args, **kwargs)

        self.process = process
        _, meta = self.extract(self.write_pdf(["native", "image", "image"]), vision_cap=0)

        self.assertEqual(meta["pdf_ocr"]["blank_pages"], [2])
        self.assertEqual(meta["pdf_ocr"]["unreadable_pages"], [3])
        self.assertEqual(meta["pdf_ocr"]["retried_pages"], [3])

    def test_vision_can_describe_visual_document_without_recognizable_words(self):
        successful_process = self.process

        def process(args, **kwargs):
            if args[0] == "tesseract" and args[1] != "--list-langs":
                return subprocess.CompletedProcess(args, 0, "")
            return successful_process(args, **kwargs)

        self.process = process
        with patch.object(doc_ingest, "_describe_page_image", return_value="Diagram information"):
            text, meta = self.extract(self.write_pdf(["image"]), vision_cap=1)
        self.assertIn("Diagram information", text)
        self.assertEqual(meta["pdf_ocr"]["unreadable_pages"], [1])
        self.assertEqual(meta["vision_pages"], 1)

    def test_vision_uses_actual_page_number_when_preview_has_a_gap(self):
        plain_process = self.process

        def process(args, **kwargs):
            if args[0] == "pdftoppm" and "-singlefile" not in args:
                Path(f"{args[-1]}-03.png").touch()
                return subprocess.CompletedProcess(args, 0, "")
            return plain_process(args, **kwargs)

        self.process = process
        with patch.object(doc_ingest, "_describe_page_image", return_value="Diagram information") as vision:
            text, meta = self.extract(self.write_pdf(["native", "blank", "image"]), vision_cap=1)
        self.assertEqual(meta["vision_pages"], 1)
        self.assertIn("3쪽 한국어 본문과 English content\n[슬라이드/도표 시각 해설]\nDiagram information", text)
        self.assertEqual(vision.call_args.args[1], 3)
