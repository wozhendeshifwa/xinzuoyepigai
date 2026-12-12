"""按作业取评分细则：没有细则的作业必须拒绝，而不是借用别的作业的细则。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import rubric  # noqa: E402


class RubricLoadTest(unittest.TestCase):
    def test_default_assignment(self) -> None:
        scope = rubric.load("59281099")
        self.assertEqual(scope.work_id, "59281099")
        self.assertEqual(len(scope.points), 29)
        self.assertAlmostEqual(sum(p.score for p in scope.points), 100.0)

    def test_unknown_assignment_raises(self) -> None:
        with self.assertRaises(rubric.RubricNotFound):
            rubric.load("99999999")

    def test_supported_includes_default_and_specs(self) -> None:
        supported = rubric.supported()
        self.assertIn("59281099", supported)

    def test_load_from_spec_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = {
                "work_id": "12345678",
                "title": "示例作业",
                "full_score": 100,
                "points": [
                    {"id": "Q1.1", "question": "1", "score": 60, "description": "要点一"},
                    {"id": "Q1.2", "question": "1", "score": 40, "description": "要点二"},
                ],
            }
            original = rubric.SCOPE_DIR
            try:
                rubric.SCOPE_DIR = Path(tmp)
                (Path(tmp) / "12345678.json").write_text(
                    json.dumps(spec, ensure_ascii=False), encoding="utf-8")
                scope = rubric.load("12345678")
                self.assertEqual(scope.title, "示例作业")
                self.assertEqual(scope.questions, {"1"})
                self.assertAlmostEqual(scope.raw_score({"Q1.1": "full", "Q1.2": "none"}), 60.0)
                self.assertEqual(scope.score({"Q1.1": "full", "Q1.2": "full"}), 98)
            finally:
                rubric.SCOPE_DIR = original


if __name__ == "__main__":
    unittest.main()
