"""离线单测：解析、评分映射、PDF 校验。不依赖网络与浏览器。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import rubric  # noqa: E402
from xzp.grading import GradingError, parse_response  # noqa: E402
from xzp.lms import (  # noqa: E402
    parse_answer_block,
    parse_assignment_list,
    parse_mark_list,
    parse_status_json,
)

# 全部是伪造数据：姓名、学号、objectid 都不是真实值。
REVIEW_HTML = """
<html><body>
<dl class="mark">
  <dt>Students answer：</dt>
  <dd class="stuAnswerWords textwrap"><p><br></p>
    <div class="editor-iframe"><iframe frameborder="0"
      objectid="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
      filename="000000000000_FAKE_NAME_第5章第2次作业.pdf" filetype="pdf"></iframe></div>
  </dd>
</dl>
<dl class="mark_fill colorGreen hiddenAnswer workTextWrap" id="correctanswer_999">
  <dt>Correct answer：</dt>
  <dd><p>作业答案见附件：</p>
    <iframe objectid="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" filename="答案.pdf"></iframe>
  </dd>
</dl>
</body></html>
"""

REVIEW_NO_ATTACHMENT = """
<html><body>
<dl class="mark">
  <dt>Students answer：</dt>
  <dd class="stuAnswerWords textwrap"><p><br></p><p>（无附件）</p></dd>
</dl>
</body></html>
"""

MARK_LIST_HTML = """
<html><body>
<ul class="dataBody_td mark-time-row" id="22222222" createid="1">
  <li class="dataBody_check"><input type="checkbox"></li>
  <li class="taskBody_name"><div class="py_name" id="name22222222">张三</div></li>
  <li class="taskBody_con wid_bf_12">202400000001</li>
  <li class="taskBody_con wid_bf_12">12-07 14:53</li>
  <li class="taskBody_con wid_bf_12">10.0.0.1</li>
  <li class="taskBody_con wid_bf_10">
To be reviewed
  </li>
  <li class="taskBody_con wid_bf_10"></li>
  <li class="taskBody_con review-time"></li>
  <li class="taskBody_con wid_bf_12"><input class="inp80 scoreInput" value="0"></li>
  <li class="taskBody_con wid_bf_12"><p class="caozuo">
    <a href="javascript:;" onclick="toMarkWork(this)"
       data="/mooc2-ans/work/library/review-work?courseid=1&amp;workId=11111111&amp;workAnswerId=22222222">Review</a>
  </p></li>
</ul>
<ul class="dataBody_td mark-time-row" id="33333333" createid="2">
  <li class="dataBody_check"><input type="checkbox"></li>
  <li class="taskBody_name"><div class="py_name" id="name33333333">李四</div></li>
  <li class="taskBody_con wid_bf_12">202400000002</li>
  <li class="taskBody_con wid_bf_12">12-07 15:00</li>
  <li class="taskBody_con wid_bf_12">10.0.0.2</li>
  <li class="taskBody_con wid_bf_10">To be reviewed</li>
  <li class="taskBody_con wid_bf_10"></li>
  <li class="taskBody_con review-time"></li>
  <li class="taskBody_con wid_bf_12"><input class="inp80 scoreInput" value="0"></li>
  <li class="taskBody_con wid_bf_12"><p class="caozuo">
    <a href="javascript:;" onclick="toMarkWork(this)"
       data="/mooc2-ans/work/library/review-work?courseId=1&amp;workId=11111111&amp;workAnswerId=33333333">Review</a>
  </p></li>
</ul>
</body></html>
"""

STATUS_OK = (
    '{"download":"http://example.invalid/dl/aaaaaaaa","filename":"x.pdf",'
    '"length":1234,"pagenum":2,"objectid":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
    '"status":"success"}'
)


class AnswerBlockTests(unittest.TestCase):
    def test_only_student_answer_block_counts(self):
        found = parse_answer_block(REVIEW_HTML)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].objectid, "a" * 32)
        self.assertIn(".pdf", found[0].filename)

    def test_reference_answer_iframe_is_not_counted(self):
        found = parse_answer_block(REVIEW_HTML)
        self.assertNotIn("b" * 32, [a.objectid for a in found])

    def test_missing_attachment_returns_empty(self):
        self.assertEqual(parse_answer_block(REVIEW_NO_ATTACHMENT), [])


class MarkListTests(unittest.TestCase):
    def test_rows_parsed(self):
        rows = parse_mark_list(MARK_LIST_HTML, "11111111")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].student_no, "202400000001")
        self.assertEqual(rows[0].answer_id, "22222222")
        self.assertEqual(rows[1].name, "李四")
        self.assertEqual(rows[0].status, "待批")

    def test_rows_without_answer_id_still_listed(self):
        # 行内没有 workAnswerId 链接时，仍靠 ul 的 id 拿到 answerId。
        html = MARK_LIST_HTML.replace("&amp;workAnswerId=22222222", "")
        rows = parse_mark_list(html, "11111111")
        self.assertEqual(rows[0].answer_id, "22222222")
        self.assertEqual(rows[0].status, "待批")
        self.assertEqual(rows[0].submit_ip, "10.0.0.1")


ASSIGNMENT_LIST_HTML = """
<html><body><ul>
  <li class="work-item">
    <div class="title">第5章第2次作业</div>
    <p>Time：12-06 19:13 to 12-20 23:59</p>
    <p>18 Unreview 18 submitted 80 unsubmitted</p>
    <a href="/mooc2-ans/work/library/review-work?courseid=1&amp;clazzid=2&amp;workId=44444444">Review</a>
  </li>
  <li class="work-item">
    <div class="title">第5章第1次作业</div>
    <p>96 Unreview 96 submitted 2 unsubmitted</p>
    <a href="/mooc2-ans/work/library/review-work?courseid=1&amp;clazzid=2&amp;workId=55555555">Review</a>
  </li>
