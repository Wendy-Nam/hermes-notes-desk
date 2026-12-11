import unittest

import diagram_design


def plan(kind, nodes, **extra):
    return {"type": kind, "title": "제목", "takeaway": "결론", "nodes": nodes, **extra}


class DiagramFormTests(unittest.TestCase):
    def test_graph_forms_render_through_nodes_and_edges(self):
        nodes = [
            {"label": "가", "detail": "설명", "column": 0},
            {"label": "나", "detail": "설명", "column": 1},
            {"label": "다", "detail": "설명", "column": 2},
        ]
        for kind in ("process", "sequence", "state", "nested", "orgchart", "dependency", "fishbone", "kanban"):
            with self.subTest(kind=kind):
                html = diagram_design.render_plan(plan(kind, nodes, edges=[[0, 1], [1, 2]]), kind)
                self.assertIn("<svg", html)
                self.assertIn(diagram_design.TYPES[kind][0], html)

    def test_stacked_and_grid_forms_render(self):
        nodes = [{"label": f"항목{i}", "detail": "설명"} for i in range(4)]
        for kind in ("pyramid", "matrix"):
            with self.subTest(kind=kind):
                self.assertIn("<svg", diagram_design.render_plan(plan(kind, nodes), kind))
        comparison = plan(
            "comparison",
            [{"label": "기준1", "detail": "A안", "after": "B안"}, {"label": "기준2", "detail": "A안2", "after": "B안2"}],
            before_label="A안", after_label="B안",
        )
        html = diagram_design.render_plan(comparison, "comparison")
        self.assertIn("A안", html)
        self.assertIn("B안", html)

    def test_venn_and_gantt_render_and_validate(self):
        venn = plan("venn", [{"label": "집합A", "detail": "a"}, {"label": "집합B", "detail": "b"}, {"label": "공통", "detail": "ab"}])
        self.assertIn("<svg", diagram_design.render_plan(venn, "venn"))
        with self.assertRaises(ValueError):
            diagram_design.render_plan(plan("venn", [{"label": "하나", "detail": ""}]), "venn")

        gantt = plan("gantt", [
            {"label": "조사", "detail": "자료 수집", "tag": "1-3"},
            {"label": "작성", "detail": "초안", "tag": "3-6"},
        ])
        html = diagram_design.render_plan(gantt, "gantt")
        self.assertIn("<svg", html)
        self.assertIn("조사", html)

    def test_aliases_and_auto_plan_type_resolve_to_skill_forms(self):
        nodes = [{"label": "가", "column": 0}, {"label": "나", "column": 1}]
        html = diagram_design.render_plan(plan("org-chart", nodes, edges=[[0, 1]]), "auto")
        self.assertIn("조직도", html)
        self.assertEqual(diagram_design.ALIASES["mind-map"], "tree")
        self.assertEqual(diagram_design.ALIASES["state-machine"], "state")


if __name__ == "__main__":
    unittest.main()
