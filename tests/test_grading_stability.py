"""判分层稳定性：三次重复判分与点级一致性（离线，全部注入假 ``call``）。

判定口径唯一依据 ``docs/research/vision-experiment-2026-12-11.md``：

* §2.2 实测 ``temperature=0`` 逐点不可复现——``S22.3`` 档位翻转，原始总分
  95.5 / 98.0 / 98.0，最终分三次都是 97（75–98 映射抹平了原始分差）。
* §5 因此要求按**得分点**判一致性，不得只看最终分是否相同。

本文件不发起任何模型调用，不读取凭据，不联网。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzp import config, grading, report, rubric  # noqa: E402
import trial_grade  # noqa: E402  (脚本本身在导入时不读配置、不联网)

_PAGE = Path("page-1.png")

# 29 个得分点全 full → 原始分 100 → 最终分 98。
ALL_FULL: dict[str, str] = {p.id: rubric.GRADE_FULL for p in rubric.POINTS}

# 题号集合与 §2.2 实测输出一致（「中」不是「低」，不阻断写分）。
DEFAULT_CONFIDENCE = {"19": "高", "22": "中", "24": "高", "28": "高", "30": "中"}


def _cfg() -> config.Config:
    """全是假值；模型调用被换成假 ``call``，因此不需要任何模型凭据。"""
    return config.Config(
        course_id="111", clazz_id="222", cpi="555", work_dir=Path("work.local")
    )


def _output(points: dict[str, str] | None = None,
            confidence: dict[str, str] | None = None) -> str:
    """构造一轮模型输出（合法规格的 JSON 文本）。"""
    return json.dumps(
        {
            "points": dict(ALL_FULL if points is None else points),
            "confidence": dict(
                DEFAULT_CONFIDENCE if confidence is None else confidence
            ),
            "notes": "离线测试",
        },
        ensure_ascii=False,
    )


class FakeCall:
    """按预置顺序返回模型输出或抛异常，并记录真实调用次数。"""

    def __init__(self, *responses: object) -> None:
        self._responses = list(responses)
        self.calls = 0

    def __call__(self, _cfg: config.Config, _images: list[Path]) -> str:
        self.calls += 1
        if not self._responses:
            raise AssertionError("call 次数超出预置响应")
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return str(response)


def _s1_steady() -> dict[str, str]:
    """§2.2 的 s1_good 稳定部分：S30.3 三轮都是 partial。"""
    steady = dict(ALL_FULL)
    steady["S30.3"] = rubric.GRADE_PARTIAL
    return steady


def _item_from(outcome: grading.RepeatedGradeResult,
               answer_id: str = "00000001") -> report.GradedItem:
    """把聚合判定装进报告条目（与 ``trial_grade.py`` 的装法一致）。"""
    representative = outcome.representative
    assert representative is not None
    return report.GradedItem(
        answer_id=answer_id,
        work_id="44444444",
        points=dict(representative.points),
        raw_total=representative.raw_total,
        final_score=outcome.final_score,
        confidence=dict(representative.confidence),
        pages=1,
        auto_writable=outcome.auto_writable,
        reasons=list(outcome.reasons),
        disagreements=list(outcome.disagreements),
        run_points=[dict(run.points) for run in outcome.runs],
    )


class RepeatedGradingTests(unittest.TestCase):
    def test_three_identical_runs_are_auto_writable(self):
        call = FakeCall(_output(), _output(), _output())
        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertTrue(outcome.auto_writable)
        self.assertEqual(outcome.reasons, [])
        self.assertEqual(outcome.disagreements, [])
        self.assertEqual(call.calls, 3)
        # 「全部一致」也要带每轮结果与逐点档位，供人工抽检。
        self.assertEqual(len(outcome.runs), 3)
        self.assertEqual(outcome.runs[0].points, ALL_FULL)
        self.assertEqual(outcome.final_score, 98)

    def test_five_identical_runs_are_auto_writable(self):
        call = FakeCall(*[_output() for _ in range(5)])
        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=5, call=call)

        self.assertTrue(outcome.auto_writable)
        self.assertEqual(len(outcome.runs), 5)
        self.assertEqual(call.calls, 5)

    def test_same_final_score_does_not_allow_auto_write(self):
        """核心回归：三次最终分都是 97，但 S22.3 出现一次档位翻转。"""
        steady = _s1_steady()
        first = dict(steady)
        first["S22.3"] = rubric.GRADE_PARTIAL
        call = FakeCall(_output(first), _output(steady), _output(steady))

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        # 先证明「最终分相同」：95.5/98.0/98.0 都被映射成 97。
        self.assertEqual([run.raw_total for run in outcome.runs], [95.5, 98.0, 98.0])
        self.assertEqual({run.final_score for run in outcome.runs}, {97})
        self.assertEqual(outcome.final_score, 97)

        # 再证明「最终分相同不能放行」。
        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["point_disagreement"])
        self.assertEqual(outcome.disagreements, ["S22.3"])
        self.assertEqual(call.calls, 3)

    def test_low_confidence_blocks_auto_write(self):
        confidence = dict(DEFAULT_CONFIDENCE)
        confidence["22"] = "低"
        call = FakeCall(_output(), _output(confidence=confidence), _output())

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["low_confidence"])
        self.assertEqual(outcome.disagreements, [])

    def test_question_set_mismatch_blocks_auto_write(self):
        confidence = dict(DEFAULT_CONFIDENCE)
        del confidence["30"]
        call = FakeCall(_output(), _output(confidence=confidence), _output())

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["question_set_mismatch"])

    def test_missing_score_point_blocks_auto_write(self):
        points = dict(ALL_FULL)
        del points["S22.9"]
        call = FakeCall(_output(), _output(points=points), _output())

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertIn("missing_points", outcome.reasons)
        self.assertIn("S22.9", outcome.disagreements)

    def test_unparseable_run_blocks_auto_write(self):
        call = FakeCall(_output(), "抱歉，我无法判分。", _output())

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["unparseable_output"])
        self.assertEqual(len(outcome.runs), 2)
        self.assertEqual(len(outcome.failures), 1)

    def test_transport_failure_is_retried_not_counted_as_disagreement(self):
        """§5.5：传输层失败不是模型分歧，只读判分应重试该次。"""
        call = FakeCall(
            ConnectionError("Remote end closed connection"),
            _output(),
            _output(),
            _output(),
        )

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertTrue(outcome.auto_writable)
        self.assertEqual(outcome.reasons, [])
        self.assertEqual(call.calls, 4)
        self.assertEqual(len(outcome.runs), 3)
        self.assertEqual(outcome.failures, [])

    def test_transport_failure_after_retry_blocks_auto_write(self):
        call = FakeCall(
            ConnectionError("closed"), ConnectionError("closed"), _output(), _output()
        )

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=3, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["unparseable_output"])
        self.assertEqual(len(outcome.runs), 2)

    def test_single_run_is_not_stability_evidence(self):
        call = FakeCall(_output())

        outcome = grading.grade_repeated(_cfg(), [_PAGE], runs=1, call=call)

        self.assertFalse(outcome.auto_writable)
        self.assertEqual(outcome.reasons, ["insufficient_runs"])
        self.assertEqual(len(outcome.runs), 1)
        self.assertEqual(outcome.final_score, 98)
        self.assertEqual(call.calls, 1)

    def test_zero_runs_rejected(self):
        with self.assertRaises(ValueError):
            grading.grade_repeated(_cfg(), [_PAGE], runs=0, call=FakeCall(_output()))


class PointDisagreementTests(unittest.TestCase):
    def test_only_the_flipped_point_is_reported(self):
        """29 个点里只有 S22.3 翻转；分歧清单只能列它。"""
        steady = _s1_steady()
        first = dict(steady)
        first["S22.3"] = rubric.GRADE_PARTIAL
        runs = [first, dict(steady), dict(steady)]

        self.assertEqual(report.find_point_disagreements(runs), ["S22.3"])
        # 同一个翻转在 75–98 映射后完全看不出来——这正是不能只看最终分的原因。
        finals = {rubric.map_to_target(rubric.raw_score(run)) for run in runs}
        self.assertEqual(finals, {97})


class ReportStabilityTests(unittest.TestCase):
    def _disagreement_item(self) -> report.GradedItem:
        steady = _s1_steady()
        first = dict(steady)
        first["S22.3"] = rubric.GRADE_PARTIAL
        outcome = grading.grade_repeated(
            _cfg(), [_PAGE], runs=3,
            call=FakeCall(_output(first), _output(steady), _output(steady)),
        )
        return _item_from(outcome)

    def test_report_shows_auto_writable_and_reason(self):
        md = report.build_report([self._disagreement_item()], [], work_id="44444444")

        self.assertIn("point_disagreement", md)
        self.assertIn("S22.3", md)
        self.assertIn("| 否 |", md)

    def test_report_marks_single_run_without_stability_evidence(self):
        md = report.build_report([], [], work_id="44444444", runs=1)

        self.assertIn("单次判分，不构成稳定性证据", md)

    def test_three_runs_do_not_carry_single_run_caveat(self):
        md = report.build_report([], [], work_id="44444444", runs=3)

        self.assertNotIn("单次判分，不构成稳定性证据", md)

    def test_json_carries_auto_writable_reasons_and_run_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.md"
            item = self._disagreement_item()
            md = report.build_report([item], [], work_id="44444444", runs=3)
            report.write_report(out, md, items=[item], exceptions=[], runs=3)

            payload = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))

        self.assertEqual(payload["runs"], 3)
        entry = payload["items"][0]
        self.assertFalse(entry["auto_writable"])
        self.assertIn("point_disagreement", entry["reasons"])
        self.assertEqual(entry["disagreements"], ["S22.3"])
        self.assertEqual(entry["run_points"][0]["S22.3"], "partial")
        self.assertEqual(entry["run_points"][1]["S22.3"], "full")


class TrialGradeCliTests(unittest.TestCase):
    """`--runs` 的默认值与标注。只解析参数，不跑 manifest、不联网。"""

    def test_default_runs_matches_stability_threshold(self):
        # 默认轮次必须等于稳定性判定的最少轮次：两轮是「同一份判两次，
        # 结论一致才写」的下限，改一边不同步另一边就会静默降门槛。
        args = trial_grade.parse_args(["manifest.json"])
        self.assertEqual(args.runs, report.MIN_STABILITY_RUNS)
        self.assertEqual(args.runs, 2)

    def test_runs_flag_is_configurable(self):
        self.assertEqual(trial_grade.parse_args(["m.json", "--runs", "5"]).runs, 5)
        self.assertEqual(trial_grade.parse_args(["m.json", "--runs", "1"]).runs, 1)

    def test_zero_runs_rejected(self):
        with self.assertRaises(SystemExit):
            trial_grade.parse_args(["m.json", "--runs", "0"])

    def test_no_grade_flag_parsed(self):
        self.assertTrue(trial_grade.parse_args(["m.json", "--no-grade"]).no_grade)


if __name__ == "__main__":
    unittest.main(verbosity=2)