</ul></body></html>
"""


class AssignmentListTests(unittest.TestCase):
    """注意：真实作业列表页 HTML 未落盘，这里用的是构造的 HTML。"""

    def test_parses_work_items(self):
        rows = parse_assignment_list(ASSIGNMENT_LIST_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].work_id, "44444444")
        self.assertEqual(rows[0].submitted, 18)
        self.assertEqual(rows[0].total, 98)
        self.assertEqual(rows[1].submitted, 96)
        self.assertEqual(rows[1].total, 98)

    def test_ignores_chunk_without_review_link(self):
        html = '<li class="work-item"><div class="title">无链接</div></li>'
        self.assertEqual(parse_assignment_list(html), [])

    def test_ignores_review_link_without_workid(self):
        html = '<li class="work"><a href="/x/review-work?courseid=1">Review</a></li>'
        self.assertEqual(parse_assignment_list(html), [])


class StatusJsonTests(unittest.TestCase):
    def test_ok(self):
        meta = parse_status_json(STATUS_OK)
        self.assertEqual(meta["pagenum"], 2)

    def test_non_success_status_rejected(self):
        bad = STATUS_OK.replace('"success"', '"fail"')
        with self.assertRaises(Exception):
            parse_status_json(bad)

    def test_missing_download_rejected(self):
        no_dl = '{"status":"success","filename":"x.pdf"}'
        with self.assertRaises(Exception):
            parse_status_json(no_dl)


class RubricTests(unittest.TestCase):
    def test_weights_sum_to_full_mark(self):
        self.assertEqual(sum(p.score for p in rubric.POINTS), rubric.FULL_MARK)

    def test_question_totals(self):
        totals: dict[str, float] = {}
        for p in rubric.POINTS:
            totals[p.question] = totals.get(p.question, 0) + p.score
        self.assertEqual(totals, {"19": 10, "22": 30, "24": 15, "28": 30, "30": 15})

    def test_all_full_marks_gives_band_high(self):
        grades = {p.id: rubric.GRADE_FULL for p in rubric.POINTS}
        self.assertEqual(rubric.score_submission(grades), rubric.BAND_HIGH)

    def test_all_none_gives_zero(self):
        grades = {p.id: rubric.GRADE_NONE for p in rubric.POINTS}
        self.assertEqual(rubric.score_submission(grades), 0)

    def test_threshold_maps_to_band_low(self):
        # r 恰好 0.30 → 75 分
        self.assertEqual(rubric.map_to_target(30), rubric.BAND_LOW)

    def test_map_is_monotonic(self):
        scores = [rubric.map_to_target(x) for x in range(0, 101)]
        self.assertEqual(scores, sorted(scores))

    def test_band_bounds(self):
        for x in range(0, 101):
            score = rubric.map_to_target(x)
            self.assertGreaterEqual(score, 0)
            self.assertLessEqual(score, rubric.BAND_HIGH)

    def test_partial_is_half_a_point_minimum(self):
        # 半分是最小单位：把 1 分的 S22.9 判为 partial 应得 0.5
        grades = {p.id: rubric.GRADE_NONE for p in rubric.POINTS}
        grades["S22.9"] = rubric.GRADE_PARTIAL
        self.assertAlmostEqual(rubric.raw_score(grades), 0.5)

    def test_unknown_point_rejected(self):
        with self.assertRaises(ValueError):
            rubric.raw_score({"S99.1": rubric.GRADE_FULL})

    def test_missing_point_counts_as_zero(self):
        self.assertEqual(rubric.raw_score({}), 0.0)


class ModelOutputTests(unittest.TestCase):
    def test_parses_plain_json(self):
        points, confidence, notes = parse_response(
            '{"points":{"S19.1":"full"},"confidence":{"19":"高"},"notes":"ok"}'
        )
        self.assertEqual(points["S19.1"], "full")
        self.assertEqual(confidence["19"], "高")

    def test_strips_markdown_fence(self):
        text = '```json\n{"points":{"S19.1":"none"},"confidence":{}}\n```'
        points, _, _ = parse_response(text)
        self.assertEqual(points["S19.1"], "none")

    def test_invalid_grade_rejected(self):
        with self.assertRaises(GradingError):
            parse_response('{"points":{"S19.1":"great"}}')

    def test_no_json_rejected(self):
        with self.assertRaises(GradingError):
            parse_response("我看不清这份作业")


if __name__ == "__main__":
    unittest.main(verbosity=2)
