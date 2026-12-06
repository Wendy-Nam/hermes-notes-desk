import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import pdf_export


class PrintMarkdownTest(unittest.TestCase):
    def test_hidden_diagram_references_remove_one_duplicate_and_preserve_text(self):
        chart = 'flowchart TD\r\n A["남는 도해"] --> B["완료"]'
        literal_link = "![코드 예시](./diagrams/view_example.svg)"
        generated = "![삭제한 도해](diagrams/view_example.svg)"
        note = (
            f"전 문단\r\n```mermaid\r\n{chart}\r\n```\r\n중간 문단\r\n"
            f"~~~~Mermaid\r\n{chart}\r\n~~~~\r\n뒤 문단\r\n"
            f"{generated}\r\n\r\n```md\r\n{literal_link}\r\n```\r\n"
            "![남는 이미지](./images/view_photo.png)\r\n"
        )
        refs = pdf_export.diagram_references(note)
        self.assertEqual([entry["kind"] for entry in refs], ["inline_mermaid", "inline_mermaid", "inline_asset", "inline_image"])
        self.assertEqual([entry["occurrence"] for entry in refs], [0, 1, 0, 0])
        self.assertEqual(refs[1]["source"], chart.replace("\r\n", "\n"))
        self.assertEqual(note[refs[2]["start"]:refs[2]["end"]], generated)
        filtered = pdf_export.hide_diagram_references(note, [refs[0], refs[2]])
        self.assertNotIn("```mermaid", filtered)
        self.assertIn(f"~~~~Mermaid\r\n{chart}\r\n~~~~", filtered)
        self.assertIn(literal_link, filtered)
        self.assertNotIn(generated, filtered)
        self.assertIn("view_photo.png", filtered)
        rendered = pdf_export.render_markdown(filtered)
        self.assertEqual(rendered.count('class="mermaid-diagram"'), 1)
        self.assertIn("전 문단", rendered)
        self.assertIn("중간 문단", rendered)
        self.assertIn("뒤 문단", rendered)

    def test_in_paragraph_and_list_diagrams_ignore_escaped_and_inline_code_literals(self):
        file = "view_same.svg"
        match = f"![실제 도해](./diagrams/{file})"
        note = (
            f"`{match}`\n\n{match}\n\n첫 설명 {match} 끝 설명\n\n"
            f"- 앞 설명 {match} 뒤 설명\n\n``여러 줄\n{match}\n코드``\n\n\\{match}"
        )
        refs = pdf_export.diagram_references(note)
        self.assertEqual([entry["occurrence"] for entry in refs], [0, 1, 2])
        self.assertTrue(all(note[entry["start"]:entry["end"]] == match for entry in refs))
        filtered = pdf_export.hide_diagram_references(note, refs[1:])
        self.assertIn("첫 설명  끝 설명", filtered)
        self.assertIn("- 앞 설명  뒤 설명", filtered)
        self.assertIn(f"\n\n{match}\n\n", filtered)
        self.assertIn(f"`{match}`", filtered)
        self.assertIn(f"\n{match}\n코드", filtered)
        self.assertTrue(filtered.endswith(f"\\{match}"))

    def test_titled_and_angle_diagram_destinations_skip_html_comments_and_indented_code(self):
        file = "view_same.svg"
        base = f"![도해](./diagrams/{file})"
        titled = f'![제목 있음](./diagrams/{file} "제목")'
        angle = f"![꺾쇠 주소](<./diagrams/{file}> '제목')"
        note = (
            f"<!--\n{base}\n```mermaid\nflowchart TD\nA[예시]\n```\n-->\n\n"
            f"    {base}\n\n\t{base}\n\n{base}\n\n글 <!-- {base} --> {titled}\n\n"
            f"- 항목\n\n    {angle}\n\n마지막 {base}"
        )
        refs = pdf_export.diagram_references(note)
        self.assertEqual([entry["occurrence"] for entry in refs], [0, 1, 2, 3])
        self.assertEqual([note[entry["start"]:entry["end"]] for entry in refs], [base, titled, angle, base])
        filtered = pdf_export.hide_diagram_references(note, refs[1:3])
        self.assertIn(f"글 <!-- {base} --> ", filtered)
        self.assertIn(f"\n    {base}\n\n\t{base}", filtered)
        self.assertIn(f"마지막 {base}", filtered)
        self.assertNotIn(titled, filtered)
        self.assertNotIn(angle, filtered)

    def test_hidden_inline_poster_keeps_text_code_and_other_references_to_same_image(self):
        image = "view_same.png"
        first = f'![공유 포스터](<./images/{image}> "제목")'
        second = f"![두 번째 포스터](images/{image})"
        svg = "![도해](./diagrams/view_same.svg)"
        wrong_folder = f"![외부 예시](./diagrams/{image})"
        note = (
            f"<!-- {second} -->\n\n`{second}`\n\n    {second}\n\n{first}\n\n"
            f"앞 문장 {second} 뒤 문장\n\n{svg}\n\n{wrong_folder}"
        )
        refs = pdf_export.diagram_references(note)
        self.assertEqual([(entry["kind"], entry["filename"], entry["occurrence"]) for entry in refs],
                         [("inline_image", image, 0), ("inline_image", image, 1), ("inline_asset", "view_same.svg", 0)])
        filtered = pdf_export.hide_diagram_references(note, [refs[1]])
        self.assertIn("앞 문장  뒤 문장", filtered)
        self.assertIn(f"`{second}`", filtered)
        self.assertIn(f"<!-- {second} -->", filtered)
        self.assertIn(svg, filtered)
        self.assertIn(wrong_folder, filtered)
        self.assertIn(first, filtered)
        rendered = pdf_export.render_markdown(
            filtered, lambda folder, name, label: f'<img data-src="{folder}/{name}" alt="{label}">'
        )
        self.assertEqual(rendered.count(f'data-src="images/{image}"'), 1)
        self.assertIn('data-src="diagrams/view_same.svg"', rendered)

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
            image = Path(tmp) / "raster.png"
            size = (1024, 768)
            pixels = random.Random(123).randbytes(size[0] * size[1] * 3)
            Image.frombytes("RGB", size, pixels).save(image)
            content = pdf_export.render_markdown(
                "## 한국어 본문\n\n~~~mermaid\nflowchart LR\n A[\"시작노드\"] --> B[\"끝노드\"]\n"
                "~~~\n\n~~~mermaid\nflowchart TD\n"
                ' A["1. 로컬/클라우드 GPU 환경"  (A100/H100 인스턴스)"] --> B["2. VLLM 서버 구축"  (Qwen 2.5 27B 모델 로딩)"]\n'
                ' B --> C["3. Claude Code 연동"  (Base URL 로컬 서버로 우회)"]\n'
                ' C --> D["4. 자율 에이전트 실행"  (계산기 프로젝트 등 툴 콜 수행)"]\n'
                "~~~\n\n~~~mermaid\nflowchart TD\n"
                r' A[""1. 로컬/클라우드 GPU 환경" \n(A100/H100 인스턴스)"] --> B[""2. VLLM 서버 구축" \n(Qwen 2.5 27B 모델 로딩)"]' "\n"
                r' B --> C[""3. Claude Code 연동" \n(Base URL 로컬 서버로 우회)"]' "\n"
                r' C --> D[""4. 자율 에이전트 실행" \n(계산기 프로젝트 등 툴 콜 수행)"]' "\n"
                "~~~\n\n~~~mermaid\nflowchart LR\n A -->>\n~~~"
            )
            content += pdf_export.supplemental_visuals([], [image])
            failures = pdf_export.write_pdf(pdf, title="한국어 인쇄", category="강의", details=[], content=content)
            self.assertEqual(failures, 1)
            self.assertGreater(pdf.stat().st_size, 100_000)
            extracted = subprocess.check_output(["pdftotext", str(pdf), "-"], encoding="utf-8").replace("\x01", " ")
            self.assertIn("한국어 본문", extracted)
            self.assertIn("시작노드", extracted)
            self.assertIn("끝노드", extracted)
            self.assertEqual(extracted.count("A100/H100"), 2)
            self.assertIn("Qwen 2.5 27B", extracted)
            self.assertIn("Base URL", extracted)
            self.assertIn("계산기 프로젝트", extracted)
            self.assertIn("Mermaid 문법을 확인하세요", extracted)
            self.assertNotIn("flowchart LR", extracted)
            self.assertNotIn("Syntax error in text", extracted)
