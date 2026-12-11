"""离线单测：解析、评分映射、PDF 校验。不依赖网络与浏览器。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import lms as lms_module  # noqa: E402
from xzp import rubric  # noqa: E402
from xzp.config import Config  # noqa: E402
from xzp.grading import GradingError, parse_response  # noqa: E402
from xzp.lms import (  # noqa: E402
    Lms,
    parse_answer_block,
    parse_assignment_list,
    parse_mark_list,
    parse_status_json,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _fixture(name: str) -> str:
    """读 ``tests/fixtures/`` 里从真实落盘页面抽出的结构夹具。"""
    return (FIXTURES / name).read_text(encoding="utf-8")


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


class RealMarkListRowTests(unittest.TestCase):
    """夹具 ``mark_list_row.html`` 是真实名单行（姓名学号 IP 已置换）。"""

    def setUp(self):
        self.rows = parse_mark_list(_fixture("mark_list_row.html"), "44444444")

    def test_row_parsed_from_real_fixture(self):
        self.assertEqual(len(self.rows), 1)
        row = self.rows[0]
        self.assertEqual(row.name, "张三")
        self.assertEqual(row.student_no, "202400000001")
        self.assertEqual(row.submit_time, "12-07 14:53")
        self.assertEqual(row.submit_ip, "10.0.0.1")
        self.assertEqual(row.answer_id, "33333333")
        self.assertEqual(row.work_id, "44444444")

    def test_english_status_is_translated(self):
        self.assertEqual(self.rows[0].status, "待批")

    def test_return_link_is_not_a_submission_entry(self):
        # 行内还有一个 onclick="rebackOne(...)" 的「return」（打回）链接；
        # 它指向 javascript:;，不能被当成进入作答页的入口。
        row = self.rows[0]
        self.assertNotIn("rebackOne", row.answer_href)
        self.assertIn("workAnswerId=33333333", row.answer_href)
        self.assertTrue(row.answer_href.startswith("/mooc2-ans/work/library/review-work"))

    def test_submitted_row_is_gradeable(self):
        self.assertTrue(self.rows[0].has_submission)

    def test_reviewed_row_is_still_a_submission(self):
        # 已批 = 批过了，作答还在；取数阶段仍应认得，不能当成未交。
        html = _fixture("mark_list_row.html").replace("To be reviewed", "Reviewed")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].status, "已批")
        self.assertTrue(rows[0].has_submission)

    def test_legacy_chinese_status_submitted_counts(self):
        html = _fixture("mark_list_row.html").replace("To be reviewed", "已交")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].status, "已交")
        self.assertTrue(rows[0].has_submission)

    def test_unsubmitted_row_is_not_gradeable(self):
        html = _fixture("mark_list_row.html").replace(
            "To be reviewed", "To be submitted"
        ).replace("12-07 14:53", "—")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].status, "未交")
        self.assertFalse(rows[0].has_submission)

    def test_status_without_answer_id_is_not_gradeable(self):
        # 有状态但拿不到 workAnswerId：无法定位作答，不算可评分提交。
        html = _fixture("mark_list_row.html").replace('id="33333333"', 'id="row1"')
        html = html.replace("&amp;workAnswerId=33333333", "")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].answer_id, "")
        self.assertFalse(rows[0].has_submission)

    def test_answer_id_falls_back_to_review_link_when_row_id_missing(self):
        # 行容器 id 不是 answerId 时，退回从操作栏 data 链接里抠。
        html = _fixture("mark_list_row.html").replace(' id="33333333"', "")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].answer_id, "33333333")
        self.assertTrue(rows[0].has_submission)

    def test_createid_is_not_mistaken_for_answer_id(self):
        # 行上还有 createid="412996597"，它不是 answerId；没有 ul id 也没有
        # workAnswerId 时必须解析成空，而不是把 createid 当作 answerId 去取页面。
        html = _fixture("mark_list_row.html").replace(' id="33333333"', "")
        html = html.replace("&amp;workAnswerId=33333333", "")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].answer_id, "")
        self.assertNotEqual(rows[0].answer_id, "412996597")

    def test_unknown_status_text_fails_closed(self):
        # 出现没见过的状态文案时按「不可评分」处理，不让未交的混进来；
        # 代价是这种人会缺分，靠名单比对暴露，而不是悄悄批错。
        html = _fixture("mark_list_row.html").replace("To be reviewed", "Resubmitted")
        rows = parse_mark_list(html, "44444444")
        self.assertEqual(rows[0].status, "")
        self.assertFalse(rows[0].has_submission)

    def test_row_without_student_no_is_skipped(self):
        html = _fixture("mark_list_row.html").replace("202400000001", "not-a-number")
        self.assertEqual(parse_mark_list(html, "44444444"), [])

    def test_empty_page_returns_empty(self):
        self.assertEqual(parse_mark_list("", "44444444"), [])
        self.assertEqual(parse_mark_list("<html><body></body></html>", "44444444"), [])


# 旧实现猜测的结构：title 用 div、入口是 review-work 链接。真实页面里
# review-work 出现 0 次，因此该结构不再支持，仅用于固定「现在会返回空」。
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
    """夹具 ``assignment_list.html`` 是真实列表页的两个作业块（标识已置换）。"""

    def setUp(self):
        self.rows = parse_assignment_list(_fixture("assignment_list.html"))

    def test_real_page_parses_two_assignments(self):
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(
            [r.title for r in self.rows], ["第5章第2次作业", "第5章第1次作业"]
        )

    def test_work_id_comes_from_view_work_not_from_mark_entry(self):
        # viewWork 的第二个参数才是 workId；mark 入口里的 id 是作业数据库 id。
        self.assertEqual(self.rows[0].work_id, "44444444")
        self.assertEqual(self.rows[1].work_id, "44444445")

    def test_mark_entry_id_is_the_assignment_db_id(self):
        self.assertEqual(self.rows[0].db_id, "600000006")
        self.assertEqual(self.rows[1].db_id, "138127003")

    def test_counts_come_from_unreview_submitted_unsubmitted(self):
        first, second = self.rows
        self.assertEqual(
            (first.unreviewed, first.submitted, first.unsubmitted, first.total),
            (18, 18, 80, 98),
        )
        self.assertEqual(
            (second.unreviewed, second.submitted, second.unsubmitted, second.total),
            (96, 96, 2, 98),
        )

    def test_mark_href_points_at_mark_page_without_escaped_amp(self):
        href = self.rows[0].mark_href
        self.assertTrue(href.startswith("/mooc2-ans/work/mark?"))
        self.assertIn("id=600000006", href)
        self.assertIn("cpi=300000003", href)
        self.assertNotIn("&amp;", href)

    def test_mark_entry_id_agrees_with_li_db_id(self):
        # 两个来源（li 的 id 与 mark 链接的 id 参数）必须指向同一个作业，
        # 对不上就说明抽错了值。
        for row in self.rows:
            query = parse_qs(urlsplit(row.mark_href).query)
            self.assertEqual(query["id"], [row.db_id])

    def test_old_review_work_structure_is_no_longer_supported(self):
        # 明确的行为：旧构造结构（review-work 链接 + div.title）返回空列表。
        # 真实页面没有 review-work 链接，继续兼容它只会掩盖静默失败。
        self.assertEqual(parse_assignment_list(ASSIGNMENT_LIST_HTML), [])

    def test_empty_page_returns_empty(self):
        self.assertEqual(parse_assignment_list(""), [])
        self.assertEqual(parse_assignment_list("<html><body><ul></ul></body></html>"), [])

    def test_block_without_title_is_skipped(self):
        html = (
            '<ul><li id="work600000006">'
            '<a class="piyueBtn" href="/mooc2-ans/work/mark?id=600000006">Review</a>'
            "</li></ul>"
        )
        self.assertEqual(parse_assignment_list(html), [])

    def test_view_work_accepts_double_quoted_or_escaped_arguments(self):
        # onclick 用双引号包属性时，内层引号会写成 &quot; 或 "。两种都要认得，
        # 否则页面模板换个引号风格就静默解析成 0 条。
        template = (
            '<ul><li id="work999">'
            '<h2 class="list_li_tit" onclick="viewWork({q}enc{q},{q}77777777{q},'
            '{q}200000002{q})">作业A</h2>'
            "<p><em class=\"fs28\">3</em>Unreview "
            "<span>4 submitted</span> <span>5 unsubmitted</span></p>"
            '<a class="piyueBtn" href="/mooc2-ans/work/mark?id=999">Review</a>'
            "</li></ul>"
        )
        for quote in ('"', "&quot;"):
            with self.subTest(quote=quote):
                rows = parse_assignment_list(template.format(q=quote))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].work_id, "77777777")
                self.assertEqual(rows[0].db_id, "999")
                self.assertEqual(
                    (rows[0].unreviewed, rows[0].submitted, rows[0].unsubmitted),
                    (3, 4, 5),
                )

    def test_counts_ignore_numbers_that_are_not_the_badge(self):
        # 计数徽章的数字紧跟在标签后面（>18 submitted / <em>18</em>Unreview）。
        # 正文里出现的“100 submitted items”之类不能被当成计数。
        html = (
            '<ul><li id="work999">'
            '<h2 class="list_li_tit" onclick="viewWork(\'e\',\'77777777\',\'2\')">A</h2>'
            "<p>100 submitted items archived, 7 unsubmitted drafts</p>"
            "<span>4 submitted</span><span>5 unsubmitted</span>"
            "</li></ul>"
        )
        rows = parse_assignment_list(html)
        self.assertEqual(
            (rows[0].unreviewed, rows[0].submitted, rows[0].unsubmitted), (0, 4, 5)
        )

    def test_block_without_workid_is_skipped(self):
        # 没有 viewWork(...) 就拿不到 workId，这个作业无法用来取名单，跳过。
        html = (
            '<ul><li id="work600000006">'
            '<h2 class="list_li_tit">第5章第2次作业</h2>'
            '<p><em class="fs28">18</em>Unreview</p>'
            '<a class="piyueBtn" href="/mooc2-ans/work/mark?id=600000006">Review</a>'
            "</li></ul>"
        )
        self.assertEqual(parse_assignment_list(html), [])

    def test_block_without_counts_keeps_assignment_with_zero_counts(self):
        html = (
            '<ul><li id="work600000006">'
            '<h2 class="list_li_tit" onclick="viewWork(\'enc\',\'44444444\',\'200000002\')">'
            "第5章第2次作业</h2>"
            "</li></ul>"
        )
        rows = parse_assignment_list(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0].unreviewed, rows[0].submitted, rows[0].unsubmitted, rows[0].total),
            (0, 0, 0, 0),
        )
        self.assertEqual(rows[0].db_id, "600000006")


class WorkListUrlTests(unittest.TestCase):
    """``Config.work_list_url`` 按真实列表页 URL 形态拼装。"""

    def setUp(self):
        self.cfg = Config(
            course_id="100000001", clazz_id="200000002", cpi="300000003",
            work_dir=Path("unused"),
        )

    def test_points_at_course_work_list_page(self):
        parts = urlsplit(self.cfg.work_list_url)
        self.assertEqual(parts.scheme, "https")
        self.assertEqual(parts.netloc, "mooc2-ans.chaoxing.com")
        self.assertEqual(parts.path, "/mooc2-ans/work/list")

    def test_carries_course_clazz_and_cpi(self):
        query = parse_qs(urlsplit(self.cfg.work_list_url).query)
        self.assertEqual(query["courseid"], ["100000001"])
        self.assertEqual(query["clazzid"], ["200000002"])
        self.assertEqual(query["cpi"], ["300000003"])


class ListAssignmentsTests(unittest.TestCase):
    """``Lms.list_assignments()`` 用 ``config.work_list_url`` 取页面，不再要求调用方传 URL。

    浏览器那一层（``xzp.browser``）是本模块的外部依赖，在这里替换掉，
    这样测的是「地址从哪来、页面怎么解析」，不碰任何私有 helper。
    """

    def setUp(self):
        self.cfg = Config(
            course_id="100000001", clazz_id="200000002", cpi="300000003",
            work_dir=Path("unused"),
        )
        self.api = Lms(self.cfg, session=mock.Mock())

    def test_reads_configured_url_and_parses(self):
        seen: list[str] = []

        def fake_read_page_html(session, url, **kwargs) -> str:
            seen.append(url)
            # _page_html 要求完整文档（真实页面总是有 <html>），夹具只存了作业块。
            return "<html><body>" + _fixture("assignment_list.html") + "</body></html>"

        with mock.patch.object(
            lms_module.browser, "read_page_html", side_effect=fake_read_page_html
        ):
            rows = self.api.list_assignments()

        self.assertEqual(seen, [self.cfg.work_list_url])
        self.assertEqual([r.work_id for r in rows], ["44444444", "44444445"])
        self.assertEqual(rows[0].submitted, 18)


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
