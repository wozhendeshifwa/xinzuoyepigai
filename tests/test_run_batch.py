"""整批入口的缓存与报告汇总（scripts/run_batch.py）。

只测纯离线部分：判分缓存落盘/读取、以及把缓存汇总成报告与异常清单。
真实取数与模型调用不在这里测（需要平台与外发授权）。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import run_batch  # noqa: E402


def _cache_payload(answer_id: str, *, auto: bool, reasons: list[str] | None = None,
                   score: int = 90) -> dict:
    return {
        "answer_id": answer_id,
        "work_id": "90000001",
        "pages": 2,
        "runs_requested": 3,
        "runs_ok": 3,
        "points": {"S19.1": "full"},
        "raw_total": 95.0,
        "final_score": score,
        "confidence": {"19": "高"},
        "run_points": [{"S19.1": "full"}],
        "raw_totals": [95.0, 95.0, 95.0],
        "auto_writable": auto,
        "reasons": reasons or [],
        "disagreements": [] if auto else ["S19.1"],
        "failures": [],
    }


class CacheTest(unittest.TestCase):
    def test_roundtrip_and_corrupt_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_batch._save_cache(root, "111", _cache_payload("111", auto=True))
            loaded = run_batch._load_cache(root, "111")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["final_score"], 90)

            # 半截文件（上次被杀）按「没判过」处理，不能当成有效结论。
            path = run_batch._cache_path(root, "222")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"answer_id": "222"', encoding="utf-8")
            self.assertIsNone(run_batch._load_cache(root, "222"))


class BuildOutputsTest(unittest.TestCase):
    def test_classification_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = [
                {"answer_id": "111", "ok": True},
                {"answer_id": "222", "ok": True},
                {"answer_id": "333", "ok": True},
                {"answer_id": "444", "ok": False, "reason": "no_attachment"},
            ]
            run_batch._save_cache(root, "111", _cache_payload("111", auto=True))
            run_batch._save_cache(root, "222", _cache_payload("222", auto=False,
                                                            reasons=["point_disagreement"]))
            # 333 没有缓存：当作「未判分」，进异常而不是进可写。

            writable, exceptions = run_batch.build_outputs("90000001", root, records, 3)

            self.assertEqual(writable, 1)
            self.assertEqual(exceptions, 3)
            report_json = json.loads((root / "report.json").read_text(encoding="utf-8"))
            self.assertEqual([i["answer_id"] for i in report_json["items"]], ["111"])
            reasons = {e["answer_id"]: e["reason"] for e in report_json["exceptions"]}
            self.assertEqual(reasons["444"], "no_attachment")
            self.assertEqual(reasons["222"], "point_disagreement")
            self.assertEqual(reasons["333"], "unparseable_output")


if __name__ == "__main__":
    unittest.main()
