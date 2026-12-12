"""写分与回读对账的离线单测：六条路径，不碰网络。"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import state as state_module  # noqa: E402
from xzp import write  # noqa: E402

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


# 真实批阅页 #form1 的字段结构（真实标识已全部置换为假值）。
REVIEW_HTML = _fixture("review_work_form1.html")


def _parsed(score: int = 88) -> write.ScoreWriteRequest:
    return write.parse_review_form(
        REVIEW_HTML, work_id="44444444", answer_id="33333333", score=score
    )


def _request(score: int = 88) -> write.ScoreWriteRequest:
    return _parsed(score)


class ParseFormTests(unittest.TestCase):
    def test_parses_hidden_fields(self):
        req = _parsed()
        self.assertEqual(req.enc, "enc_fake_0001")
        self.assertEqual(req.course_id, "100000001")
        self.assertEqual(req.upload_time_stamp, "1700000000000")
        self.assertEqual(req.full_score, 100)

    def test_rejects_page_without_form(self):
        with self.assertRaises(write.WriteError):
            write.parse_review_form(
                "<html>用户登录</html>", work_id="1", answer_id="2", score=80
            )

    def test_rejects_missing_enc(self):
        html = REVIEW_HTML.replace('value="enc_fake_0001"', 'value=""')
        with self.assertRaises(write.WriteError):
            write.parse_review_form(html, work_id="1", answer_id="2", score=80)


class RequestTests(unittest.TestCase):
    def test_score_out_of_range_rejected(self):
        with self.assertRaises(write.WriteError):
            _request(101).validate()

    def test_status_is_serialized_once_as_zero(self):
        # 真实页面两个 id="status"：value=3 那个在 #form1 之外，form 内只有 value=0。
        # jQuery $("#form1").serialize() 只序列化 form 内控件 -> 请求体只有 status=0。
        body = write.build_form_body(_parsed())
        self.assertEqual(body["status"], ["0"])

    def test_url_score_matches_body(self):
        req = _parsed(88)
        self.assertIn("score=88", write.build_url(req))
        self.assertEqual(write.build_form_body(req)["score"], ["88"])

    def test_answerwqbid_is_question_rid_plus_comma(self):
        # 真实页面提交前 JS 把它设成 "141838940,"（= 题目区块 rid + 尾逗号），照抄这个形状。
        req = _parsed()
        self.assertEqual(req.answer_wqbid, "99999999,")
        self.assertEqual(write.build_form_body(req)["answerwqbid"], ["99999999,"])

    def test_body_carries_the_rest_of_the_real_form_fields(self):
        # 期望值全部是夹具里的字面量（真实页面同结构，标识已置换）。
        body = write.build_form_body(_parsed())
        self.assertEqual(body["bbsid"], ["bbsid_fake_0003"])
        self.assertEqual(body["mooc"], ["1"])
        self.assertEqual(body["firstHeader"], ["2"])
        self.assertEqual(body["grading"], ["0"])
        self.assertEqual(body["openc"], [""])

    def test_empty_comment_is_still_submitted(self):
        # 真实 form 内的 comment 是空 textarea，serialize 会产出 comment= 空串。
        self.assertEqual(write.build_form_body(_parsed())["comment"], [""])

    def test_per_question_fields_reproduce_the_real_form(self):
        # perScore/qscore/answer/recordTarget 照抄页面字面量，只有 score<rid> 被写成我们的分。
        body = write.build_form_body(_parsed(88))
        self.assertEqual(body["perScore99999999"], ["100"])
        self.assertEqual(body["qscore99999999"], ["100.0"])
        self.assertEqual(body["score99999999"], ["88"])
        self.assertEqual(body["answer99999999"], [""])
        self.assertEqual(body["recordTarget99999999"], [""])

    def test_single_question_takes_the_whole_score(self):
        req = write.parse_review_form(
            _fixture("review_work_form1.html"),
            work_id="44444444", answer_id="33333333", score=88,
        )
        self.assertEqual([(q.rid, q.score) for q in req.questions], [("99999999", 88)])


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

    def test_consecutive_failures_still_respect_min_interval(self):
        # 失败分支 continue 曾跳过 sleep，导致连续失败时下一份零间隔突发。
        plan = write.plan_writes(
            "44444444",
            [("00000001", "33333333", 88), ("00000002", "44444444", 90)],
            min_interval_s=5.0,
        )
        slept: list[float] = []
        results = write.execute(
            plan,
            request_for=lambda no, ans, score: _request(score),
            transport=lambda req: (200, '{"status":false,"msg":"拒绝"}'),
            dry_run=False,
            readback=lambda: {},
            sleep=slept.append,
            log=lambda _: None,
        )
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r.confirmed for r in results))
        # 两人之间仍必须有一次 ≥5 秒的间隔，失败不豁免限速。
        self.assertEqual(len(slept), 1)
        self.assertEqual(slept[0], 5.0)

    def test_circuit_breaker_stops_after_three_consecutive_failures(self):
        # ADR-0002：连续 3 份失败即中止整批，不再往平台写后面的。
        plan = write.plan_writes(
            "44444444",
            [("00000001", "11111111", 88), ("00000002", "22222222", 89),
             ("00000003", "33333333", 90), ("00000004", "44444444", 91)],
            min_interval_s=0,
        )
        sent: list = []

        def transport(req):
            sent.append(req.answer_id)
            return 403, "forbidden"

        def request_for(no, ans, score):
            req = _request(score)
            return dataclasses.replace(req, answer_id=ans)

        with self.assertRaises(write.BatchAborted) as ctx:
            write.execute(
                plan,
                request_for=request_for,
                transport=transport, dry_run=False, readback=lambda: {},
                sleep=lambda _: None, log=lambda _: None,
            )
        self.assertIn("熔断", ctx.exception.reason)
        results = ctx.exception.results
        self.assertEqual(len(results), 3)   # 第 4 份没发
        self.assertEqual(sent, ["11111111", "22222222", "33333333"])
        self.assertTrue(all(not r.confirmed for r in results))

    def test_success_resets_consecutive_failure_counter(self):
        plan = write.plan_writes(
            "44444444",
            [("00000001", "11111111", 88), ("00000002", "22222222", 89),
             ("00000003", "33333333", 90), ("00000004", "44444444", 91)],
            min_interval_s=0,
        )
        outcomes = [(403, "forbidden"),
                    (200, '{"status":true}'),
                    (403, "forbidden"),
                    (403, "forbidden")]
        sent: list = []

        def transport(req):
            sent.append(req.answer_id)
            return outcomes[len(sent) - 1]

        def request_for(no, ans, score):
            return dataclasses.replace(_request(score), answer_id=ans)

        rows = {"00000002": write.ReadbackRow("00000002", 89.0, "已批",
                                              review_time="2026-12-11 20:00")}
        results = write.execute(
            plan, request_for=request_for,
            transport=transport, dry_run=False, readback=lambda: rows,
            sleep=lambda _: None, log=lambda _: None,
        )
        # 失败 → 成功（计数清零）→ 失败 → 失败：第 4 份仍会发，不触发熔断。
        self.assertEqual(len(sent), 4)
        self.assertTrue(results[1].confirmed)
        self.assertTrue(all(not r.confirmed for i, r in enumerate(results) if i != 1))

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
        self.assertEqual(write.summarise(results),
                         {"total": 1, "confirmed": 1, "skipped": 0, "failed": 0})


class StateGateTests(unittest.TestCase):
    """ADR-0002 的状态门槛：跳过、落盘、三种整批中止。"""

    def _ctx(self):
        tmp = tempfile.TemporaryDirectory()
        work_dir = Path(tmp.name)
        state = state_module.BatchState(work_dir, "44444444")
        version = state_module.SubmissionVersion("1700000000000", "uploadEnc_fake_0002")
        return tmp, state, version

    def _execute(self, state, *, transport=None, rows=None, items=None):
        plan = write.plan_writes(
            "44444444",
            items or [("00000001", "33333333", 88)],
            min_interval_s=0,
        )
        return write.execute(
            plan,
            request_for=lambda no, ans, score: _request(score),
            transport=transport or (lambda req: (200, '{"status":true}')),
            dry_run=False,
            readback=lambda: rows if rows is not None else {
                "00000001": write.ReadbackRow("00000001", 88.0, "已批", review_time="t")
            },
            sleep=lambda _: None,
            log=lambda _: None,
            state=state,
        )

    def test_confirmed_same_version_is_skipped_without_request(self):
        tmp, state, version = self._ctx()
        with tmp:
            state.record("33333333", version, status=state_module.CONFIRMED, target_score=88)
            sent = []

            def transport(req):
                sent.append(req)
                return 200, '{"status":true}'

            results = self._execute(state, transport=transport)
            self.assertEqual(sent, [])
            self.assertTrue(results[0].skipped)
            self.assertFalse(results[0].confirmed)

    def test_same_version_exception_is_skipped_without_request(self):
        # ADR-0002:37 —— 异常的交人处理，绝不自动重试写分。
        tmp, state, version = self._ctx()
        with tmp:
            state.record("33333333", version, status=state_module.EXCEPTION,
                         note="上轮回读不一致")
            sent = []

            def transport(req):
                sent.append(req)
                return 200, '{"status":true}'

            results = self._execute(state, transport=transport)
            self.assertEqual(sent, [])
            self.assertTrue(results[0].skipped)

    def test_state_write_failure_is_not_swallowed_as_transport_error(self):
        # 状态落盘失败绝不能被当成「传输异常→回读」，否则会在没记结论时继续写。
        tmp, state, version = self._ctx()
        with tmp:
            def broken_state(*a, **k):
                raise state_module.StateError("disk full")

            state.record = broken_state
            with self.assertRaises(state_module.StateError):
                self._execute(state)

    def test_success_records_confirmed(self):
        tmp, state, version = self._ctx()
        with tmp:
            results = self._execute(state)
            self.assertTrue(results[0].confirmed)
            rec = state.get("33333333", version)
            self.assertEqual(rec.status, state_module.CONFIRMED)
            self.assertEqual(rec.target_score, 88)

    def test_business_failure_records_exception(self):
        tmp, state, version = self._ctx()
        with tmp:
            self._execute(state, transport=lambda req: (200, '{"status":false,"msg":"no"}'))
            self.assertEqual(state.get("33333333", version).status, state_module.EXCEPTION)

    def test_version_change_with_written_old_record_aborts_batch(self):
        tmp, state, version = self._ctx()
        with tmp:
            old = state_module.SubmissionVersion("1600000000000", "old-enc")
            state.record("33333333", old, status=state_module.CONFIRMED, target_score=88)
            # 请求里带的是新版本（夹具的 enc 与 old 不同），旧的已确认 ⇒ 整批中止。
            sent = []

            def transport(req):
                sent.append(req)
                return 200, '{"status":true}'

            with self.assertRaises(write.BatchAborted) as ctx:
                self._execute(state, transport=transport)
            self.assertEqual(sent, [])
            self.assertIn("版本变化", ctx.exception.reason)

    def test_login_page_html_aborts_immediately(self):
        tmp, state, version = self._ctx()
        with tmp:
            sent = []

            def transport(req):
                sent.append(req)
                return 200, "<html>用户登录</html>"

            with self.assertRaises(write.BatchAborted) as ctx:
                self._execute(state, transport=transport)
            self.assertEqual(len(sent), 1)
            self.assertIn("会话失效", ctx.exception.reason)
            self.assertEqual(state.get("33333333", version).status, state_module.EXCEPTION)

    def test_empty_readback_aborts_batch(self):
        tmp, state, version = self._ctx()
        with tmp:
            with self.assertRaises(write.BatchAborted) as ctx:
                self._execute(state, rows={})
            self.assertIn("整表缺行", ctx.exception.reason)

    def test_dry_run_does_not_touch_state_file(self):
        tmp, state, version = self._ctx()
        with tmp:
            write.execute(
                write.plan_writes("44444444", [("00000001", "33333333", 88)],
                                  min_interval_s=0),
                request_for=lambda *a: _request(), dry_run=True,
                log=lambda _: None, state=state,
            )
            self.assertFalse(state.path.exists())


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

    def test_columns_are_located_by_header_not_position(self):
        """乱序列仍应读对提交/批阅时间——硬编码 row[11]/row[12] 会静默错位。"""
        import tempfile

        import openpyxl

        with tempfile.TemporaryDirectory() as tmp:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["作业名称：乱序表"])
            # 故意把提交/批阅时间挪到末尾，且中间插一列假数据。
            headers = ["学号/工号", "学生姓名", "分数", "状态", "获取时间",
                       "其它总得分", "批阅时间", "trailing", "提交时间"]
            ws.append(headers)
            ws.append([""] * 9)
            ws.append(["00000001", "甲", 0.0, "已批", "", 88.0,
                       "2026-12-11 20:05", "noise", "12-07 14:53"])
            path = Path(tmp) / "shuffled.xlsx"
            wb.save(path)
            rows = write.parse_grade_xlsx(path)
        row = rows["00000001"]
        self.assertEqual(row.score, 88.0)
        self.assertEqual(row.submit_time, "12-07 14:53")
        self.assertEqual(row.review_time, "2026-12-11 20:05")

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
