import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import pdf_export


class PrintMarkdownTest(unittest.TestCase):
    def test_keeps_mermaid_source_inert_until_rendering(self):
        rendered = pdf_export.render_markdown(
            "  ~~~Mermaid\nflowchart LR\n  A[\"한국어\"] --> B[\"<script>\"]\n~~~\n"
            "\n| 도구 | 상세 |\n| --- | --- |\n| A \\| B | 예시 |\n"
            "<details><summary>확인 문제</summary>\n\n정답입니다.\n</details>\n"
        )
        self.assertIn('class="mermaid-diagram"><pre hidden>', rendered)
        self.assertIn("&lt;script&gt;", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("<td>A | B</td>", rendered)
        self.assertIn('<section class="print-quiz">\n<h4>확인 문제</h4>', rendered)

    def test_generated_svg_keeps_vector_shapes_in_isolated_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "diagram.html"
            source.write_text(
                '<!doctype html><h1>외부 문서</h1><svg viewBox="0 0 20 20">'
                '<svg width="20" height="20"><rect width="10" height="10"/><text>A & B &nbsp; C</text></svg>'
                '</svg><script>/* HTML outside SVG */</script>',
                encoding="utf-8",
            )
            rendered = pdf_export.supplemental_visuals([source], [])
            self.assertIn("<img src=\"data:image/svg+xml;base64,", rendered)
            self.assertNotIn("<script>", rendered)
            self.assertNotIn("외부 문서", rendered)

    @unittest.skipUnless(shutil.which("pdftotext"), "Poppler required for PDF text verification")
    def test_chromium_prints_korean_mermaid_and_marks_malformed_diagrams(self):
        try:
            pdf_export._chromium()
        except RuntimeError:
            self.skipTest("Chromium required for PDF rendering")
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "note.pdf"
            content = pdf_export.render_markdown(
                "## 한국어 본문\n\n~~~mermaid\nflowchart LR\n A[\"시작노드\"] --> B[\"끝노드\"]\n"
                "~~~\n\n~~~mermaid\nflowchart LR\n A -->>\n~~~"
            )
            failures = pdf_export.write_pdf(pdf, title="한국어 인쇄", category="강의", details=[], content=content)
            self.assertEqual(failures, 1)
            self.assertGreater(pdf.stat().st_size, 1000)
            extracted = subprocess.check_output(["pdftotext", str(pdf), "-"], encoding="utf-8")
            self.assertIn("한국어 본문", extracted)
            self.assertIn("시작노드", extracted)
            self.assertIn("끝노드", extracted)
            self.assertIn("Mermaid 문법을 확인하세요", extracted)
            self.assertNotIn("flowchart LR", extracted)
            self.assertNotIn("Syntax error in text", extracted)
