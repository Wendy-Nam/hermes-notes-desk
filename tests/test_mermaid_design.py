import unittest
from unittest.mock import Mock

import mermaid_design


class MermaidDesignTest(unittest.TestCase):
    def test_generates_source_with_safe_labels_and_numbered_nodes(self):
        model = Mock(return_value=('{"nodes":["검색 \\"구절\\"", "답변 <태그>"], "edges":[[1,2,"근거 연결"]]}', "fake"))
        result = mermaid_design.generate_source("노트 전체", "선택한 구절", "fake", model)
        self.assertEqual(
            result,
            'flowchart TD\n    n1["검색 #quot;구절#quot;"]\n    n2["답변 #60;태그#62;"]\n    n1 -->|"근거 연결"| n2',
        )
        self.assertIn("선택한 구절", model.call_args.args[0][-1]["content"])

    def test_retries_when_generated_plan_refers_to_missing_node(self):
        model = Mock(side_effect=[
            ('{"nodes":["가", "나"], "edges":[[1,3]]}', "fake"),
            ('```json\n{"nodes":["가", "나"], "edges":[[1,2]]}\n```', "fake"),
        ])
        result = mermaid_design.generate_source("가에서 나로", "", "fake", model)
        self.assertIn("n1 --> n2", result)
        self.assertEqual(model.call_count, 2)
