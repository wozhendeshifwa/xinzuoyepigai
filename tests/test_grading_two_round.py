"""两轮口径（默认）：分数差 ≤5 取平均，>5 以权威模型 qwen3.7-plus 为准。

只测纯函数 ``grading.decide``：不联网、不读页面。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import grading, rubric  # noqa: E402

FULL = rubric.GRADE_FULL
PARTIAL = rubric.GRADE_PARTIAL
NONE = rubric.GRADE_NONE


def _all_full() -> dict[str, str]:
    return {p.id: FULL for p in rubric.POINTS}


def _one_partial() -> dict[str, str]:
    """把一个得分点降成 partial：制造一个小的分差，但不改变结构。"""
    points = _all_full()
    points[rubric.POINTS[0].id] = PARTIAL
    return points


def _run(points: dict[str, str], model: str) -> grading.GradeResult:
    raw = rubric.raw_score(points)
    return grading.GradeResult(
        points=points,
        confidence={p.question: "高" for p in rubric.POINTS},
        raw_total=raw,
        final_score=rubric.map_to_target(raw),
        model=model,
    )


def _outcome(*runs: grading.GradeResult) -> grading.RepeatedGradeResult:
    return grading.RepeatedGradeResult(runs=list(runs), failures=[], reasons=[],
                                       disagreements=[])


class TwoRoundAvgPolicyTest(unittest.TestCase):
    def test_close_scores_are_averaged(self) -> None:
        full = _all_full()
        lenient = _run(full, "qwen3.7-plus")          # 满分 → 98
        strict_run = _run(_one_partial(), "qwen3.6-flash")  # 掉几分，与满分差得不多
        judgement = grading.decide(_outcome(strict_run, lenient), policy="two_round_avg")
        self.assertTrue(judgement.auto_writable)
        expected = int((strict_run.final_score + lenient.final_score) / 2 + 0.5)
        self.assertEqual(judgement.final_score, expected)

    def test_large_gap_uses_authority_model(self) -> None:
        full = _all_full()
        lenient = _run(full, "qwen3.7-plus")
        harsh_points = {p.id: NONE for p in rubric.POINTS}
        harsh = _run(harsh_points, "qwen3.6-flash")
        judgement = grading.decide(_outcome(harsh, lenient), policy="two_round_avg")
        self.assertTrue(judgement.auto_writable)
        self.assertEqual(judgement.final_score, lenient.final_score)
        self.assertEqual(judgement.points, lenient.points)

    def test_single_run_is_blocked(self) -> None:
        judgement = grading.decide(_outcome(_run(_all_full(), "qwen3.7-plus")),
                                   policy="two_round_avg")
        self.assertFalse(judgement.auto_writable)
        self.assertIn("insufficient_runs", judgement.blocking)

    def test_point_disagreement_alone_does_not_block(self) -> None:
        full = _all_full()
        a, b = _one_partial(), dict(full)
        judgement = grading.decide(
            _outcome(_run(a, "qwen3.6-flash"), _run(b, "qwen3.7-plus")),
            policy="two_round_avg")
        self.assertTrue(judgement.auto_writable)

    def test_all_none_is_not_written(self) -> None:
        # 全部得分点 none 既可能是白卷，也可能是扫描件读不出来；不自动写 0 分。
        blank = {p.id: NONE for p in rubric.POINTS}
        judgement = grading.decide(
            _outcome(_run(blank, "qwen3.7-plus"), _run(blank, "qwen3.7-plus")),
            policy="two_round_avg")
        self.assertFalse(judgement.auto_writable)
        self.assertIn("zero_score", judgement.blocking)


if __name__ == "__main__":
    unittest.main()
