"""写分与回读对账的离线单测：六条路径，不碰网络。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import write  # noqa: E402

# 全部伪造：课程号、objectid、学号都是假值。
REVIEW_HTML = """
<html><body>
<form action="/mooc2-ans/work/library/save-review" name="form1" method="post" id="form1">
  <input type="hidden" name="courseid" id="courseId" value="111">
  <input type="hidden" name="clazzid" value="222" id="classId">
  <input type="hidden" name="workAnswerId" id="workAnswerId" value="33333333">
  <input type="hidden" name="workId" id="workId" value="44444444">
  <input type="hidden" name="score" id="score">
  <input type="hidden" id="enc" name="enc" value="deadbeef">
  <input type="hidden" id="fullScore" name="fullScore" value="100">
  <input type="hidden" id="cpi" name="cpi" value="555">
  <input type="hidden" id="markType" name="markType" value="0">
  <input type="hidden" id="uploadTimeStamp" name="uploadTimeStamp" value="1700000000000">
  <input type="hidden" id="uploadEnc" name="uploadEnc" value="beefdead">
  <input type="hidden" id="status" name="status" value="3">
  <input type="hidden" id="status" name="status" value="0">
</form>
</body></html>
"""


def _request(score: int = 88) -> write.ScoreWriteRequest:
    return write.ScoreWriteRequest(
        work_id="44444444",
        answer_id="33333333",
        score=score,
        course_id="111",
        clazz_id="222",
        cpi="555",
        enc="deadbeef",
    )


class ParseFormTests(unittest.TestCase):
    def test_parses_hidden_fields(self):
        req = write.parse_review_form(
            REVIEW_HTML, work_id="44444444", answer_id="33333333", score=88
        )
        self.assertEqual(req.enc, "deadbeef")
        self.assertEqual(req.course_id, "111")
        self.assertEqual(req.upload_time_stamp, "1700000000000")
        self.assertEqual(req.full_score, 100)

    def test_rejects_page_without_form(self):
        with self.assertRaises(write.WriteError):
            write.parse_review_form(
                "<html>用户登录</html>", work_id="1", answer_id="2", score=80
            )

    def test_rejects_missing_enc(self):
        html = REVIEW_HTML.replace('id="enc" name="enc" value="deadbeef"',
                                   'id="enc" name="enc" value=""')
        with self.assertRaises(write.WriteError):
            write.parse_review_form(html, work_id="1", answer_id="2", score=80)


class RequestTests(unittest.TestCase):
    def test_score_out_of_range_rejected(self):
        with self.assertRaises(write.WriteError):
            _request(101).validate()

    def test_body_keeps_both_status_items(self):
        body = write.build_form_body(_request())
        self.assertEqual(body["status"], ["3", "0"])

    def test_url_score_matches_body(self):
        req = _request(88)
        self.assertIn("score=88", write.build_url(req))
        self.assertEqual(write.build_form_body(req)["score"], ["88"])


class ClassifyTests(unittest.TestCase):
    def test_success(self):
        out = write.classify_response(200, '{"status":true}')
        self.assertTrue(out.ok)

    def test_business_false(self):
        out = write.classify_response(200, '{"status":false,"msg":"拒绝"}')
        self.assertFalse(out.ok)
        self.assertEqual(out.message, "拒绝")

    def test_http_403(self):
        out = write.classify_response(403, "forbidden")
        self.assertFalse(out.ok)

    def test_html_login_page_is_not_success(self):
        # 会话失效时平台返回 HTTP 200 的登录页，只凭状态码会误判。
        out = write.classify_response(200, "<!DOCTYPE html><html><body>用户登录</body></html>")
        self.assertFalse(out.ok)
        self.assertEqual(out.raw_kind, "html")

    def test_non_json_text_is_not_success(self):
        out = write.classify_response(200, "OK")
        self.assertFalse(out.ok)


class ReconcileTests(unittest.TestCase):
    def test_match(self):
        row = write.ReadbackRow("00000001", 88.0, "已批", review_time="2026-12-11 20:00")
        self.assertTrue(write.reconcile(88, row).ok)

    def test_missing_row(self):
        res = write.reconcile(88, None)
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, "readback_missing_row")

    def test_not_reviewed(self):
        row = write.ReadbackRow("00000001", 0.0, "待批")
        self.assertEqual(write.reconcile(88, row).reason, "readback_not_reviewed")

    def test_score_mismatch(self):
        row = write.ReadbackRow("00000001", 90.0, "已批", review_time="2026-12-11 20:00")
        self.assertEqual(write.reconcile(88, row).reason, "readback_score_mismatch")

    def test_zero_score_can_still_be_confirmed(self):
        row = write.ReadbackRow("00000001", 0.0, "已批", review_time="2026-12-11 20:00")
        self.assertTrue(write.reconcile(0, row).ok)


class ExecuteTests(unittest.TestCase):
    def _plan(self) -> write.WritePlan:
        return write.plan_writes(
            "44444444", [("00000001", "33333333", 88)], min_interval_s=0
        )

    def test_dry_run_sends_nothing(self):
        sent: list = []

        def transport(req):  # pragma: no cover - 不应被调用
            sent.append(req)
            return 200, '{"status":true}'

        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=transport,
            dry_run=True,
            log=lambda _: None,
        )
        self.assertEqual(sent, [])
        self.assertFalse(results[0].confirmed)

    def test_missing_transport_rejected(self):
        with self.assertRaises(write.WriteError):
            write.execute(self._plan(),
                          request_for=lambda *a: _request(), dry_run=False)

    def test_success_path(self):
        rows = {"00000001": write.ReadbackRow("00000001", 88.0, "已批",
                                              review_time="2026-12-11 20:00")}
        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=lambda req: (200, '{"status":true}'),
            dry_run=False,
            readback=lambda: rows,
            sleep=lambda _: None,
            log=lambda _: None,
        )
        self.assertTrue(results[0].confirmed)

    def test_business_false_is_not_confirmed(self):
        rows = {"00000001": write.ReadbackRow("00000001", 0.0, "待批")}
        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=lambda req: (200, '{"status":false,"msg":"拒绝"}'),
            dry_run=False,
            readback=lambda: rows,
            sleep=lambda _: None,
            log=lambda _: None,
        )
        self.assertFalse(results[0].confirmed)
        self.assertIn("status=", results[0].error)

    def test_timeout_then_readback_matches_counts_as_success(self):
        # 超时可能发生在服务端已提交之后：回读一致即记成功，且不重发。
        calls: list = []

        def transport(req):
            calls.append(req)
            raise TimeoutError("read timed out")

        rows = {"00000001": write.ReadbackRow("00000001", 88.0, "已批",
                                              review_time="2026-12-11 20:00")}
        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=transport,
            dry_run=False,
            readback=lambda: rows,
            sleep=lambda _: None,
            log=lambda _: None,
        )
        self.assertEqual(len(calls), 1)  # 只有一次，没有盲重发
        self.assertTrue(results[0].confirmed)
        self.assertIn("传输异常", results[0].error)

    def test_version_change_detected_by_readback_mismatch(self):
        rows = {"00000001": write.ReadbackRow("00000001", 75.0, "已批",
                                              review_time="2026-12-11 20:00")}
        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=lambda req: (200, '{"status":true}'),
            dry_run=False,
            readback=lambda: rows,
            sleep=lambda _: None,
            log=lambda _: None,
        )
        self.assertFalse(results[0].confirmed)
        self.assertEqual(results[0].reconcile.reason, "readback_score_mismatch")

    def test_plan_rejects_duplicate_answer_id(self):
        with self.assertRaises(write.WriteError):
            write.plan_writes("1", [("00000001", "33333333", 80),
                                    ("00000002", "33333333", 81)])

    def test_summary_counts_only_confirmed(self):
        rows = {"00000001": write.ReadbackRow("00000001", 88.0, "已批",
                                              review_time="2026-12-11 20:00")}
        results = write.execute(
            self._plan(),
            request_for=lambda *a: _request(),
            transport=lambda req: (200, '{"status":true}'),
            dry_run=False,
            readback=lambda: rows,
            sleep=lambda _: None,
            log=lambda _: None,
        )
        self.assertEqual(write.summarise(results), {"total": 1, "confirmed": 1, "failed": 0})


class GradeXlsxTests(unittest.TestCase):
    """成绩表解析：表头跨两行，主分数列是「其它总得分」而不是「分数」。"""

    def _workbook(self, tmp: Path):
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "作业"
        ws.append(["作业名称：某次作业"] + [""] * 8)
        # 主表头行：A..P 纵合并，Q..S 是分组表头
        ws.append([
            "学号/工号", "学生姓名", "单位ID", "院系", "专业", "班级",
            "课程ID", "课程名称", "分数", "状态", "获取时间", "提交时间",
            "批阅时间", "批阅教师", "提交IP", "其他", "其它总得分", "", "",
        ])
        ws.append([""] * 16 + ["", "其它总得分", "（1）", "题目批语"])
        # 数据行：未交（分数列为 0，总得分为空）
        ws.append(["00000001", "甲", "1", "d", "m", "c", "9", "n",
                   0.0, "未交", "", "", "", "", "", "", None, None, None])
        # 数据行：待批（分数列也是 0，总得分 0）
        ws.append(["00000002", "乙", "1", "d", "m", "c", "9", "n",
                   0.0, "待批", "", "12-07 14:53", "", "", "", "", 0.0, 0.0, None])
        # 数据行：已批 88
        ws.append(["00000003", "丙", "1", "d", "m", "c", "9", "n",
                   0.0, "已批", "", "12-07 15:00", "2026-12-11 20:00", "", "", "", 88.0, 88.0, None])
        path = tmp / "grades.xlsx"
        wb.save(path)
        return path

    def test_reads_total_score_column_not_score_column(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = self._workbook(Path(tmp))
            rows = write.parse_grade_xlsx(path)
        self.assertEqual(len(rows), 3)
        # 「分数」列对未交学生是 0.0，但总得分列是空 -> 必须是 None，不能读成 0。
        self.assertIsNone(rows["00000001"].score)
        self.assertEqual(rows["00000002"].score, 0.0)
        self.assertEqual(rows["00000003"].score, 88.0)

    def test_status_and_reviewed(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            rows = write.parse_grade_xlsx(self._workbook(Path(tmp)))
        self.assertFalse(rows["00000002"].reviewed)
        self.assertTrue(rows["00000003"].reviewed)
        self.assertEqual(write.reconcile(88, rows["00000003"]).ok, True)
        self.assertEqual(
            write.reconcile(88, rows["00000002"]).reason, "readback_not_reviewed"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
