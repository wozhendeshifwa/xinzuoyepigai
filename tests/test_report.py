"""报告与异常清单的离线单测。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import report  # noqa: E402


def _item(answer_id="00000001", final_score=88, low=False) -> report.GradedItem:
    return report.GradedItem(
        answer_id=answer_id,
        work_id="44444444",
        points={"S19.1": "full"},
        raw_total=76.0,
        final_score=final_score,
        confidence={"19": "低" if low else "高"},
        pages=2,
    )


class PointDisagreementTests(unittest.TestCase):
    def test_no_disagreement(self):
        runs = [{"S19.1": "full"}, {"S19.1": "full"}]
        self.assertEqual(report.find_point_disagreements(runs), [])

    def test_detects_flip(self):
        runs = [{"S19.1": "full"}, {"S19.1": "partial"}]
        self.assertEqual(report.find_point_disagreements(runs), ["S19.1"])

    def test_single_run_has_no_disagreement(self):
        self.assertEqual(report.find_point_disagreements([{"S19.1": "full"}]), [])

    def test_missing_point_in_one_run_counts_as_disagreement(self):
        runs = [{"S19.1": "full"}, {}]
        self.assertEqual(report.find_point_disagreements(runs), ["S19.1"])


class BuildReportTests(unittest.TestCase):
    def test_report_has_no_student_identity(self):
        md = report.build_report([_item()], [], work_id="44444444")
        self.assertNotIn("姓名", md.split("## 边界")[0].replace("不含姓名", ""))
        self.assertIn("00000001", md)

    def test_exception_rows_carry_guidance(self):
        exc = report.ExceptionEntry(
            "00000002", "44444444", "ingest", "no_attachment", "no file"
        )
        md = report.build_report([], [exc], work_id="44444444")
        self.assertIn("no_attachment", md)
        self.assertIn("打回", md)

    def test_average_does_not_imply_rescoring(self):
        md = report.build_report([_item(final_score=80), _item("00000002", 90)],
                                 [], work_id="44444444")
        self.assertIn("不据此回头调整", md)

    def test_low_confidence_listed(self):
        md = report.build_report([_item(low=True)], [], work_id="44444444")
        self.assertIn("| 19 |", md.replace("，", ","))

    def test_empty_exceptions_says_none(self):
        md = report.build_report([_item()], [], work_id="44444444")
        self.assertIn("无。", md)


class WriteReportTests(unittest.TestCase):
    def test_writes_markdown_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.md"
            md = report.build_report([_item()], [], work_id="44444444")
            report.write_report(out, md, items=[_item()], exceptions=[])
            self.assertTrue(out.exists())
            payload = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(len(payload["items"]), 1)
            self.assertEqual(payload["items"][0]["answer_id"], "00000001")


if __name__ == "__main__":
    unittest.main(verbosity=2)
