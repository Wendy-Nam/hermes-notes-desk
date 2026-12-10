import shutil
import subprocess
import tempfile
import unittest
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

    def extract(self, path, **options):
        with (
            patch.object(doc_ingest.ne, "item_dir", return_value=self.item),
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
