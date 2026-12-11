"""异常清单持久化：ADR-0003 的路径、字段与 handled 流程。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import report  # noqa: E402


class ExceptionListTests(unittest.TestCase):
    def test_writes_timestamped_md_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [
                report.ExceptionEntry(
                    answer_id="33333333", work_id="44444444",
                    stage="grade", reason="point_disagreement",
                    detail="S22.3 翻转", student_no="202400000001",
                    version="1700000000000:enc", attempts=3,
                ),
                report.ExceptionEntry(
                    answer_id="44444444", work_id="44444444",
                    stage="ingest", reason="no_attachment",
                    student_no="202400000002", handled=True,
                ),
            ]
            now = datetime(2026, 12, 11, 22, 10)
            md, js = report.write_exception_list(
                tmp, "44444444", entries, aborted="连续 3 份失败", now=now
            )
            self.assertEqual(md.name, "2026-12-11-2210.md")
            self.assertEqual(js.name, "2026-12-11-2210.json")
            payload = json.loads(js.read_text(encoding="utf-8"))
            self.assertEqual(payload["aborted"], "连续 3 份失败")
            self.assertEqual(len(payload["entries"]), 2)
            first = payload["entries"][0]
            for key in ("answer_id", "student_no", "stage", "reason",
                        "guide", "detail", "version", "attempts", "handled"):
                self.assertIn(key, first)
            self.assertEqual(first["student_no"], "202400000001")
            self.assertFalse(first["handled"])
            # 已处理的只在 JSON 里留痕，不再出现在给人看的 Markdown。
            md_text = md.read_text(encoding="utf-8")
            # 已处理条目的 answer_id 不进表格（work_id 在标题里，仍会出现）。
            self.assertEqual(md_text.count("`33333333`"), 1)
            self.assertEqual(md_text.count("`44444444`"), 0)
            self.assertIn("整批已中止", md_text)

    def test_no_overwrite_on_new_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            report.write_exception_list(
                tmp, "w1", [], now=datetime(2026, 12, 11, 22, 10))
            report.write_exception_list(
                tmp, "w1", [], now=datetime(2026, 12, 11, 23, 10))
            files = sorted(p.name for p in (Path(tmp) / "exceptions" / "w1").glob("*.json"))
            self.assertEqual(files, ["2026-12-11-2210.json", "2026-12-11-2310.json"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
