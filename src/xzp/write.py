"""写分与回读对账：默认 dry-run，绝不默认联网。

事实来源：``docs/research/issue-4-write-path-2026-12-11.md``。本模块只做两件事——
把一次写分请求**准确地构造出来**，以及把平台返回**准确地判成败**。真正的传输由调用方
注入，因此离线单测可以不碰网络，也不会误写平台。

设计上刻意有几处「宁可失败」：

* 成功必须是 HTTP 200 **且** body 能解析成 JSON **且** ``status is True``。
  会话失效时平台会返回 HTTP 200 的登录页 HTML，只看状态码会误判成成功。
* 超时或连接中断后**先回读再决定**，不盲重发：请求体里没有幂等标记，
  超时可能发生在服务端已经提交之后。
* 抛异常永远好过猜：解析不到隐藏字段、回读缺行、数值不等，都要显式报错。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from .state import CONFIRMED, EXCEPTION, WRITTEN, BatchState, SubmissionVersion

SAVE_REVIEW_PATH = "/mooc2-ans/work/library/save-review"

# 保守设定：串行、单请求在途、相邻写请求 ≥5 秒。
# **这是依不可逆风险拍的值，不是平台实测的安全频率**，没有证据表明 5 秒足够或必要。
DEFAULT_MIN_INTERVAL_S = 5.0

# ADR-0002：连续 3 份写分失败即中止整批——不可逆写分不能一直错下去。
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3

# 批阅页里 id 与 name 不一致的字段（HTML 实测如此），构造 body 时按 name 取 id 的值。
_FORM_FIELDS: tuple[tuple[str, str], ...] = (
    ("courseid", "courseId"),
    ("clazzid", "classId"),
    ("bbsid", "bbsid"),
    ("mooc", "mooc"),
    ("isdisplaytable", "isdisplaytable"),
    ("isRework", "isRework"),
    ("isWork", "isWork"),
    ("workId", "workId"),
    ("score", "score"),
    ("answerwqbid", "answerwqbid"),
    ("firstHeader", "firstHeader"),
    ("pageNum", "pageNum"),
    ("average", "average"),
    ("enc", "enc"),
    ("grading", "grading"),
    ("fullScore", "fullScore"),
    ("back", "back"),
    ("openc", "openc"),
    ("cpi", "cpi"),
    ("markType", "markType"),
    ("uploadtype", "uploadtype"),
    ("uploadTimeStamp", "uploadTimeStamp"),
    ("uploadEnc", "uploadEnc"),
    ("groupId", "groupId"),
    ("from", "from"),
    ("topicid", "topicid"),
    ("sort", "sort"),
    ("order", "order"),
    ("status", "status"),
    ("pages", "pages"),
    ("size", "size"),
    ("checkHiddenObjectQuestion", "checkHiddenObjectQuestion"),
    ("checkHiddenTitle", "checkHiddenTitle"),
    ("checkHiddenAnswer", "checkHiddenAnswer"),
    ("checkSubjectAnswerWordNum", "checkSubjectAnswerWordNum"),
    ("aiFeedbackDecisions", "aiFeedbackDecisions"),
)

_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class QuestionScore:
    """一题的逐题分记录。

    真实 form 里每题有一组字段，缺一组服务端就无法复算总分：

    * ``perScore<rid>``：该题满分（页面写死的字面量，如实照抄）
    * ``qscore<rid>``：页面渲染时该题满分的浮点字面量（如 ``100.0``）
    * ``score<rid>``：**我们要写的**该题得分（text input，提交前由 JS 或人工填）
    * ``answer<rid>``：该题批语编辑器内容
    * ``recordTarget<rid>``：该题得分点明细 JSON（无得分点时为空串）
    """

    rid: str
    score: int
    per_score: str = ""
    q_score: str = ""
    answer: str = ""
    record_target: str = ""


class WriteError(RuntimeError):
    """写分链路的硬失败：字段缺失、返回不可判、回读不一致。"""


class BatchAborted(WriteError):
    """整批不可用（ADR-0002）：必须停下来交人处理，不能继续写后面的。

    ``results`` 是中止前已经产出的结果，调用方仍应把它们写进异常清单。
    中止本身不代表前面的写分失败了——只代表这一批不能自动跑完。
    """

    def __init__(self, reason: str, results: Sequence["WriteResult"] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.results: list[WriteResult] = list(results or [])


# --------------------------------------------------------------------------- #
# 请求构造
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ScoreWriteRequest:
    """一次写分请求所需的全部平台参数。

    值全部来自批阅页隐藏字段——不要手搓，手搓的 ``enc`` / ``uploadEnc`` /
    ``answerwqbid`` 几乎必然与原表单不一致。
    """

    work_id: str
    answer_id: str
    score: int
    course_id: str
    clazz_id: str
    cpi: str
    enc: str
    upload_time_stamp: str = ""
    upload_enc: str = ""
    answer_wqbid: str = ""
    full_score: int = 100
    bbs_id: str = ""
    mooc: str = ""
    first_header: str = ""
    grading: str = ""
    openc: str = ""
    comment: str = ""
    questions: tuple[QuestionScore, ...] = ()
    # 真实页面 id="status" 出现两次：value=3 在 #form1 **之外**，value=0 在 form 之内。
    # jQuery $("#form1").serialize() 只收 form 内控件，真实请求体只有一项 status=0。
    status_values: tuple[str, ...] = ("0",)

    def validate(self) -> None:
        if not (0 <= int(self.score) <= int(self.full_score)):
            raise WriteError(
                f"分数 {self.score} 超出 0–{self.full_score}，拒绝写分"
            )
        if int(self.score) != self.score:
            raise WriteError(f"只写整数分，收到 {self.score!r}")
        for name, value in (
            ("work_id", self.work_id),
            ("answer_id", self.answer_id),
            ("course_id", self.course_id),
            ("clazz_id", self.clazz_id),
            ("cpi", self.cpi),
            ("enc", self.enc),
        ):
            if not str(value).strip():
                raise WriteError(f"写分参数 {name} 为空")
        if self.questions:
            total = sum(q.score for q in self.questions)
            if total != int(self.score):
                raise WriteError(
                    f"逐题分合计 {total} 与总分 {self.score} 不一致，"
                    "服务端会按逐题分复算，两者必须相等"
                )
            for q in self.questions:
                if not (0 <= q.score <= int(self.full_score)):
                    raise WriteError(f"题目 {q.rid} 的分数 {q.score} 越界")
                if int(q.score) != q.score:
                    raise WriteError(f"题目 {q.rid} 的分数不是整数：{q.score}")


def parse_review_form(html: str, *, work_id: str, answer_id: str,
                      score: int) -> ScoreWriteRequest:
    """从批阅页 HTML 抠出隐藏字段，组装成写分请求。

    解析一律**限定在 ``#form1`` 块内**：真实页面在 form 之外也放了同名隐藏项
    （``id="status"`` 就有一份 value=3 在外面），全页扫会取到错误的那个。

    解析失败一律抛 :class:`WriteError`：漏掉 ``enc`` 这类字段的请求会静默失败，
    比直接报错危险得多。
    """
    text = html or ""
    if "save-review" not in text:
        raise WriteError("页面里没有 save-review 表单，可能不是批阅页或会话已失效")

    block = _form_block(text)
    values: dict[str, str] = {}
    for name, elem_id in _FORM_FIELDS:
        values[name] = _hidden_value(block, elem_id)

    missing = [n for n in ("courseid", "clazzid", "cpi", "enc") if not values.get(n)]
    if missing:
        raise WriteError(f"批阅页缺少必需隐藏字段：{', '.join(missing)}")

    return ScoreWriteRequest(
        work_id=str(work_id),
        answer_id=str(answer_id),
        score=int(score),
        course_id=values["courseid"],
        clazz_id=values["clazzid"],
        cpi=values["cpi"],
        enc=values["enc"],
        upload_time_stamp=values.get("uploadTimeStamp", ""),
        upload_enc=values.get("uploadEnc", ""),
        answer_wqbid=_answer_wqbid(block),
        full_score=int(values.get("fullScore") or 100),
        bbs_id=values.get("bbsid", ""),
        mooc=values.get("mooc", ""),
        first_header=values.get("firstHeader", ""),
        grading=values.get("grading", ""),
        openc=values.get("openc", ""),
        comment=_comment_value(block),
        questions=_questions(block, score=int(score)),
        status_values=(values.get("status", "0"),),
    )


_FORM1_OPEN = re.compile(r"<form\b[^>]*\bid=\"form1\"")
_RID = re.compile(r'\brid="(\d+)"')


def _question_rids(block: str) -> list[str]:
    """按页面顺序取题目记录 id：批阅页每个题目区块的 ``rid`` 属性。"""
    rids: list[str] = []
    for rid in _RID.findall(block):
        if rid not in rids:
            rids.append(rid)
    return rids


def _named_value(html: str, name: str) -> str:
    """按 ``name`` 取控件值（逐题分字段只有 name、没有 id）。"""
    for tag in re.findall(r"<(?:input|textarea)\b[^>]*>", html):
        if f'name="{name}"' not in tag:
            continue
        m = re.search(r'\bvalue="([^"]*)"', tag)
        return m.group(1) if m else ""
    return ""


def _textarea_value(html: str, name: str) -> str:
    """取 ``<textarea name=...>`` 的正文（批语字段在 form 里是空 textarea）。"""
    m = re.search(
        rf'<textarea\b[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</textarea>',
        html, re.S,
    )
    return m.group(1) if m else ""


def _questions(block: str, *, score: int) -> tuple[QuestionScore, ...]:
    """按页面题目区块构造逐题分。

    本作业批阅页只有一个题目记录（整题满分 100），总分全部落在它上面。
    若页面出现多个 rid，无法从总分推出各题分——抛错让调用方显式构造
    ``ScoreWriteRequest(questions=...)``，不猜（猜错会让服务端按逐题分复算出错误成绩）。
    """
    rids = _question_rids(block)
    if not rids:
        raise WriteError("批阅页 #form1 里找不到题目区块的 rid，无法构造逐题分")
    if len(rids) > 1:
        raise WriteError(
            f"批阅页有 {len(rids)} 个题目区块，parse_review_form 无法从总分推出逐题分；"
            "请显式构造 ScoreWriteRequest(questions=...)"
        )
    rid = rids[0]
    return (QuestionScore(
        rid=rid,
        score=int(score),
        per_score=_named_value(block, f"perScore{rid}"),
        q_score=_named_value(block, f"qscore{rid}"),
        answer=_textarea_value(block, f"answer{rid}"),
        record_target=_named_value(block, f"recordTarget{rid}"),
    ),)


def _answer_wqbid(block: str) -> str:
    """提交前 JS 把 ``answerwqbid`` 设成「题目记录 id + 逗号」的字面量。

    真实页面里就是 ``$("#answerwqbid").val("141838940,")``（``141838940`` 是该题区块的
    ``rid``）。照抄这个形状：每个 rid 后跟一个逗号。推导不出来就报错——
    发空值会被服务端静默拒绝，比报错危险得多。
    """
    rids = _question_rids(block)
    if not rids:
        raise WriteError('批阅页 #form1 里找不到题目区块的 rid，无法推导 answerwqbid')
    return "".join(f"{rid}," for rid in rids)


def _form_block(html: str) -> str:
    """截出 ``<form id="form1" …>`` 到它的 ``</form>``，只在这段里找控件。"""
    m = _FORM1_OPEN.search(html)
    if m is None:
        raise WriteError('页面里找不到 id="form1" 的表单，无法解析写分字段')
    end = html.find("</form>", m.end())
    return html[m.start():] if end < 0 else html[m.start():end]


def _hidden_value(html: str, elem_id: str) -> str:
    """取 ``id=<elem_id>`` 那个 input 的 value。"""
    for tag in re.findall(r"<input[^>]*>", html):
        if f'id="{elem_id}"' not in tag:
            continue
        m = re.search(r'value="([^"]*)"', tag)
        return m.group(1) if m else ""
    return ""


_COMMENT = re.compile(r"<textarea\b[^>]*\bname=\"comment\"[^>]*>(.*?)</textarea>", re.S)


def _comment_value(block: str) -> str:
    """作业批语：真实 form 里是 ``<textarea name="comment">``，空的时候也照样提交。"""
    m = _COMMENT.search(block)
    return m.group(1) if m else ""


def build_form_body(request: ScoreWriteRequest) -> dict[str, list[str]]:
    """构造 serialized 表单。

    ``status`` 在真实请求体里只有**一项**（form 内那份 value=0）；
    form 外的 value=3 不会被 serialize。这里仍保留列表形态，
    传输层按 ``urlencode(doseq=True)`` 展开。
    """
    body: dict[str, list[str]] = {
        "courseid": [request.course_id],
        "clazzid": [request.clazz_id],
        "bbsid": [request.bbs_id],
        "mooc": [request.mooc],
        "workId": [request.work_id],
        "workAnswerId": [request.answer_id],
        "enc": [request.enc],
        "cpi": [request.cpi],
        "score": [str(int(request.score))],
        "fullScore": [str(int(request.full_score))],
        "markType": ["0"],
        "back": ["0"],
        "isdisplaytable": ["1"],
        "isRework": ["false"],
        "isWork": ["false"],
        "uploadtype": ["work"],
        "firstHeader": [request.first_header],
        "grading": [request.grading],
        "openc": [request.openc],
        "groupId": ["0"],
        "from": [""],
        "topicid": ["0"],
        "sort": ["0"],
        "order": ["0"],
        "pages": ["1"],
        "size": ["20"],
        "checkHiddenObjectQuestion": ["0"],
        "checkHiddenTitle": ["0"],
        "checkHiddenAnswer": ["0"],
        "checkSubjectAnswerWordNum": ["0"],
        "aiFeedbackDecisions": ["[]"],
    }
    if request.upload_time_stamp:
        body["uploadTimeStamp"] = [request.upload_time_stamp]
    if request.upload_enc:
        body["uploadEnc"] = [request.upload_enc]
    if request.answer_wqbid:
        body["answerwqbid"] = [request.answer_wqbid]
    # 逐题分字段：真实表单里与总分一起提交，服务端按它复算（见题头与 #10）。
    for q in request.questions:
        body[f"perScore{q.rid}"] = [q.per_score]
        body[f"qscore{q.rid}"] = [q.q_score]
        body[f"score{q.rid}"] = [str(int(q.score))]
        body[f"answer{q.rid}"] = [q.answer]
        body[f"recordTarget{q.rid}"] = [q.record_target]
    body["comment"] = [request.comment]
    body["status"] = list(request.status_values)
    return body


def build_url(request: ScoreWriteRequest, *, base: str = "https://mooc2-ans.chaoxing.com") -> str:
    """分数在 query 与 body 两处并存，必须一致。"""
    return (
        f"{base}{SAVE_REVIEW_PATH}"
        f"?score={int(request.score)}&markType=0"
    )


# --------------------------------------------------------------------------- #
# 成败判定
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class WriteOutcome:
    http_status: int
    json_ok: bool
    business_status: bool | None
    message: str = ""
    raw_kind: str = ""

    @property
    def ok(self) -> bool:
        return (
            self.http_status == 200
            and self.json_ok
            and self.business_status is True
        )

    def describe(self) -> str:
        if self.ok:
            return "成功：HTTP 200 且 status=true"
        if self.http_status != 200:
            return f"失败：HTTP {self.http_status}"
        if not self.json_ok:
            return f"失败：响应不是 JSON（{self.raw_kind or '未知类型'}）"
        return f"失败：status={self.business_status!r} msg={self.message!r}"


def classify_response(status_code: int, body_text: str) -> WriteOutcome:
    """按「200 + 可解析 JSON + status is True」判定写分成败。

    HTML 判定单独列出来：会话失效时平台返回 HTTP 200 的登录页，
    这种响应绝不能算成功。
    """
    text = (body_text or "").strip()
    looks_html = text[:200].lower().startswith(("<!doctype", "<html")) or (
        "<html" in text[:500].lower() and not text.startswith("{")
    )
    if looks_html:
        return WriteOutcome(
            http_status=status_code,
            json_ok=False,
            business_status=None,
            raw_kind="html",
            message="响应是 HTML，通常是会话失效跳登录页",
        )
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return WriteOutcome(
            http_status=status_code,
            json_ok=False,
            business_status=None,
            raw_kind="text",
            message=text[:200],
        )
    if not isinstance(data, dict):
        return WriteOutcome(
            http_status=status_code,
            json_ok=False,
            business_status=None,
            raw_kind="json-nonobject",
            message=text[:200],
        )
    status = data.get("status")
    return WriteOutcome(
        http_status=status_code,
        json_ok=True,
        business_status=bool(status) if status is not None else None,
        message=str(data.get("msg") or ""),
        raw_kind="json",
    )


# --------------------------------------------------------------------------- #
# 回读对账
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ReadbackRow:
    student_no: str
    score: float | None
    status: str
    submit_time: str = ""
    review_time: str = ""

    @property
    def reviewed(self) -> bool:
        return self.status in ("已批", "已批阅", "reviewed") or bool(self.review_time)


@dataclass(frozen=True)
class ReconcileResult:
    ok: bool
    reason: str

    def __bool__(self) -> bool:
        return self.ok


_SCORE_HEADER_HINTS = ("其它总得分", "总得分", "总分", "分数")
_STATUS_HEADER_HINTS = ("状态",)
_NO_HEADER_HINTS = ("学号", "学号/工号")
_SUBMIT_TIME_HEADER = "提交时间"
_REVIEW_TIME_HEADER = "批阅时间"


def _warn_degraded_score_column() -> None:
    """降到「分数」列时提醒：该列对未批学生也是 0，不能据此判「已给 0 分」。

    刻意只提示不抛错——表结构变化时仍要能读，但调用方必须知道这个降级。
    """
    import warnings

    warnings.warn(
        "成绩表里没有「其它总得分」列，退回到「分数」列。该列对未批学生也可能为 0，"
        "不能用来区分「已给 0 分」与「尚未批改」，对账必须结合状态列。",
        RuntimeWarning,
        stacklevel=2,
    )


def parse_grade_xlsx(path: Path | str) -> dict[str, ReadbackRow]:
    """读平台导出的成绩表，返回 学号 → 行。

    表头在前 6 行内按文本定位，不写死列号：平台改版时列顺序会变。
    主分数列优先「其它总得分」——实测该列才是真实分数，「分数」列对未批学生恒为 0。
    """
    import openpyxl

    wb = openpyxl.load_workbook(str(path), data_only=True)
    ws = wb.worksheets[0]

    header_row = None
    for r_idx in range(1, min(ws.max_row, 6) + 1):
        cells = [str(c.value or "").strip() for c in ws[r_idx]]
        if any(h in "".join(cells) for h in _NO_HEADER_HINTS):
            header_row = r_idx
            break
    if header_row is None:
        raise WriteError("成绩表里找不到含「学号」的表头行，无法对账")

    # 表头可能跨两行（分组表头 + 子表头）：「其它（满分100）」在上，
    # 「其它总得分」在下。因此学号从主表头行取，分数与状态向下多看两行。
    col_no = None
    for i, cell in enumerate([str(c.value or "").strip() for c in ws[header_row]], 1):
        if any(h in cell for h in _NO_HEADER_HINTS):
            col_no = i
            break
    if col_no is None:
        raise WriteError("成绩表主表头行里找不到学号列")

    col_score = col_status = col_submit = col_review = None
    for r_idx in range(header_row, min(ws.max_row, header_row + 2) + 1):
        for i, cell in enumerate([str(c.value or "").strip() for c in ws[r_idx]], 1):
            if col_score is None and "其它总得分" in cell:
                col_score = i
            if col_status is None and any(h == cell for h in _STATUS_HEADER_HINTS):
                col_status = i
            # 提交/批阅时间同样按表头定位，不写死 row[11]/row[12]：
            # 平台改版插入列后，硬编码会静默把别的数据当时间。
            if col_submit is None and _SUBMIT_TIME_HEADER in cell:
                col_submit = i
            if col_review is None and _REVIEW_TIME_HEADER in cell:
                col_review = i
    if col_status is None:
        for i, cell in enumerate([str(c.value or "").strip() for c in ws[header_row]], 1):
            if any(h in cell for h in _STATUS_HEADER_HINTS):
                col_status = i
                break
    if col_score is None:
        # 退一步：取含「分数」的列。注意该列对未批学生可能是 0 而非空，
        # 因此它只能作辅助，不能单独用来判「已给 0 分」。
        for r_idx in range(header_row, min(ws.max_row, header_row + 2) + 1):
            for i, cell in enumerate(
                [str(c.value or "").strip() for c in ws[r_idx]], 1
            ):
                if col_score is None and any(h in cell for h in _SCORE_HEADER_HINTS):
                    col_score = i
        if col_score is not None:
            _warn_degraded_score_column()
    if col_score is None:
        raise WriteError("成绩表里找不到分数列，无法对账")

    out: dict[str, ReadbackRow] = {}
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        student_no = str(row[col_no - 1] or "").strip()
        if not re.fullmatch(r"\d{6,}", student_no):
            continue
        raw_score = row[col_score - 1]
        score = None if raw_score in (None, "") else float(raw_score)
        status = str(row[col_status - 1] or "").strip() if col_status else ""
        submit_time = str(row[col_submit - 1] or "").strip() if col_submit else ""
        review_time = str(row[col_review - 1] or "").strip() if col_review else ""
        out[student_no] = ReadbackRow(
            student_no=student_no,
            score=score,
            status=status,
            submit_time=submit_time,
            review_time=review_time,
        )
    return out


def reconcile(expected_score: int, row: ReadbackRow | None) -> ReconcileResult:
    """写后回读的单人判定。

    三种失败必须分清，处置不同：缺行（可能写到了别的作业）、状态未完成
    （写没生效）、数值不一致（写错了分）。
    """
    if row is None:
        return ReconcileResult(False, "readback_missing_row")
    if not row.reviewed:
        return ReconcileResult(False, "readback_not_reviewed")
    if row.score is None:
        return ReconcileResult(False, "readback_no_score")
    if abs(float(row.score) - float(expected_score)) > 1e-6:
        return ReconcileResult(False, "readback_score_mismatch")
    return ReconcileResult(True, "readback_ok")


# --------------------------------------------------------------------------- #
# 串行计划与执行
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class WriteItem:
    student_no: str
    answer_id: str
    score: int


@dataclass
class WritePlan:
    work_id: str
    items: list[WriteItem] = field(default_factory=list)
    min_interval_s: float = DEFAULT_MIN_INTERVAL_S

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for item in self.items:
            if item.answer_id in seen:
                raise WriteError(f"同一 answerId 在计划里出现两次：{item.answer_id}")
            seen.add(item.answer_id)
            if not (0 <= item.score <= 100):
                raise WriteError(f"{item.student_no} 的分数 {item.score} 越界")
            if int(item.score) != item.score:
                raise WriteError(f"{item.student_no} 的分数不是整数：{item.score}")


def plan_writes(work_id: str, pairs: Iterable[tuple[str, str, int]],
                *, min_interval_s: float = DEFAULT_MIN_INTERVAL_S) -> WritePlan:
    """``(学号, answerId, 整数分)`` → 串行计划。顺序即写入顺序，不重排。"""
    return WritePlan(
        work_id=work_id,
        items=[WriteItem(*p) for p in pairs],
        min_interval_s=min_interval_s,
    )


Transport = Callable[[ScoreWriteRequest], tuple[int, str]]


@dataclass
class WriteResult:
    student_no: str
    answer_id: str
    score: int
    outcome: WriteOutcome | None = None
    reconcile: ReconcileResult | None = None
    error: str = ""
    # ADR-0002：已确认且版本相同 ⇒ 跳过，不发请求。跳过不是「成功」。
    skipped: bool = False

    @property
    def confirmed(self) -> bool:
        return bool(self.reconcile and self.reconcile.ok)


def execute(plan: WritePlan, *, request_for: Callable[[str, str, int], ScoreWriteRequest],
            transport: Transport | None = None, dry_run: bool = True,
            readback: Callable[[], Mapping[str, ReadbackRow]] | None = None,
            sleep: Callable[[float], None] = time.sleep,
            log: Callable[[str], None] = print,
            max_consecutive_failures: int = DEFAULT_MAX_CONSECUTIVE_FAILURES,
            state: BatchState | None = None,
            ) -> list[WriteResult]:
    """按计划串行执行。

    ``dry_run=True``（默认）时**不调用 transport、不碰状态文件、不发任何请求**，
    只打印将要做什么。``dry_run=False`` 时必须显式提供 ``transport`` 与 ``readback``：
    写完之后一定要回读，没有回读能力的写入调用在本模块里不被接受。

    超时/异常的处理：先回读，一致则记成功；不一致或无法确认则保留异常，不重发。
    这条路径刻意不做自动重试——请求体没有幂等标记，重发可能重复写分。

    注入 ``state`` 后按 ADR-0002 执行：同版本「已确认」或「异常」都跳过（异常交人，
    不自动重试写分），版本变化且旧版已写过即中止、写后落盘结论、会话失效/回读整表
    缺行/状态落盘失败立即中止。整批中止（含连败熔断）统一通过 :class:`BatchAborted`
    抛出（其 ``results`` 带中止前的部分结果及触发项）。
    """
    if not dry_run and transport is None:
        raise WriteError("dry_run=False 必须显式注入 transport")
    if not dry_run and readback is None:
        raise WriteError("dry_run=False 必须显式注入 readback：写完必须回读对账")

    results: list[WriteResult] = []
    consecutive_failures = 0

    def _record(state: BatchState | None, item: WriteItem, version: SubmissionVersion,
                result: WriteResult, status: str) -> None:
        # 状态落盘失败绝不能被当成传输异常吞掉——那会在「没记下结论」的情况下继续。
        # 直接抛，由调用方停批。
        if state is None:
            return
        state.record(
            item.answer_id, version, status=status,
            target_score=item.score if status == CONFIRMED else None,
            note=result.error[:200],
            detail={"reason": result.reconcile.reason} if result.reconcile else {},
        )

    def abort(reason: str, result: WriteResult | None = None) -> None:
        # 触发中止那一份也要进 results：调用方要靠它写异常清单。
        partial = list(results)
        if result is not None and result not in partial:
            partial.append(result)
        log(f"[中止] {reason} 停止整批，剩余作答不写。")
        raise BatchAborted(reason, partial)

    for index, item in enumerate(plan.items):
        if dry_run:
            log(f"[dry-run] 将写 {item.student_no} / {item.answer_id} -> {item.score} 分")
            results.append(WriteResult(item.student_no, item.answer_id, item.score))
            continue

        request = request_for(item.student_no, item.answer_id, item.score)
        request.validate()
        version = SubmissionVersion(request.upload_time_stamp, request.upload_enc)

        # 写前状态门槛：先读后写，任何一步判断含糊都停下来交人，不冒险重发。
        if state is not None:
            existing = state.get(item.answer_id, version)
            if existing is not None and existing.status in (CONFIRMED, EXCEPTION):
                log(f"[跳过] {item.answer_id} 同版本状态 {existing.status}，不重复写分")
                results.append(WriteResult(item.student_no, item.answer_id,
                                           item.score, skipped=True))
                continue
            stored = state.stored(item.answer_id)
            if stored is not None and stored.version != version and stored.status in (
                WRITTEN, CONFIRMED,
            ):
                abort(f"{item.answer_id} 提交版本变化，且旧版本已写过分（状态 {stored.status}）；"
                      "覆盖旧结果需人工决定。")

        result = WriteResult(item.student_no, item.answer_id, item.score)
        try:
            status_code, body = transport(request)  # type: ignore[misc]
            result.outcome = classify_response(status_code, body)
            if not result.outcome.ok:
                # 会话失效是 ADR-0002 的整批不可用判据，不等连败 3 份。
                if result.outcome.raw_kind == "html" and status_code == 200:
                    result.error = result.outcome.describe()
                    _record(state, item, version, result, EXCEPTION)
                    abort("写分响应是 HTML 登录页（会话失效），必须先重新登录。", result)
                # 业务/HTTP 失败不回读，但仍必须守「相邻写请求 ≥5 秒」：
                # 连续失败时若跳过 sleep，下一份会立刻发出，等于变相突发。
                result.error = result.outcome.describe()
                results.append(result)
                _record(state, item, version, result, EXCEPTION)
                consecutive_failures += 1
                if consecutive_failures >= max_consecutive_failures:
                    abort(f"连续 {consecutive_failures} 份写分失败，达到熔断阈值。", result)
                if index < len(plan.items) - 1:
                    sleep(plan.min_interval_s)
                continue
        except BatchAborted:
            raise
        except Exception as exc:  # noqa: BLE001 - 超时/连接中断都走回读分支
            result.error = f"传输异常：{type(exc).__name__}: {exc}"
            # 不直接判失败：可能服务端已提交。下面统一走回读。
        try:
            rows = readback()  # type: ignore[misc]
            if not rows:
                # 整表缺行：导出/作业绑定错了，不能算成单份失败继续写下去。
                abort("回读整表缺行（成绩表为空），导出或作业绑定错误。", result)
            result.reconcile = reconcile(item.score, rows.get(item.student_no))
        except BatchAborted:
            raise
        except Exception as exc:  # noqa: BLE001
            result.error = (result.error + "；" if result.error else "") + \
                f"回读失败：{type(exc).__name__}: {exc}"
        results.append(result)
        _record(state, item, version, result, CONFIRMED if result.confirmed else EXCEPTION)
        consecutive_failures = 0 if result.confirmed else consecutive_failures + 1
        if consecutive_failures >= max_consecutive_failures:
            abort(f"连续 {consecutive_failures} 份写分失败，达到熔断阈值。", result)

        if index < len(plan.items) - 1:
            sleep(plan.min_interval_s)
    return results


def summarise(results: Sequence[WriteResult]) -> dict[str, int]:
    """异常清单口径的计数。成功只认「回读一致」。"""
    return {
        "total": len(results),
        "confirmed": sum(1 for r in results if r.confirmed),
        "skipped": sum(1 for r in results if r.skipped),
        "failed": sum(1 for r in results if not r.confirmed and not r.skipped),
    }
