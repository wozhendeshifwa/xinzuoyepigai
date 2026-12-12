"""重复判分的聚合口径：三轮全一致 vs 2/3 多数。

只测纯函数 ``grading.decide``：不联网、不读页面。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import grading, rubric  # noqa: E402


def _points(**overrides: str) -> dict[str, str]:
    """全员满分的得分点表，再按需改几个点。"""
    base = {p.id: rubric.GRADE_FULL for p in rubric.POINTS}
    base.update(overrides)
    return base


def _run(points: dict[str, str], confidence: str = "高") -> grading.GradeResult:
    raw = rubric.raw_score(points)
    return grading.GradeResult(
        points=points,
        confidence={p.question: confidence for p in rubric.POINTS},
        raw_total=raw,
        final_score=rubric.map_to_target(raw),
    )


def _outcome(*runs: grading.GradeResult) -> grading.RepeatedGradeResult:
    return grading.RepeatedGradeResult(runs=list(runs), failures=[], reasons=[],
                                       disagreements=[])


class MajorityPolicyTest(unittest.TestCase):
    def test_identical_runs_are_writable(self) -> None:
        points = _points()
        judgement = grading.decide(_outcome(_run(points), _run(points), _run(points)),
                                   policy="majority")
        self.assertTrue(judgement.auto_writable)
        self.assertEqual(judgement.minority, [])
        self.assertEqual(judgement.points, points)

    def test_two_of_three_wins_and_is_recorded_as_minority(self) -> None:
        full = _points()
        partial = _points(**{"S22.3": rubric.GRADE_PARTIAL})
        judgement = grading.decide(_outcome(_run(full), _run(partial), _run(full)),
                                   policy="majority")
        self.assertTrue(judgement.auto_writable)
        self.assertEqual(judgement.points["S22.3"], rubric.GRADE_FULL)
        self.assertIn("S22.3", judgement.minority)
        # 分数必须按多数派得分点重算，不能照抄某一轮。
        self.assertAlmostEqual(judgement.raw_total, rubric.raw_score(full))
        self.assertEqual(judgement.final_score, rubric.map_to_target(rubric.raw_score(full)))

    def test_three_way_split_blocks(self) -> None:
        a = _points()
        b = _points(**{"S22.3": rubric.GRADE_PARTIAL})
        c = _points(**{"S22.3": rubric.GRADE_NONE})
        judgement = grading.decide(_outcome(_run(a), _run(b), _run(c)),
                                   policy="majority")
        self.assertFalse(judgement.auto_writable)
        self.assertIn("point_tie", judgement.blocking)

    def test_unanimous_policy_still_blocks_on_disagreement(self) -> None:
        full = _points()
        partial = _points(**{"S22.3": rubric.GRADE_PARTIAL})
        outcome = _outcome(_run(full), _run(partial), _run(full))
        outcome.reasons = ["point_disagreement"]
        judgement = grading.decide(outcome, policy="unanimous")
        self.assertFalse(judgement.auto_writable)
        self.assertIn("point_disagreement", judgement.blocking)

    def test_low_confidence_blocks_when_majority_says_low(self) -> None:
        points = _points()
        judgement = grading.decide(
            _outcome(_run(points), _run(points, confidence="低"), _run(points, confidence="低")),
            policy="majority")
        self.assertFalse(judgement.auto_writable)
        self.assertIn("low_confidence", judgement.blocking)

    def test_single_run_low_confidence_is_noise(self) -> None:
        # 三轮里只有一轮说「低」：题多时更像抖动，不能因此整份不可写。
        points = _points()
        judgement = grading.decide(
            _outcome(_run(points), _run(points, confidence="低"), _run(points)),
            policy="majority")
        self.assertTrue(judgement.auto_writable)


if __name__ == "__main__":
    unittest.main()
