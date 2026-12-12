"""任务名单与作答附件的解析。

解析函数是**纯函数**（输入 HTML 字符串，输出结构化数据），这样离线单测不需要
浏览器。取数调用在 :class:`Lms` 里，只做只读页面访问。
"""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import browser
from .config import Config

MOOC1 = "https://mooc1.chaoxing.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)

# 只在作答区 dd.stuAnswerWords ... </dl> 之间找附件 objectid。
# 页面下方「Correct answer」也有 iframe，用全文正则会把参考答案误判成学生作答。
_STU_ANSWER_BLOCK = re.compile(
    r'<dd[^>]*class="[^"]*stuAnswerWords[^"]*"[^>]*>(.*?)</dd>', re.S
)
_OBJECTID = re.compile(r'objectid="([0-9a-f]{32})"')
_FILENAME = re.compile(r'filename="([^"]+)"')
_ASSIGNMENT_ID = re.compile(r"[?&]id=(\d+)")

# 作业列表页：每个作业是一个 <li id="work<dbId>"> 块（真实页面结构，2026-12）。
_WORK_BLOCK_SPLIT = re.compile(r'(?=<li[^>]*\bid="work\d+")')
_WORK_LI_ID = re.compile(r'<li[^>]*\bid="work(\d+)"')
_WORK_TITLE = re.compile(
    r'<h2[^>]*class="[^"]*list_li_tit[^"]*"[^>]*>(.*?)</h2>', re.S
)
_VIEW_WORK = re.compile(
    r"viewWork\(\s*(['\"])(.*?)\1\s*,\s*(['\"])(.*?)\3\s*,\s*(['\"])(.*?)\5\s*\)", re.S
)
_LINK_TAG = re.compile(r"<a\b[^>]*>", re.I)
_TAG_HREF = re.compile(r'href="([^"]+)"', re.I)
_TAG_CLASS = re.compile(r'class="([^"]*)"', re.I)
# 计数徽章：数字紧跟标签边界，标签后面紧跟闭合标签（或块结束）。
# 不能只写 ``(\d+)\s*(submitted)``：正文里的“100 submitted items”也会被吃进来。
#   <em class="fs28" style="margin-right:5px">18</em>Unreview
#   <span>18 submitted</span>
_WORK_COUNT = re.compile(
    r">\s*(\d+)\s*(?:</[a-zA-Z0-9]+>\s*)?(unsubmitted|Unreview|submitted)\s*(?:<|$)",
    re.I,
)

_ROW_LIST = re.compile(r"<ul([^>]*)>(.*?)</ul>", re.S)
_UL_ID = re.compile(r'(?<![a-zA-Z])id="(\d+)"')
_ANSWER_HREF = re.compile(r'data="([^"]*review-work[^"]*)"')
_NAME = re.compile(r'<div[^>]*class="[^"]*py_name[^"]*"[^>]*>(.*?)</div>', re.S)
_CELL = re.compile(r"<li[^>]*>(.*?)</li>", re.S)
_TAG = re.compile(r"<[^>]+>")
_ANSWER_ID = re.compile(r"workAnswerId=(\d+)")
# 名单状态列在页面上是英文（To be reviewed / ...），也接受旧版中文。
_STATUS_WORDS = {
    "to be reviewed": "待批",
    "reviewed": "已批",
    "to be submitted": "未交",
    "unsubmitted": "未交",
    "待批": "待批",
    "已批": "已批",
    "未交": "未交",
    "已交": "已交",
}
# 「有提交」的状态：其余（未交/空）都不算。待批与已批都有作答，已批只是批过了。
_SUBMITTED_STATUSES = frozenset({"待批", "已批", "已交"})


class LmsError(RuntimeError):
    """页面结构与预期不符，或取数失败。"""


@dataclass(frozen=True)
class Assignment:
    """课程作业列表页里的一个作业。

    ``work_id`` 来自 ``viewWork(enc, workId, clazzid)`` 的第二个参数；
    ``db_id`` 是作业数据库 id（``<li id="work<dbId>">`` 与 ``mark`` 入口的
    ``id`` 参数），两者不是一回事，不能互相顶替。
    """

    title: str
    work_id: str
    submitted: int = 0
    unreviewed: int = 0
    unsubmitted: int = 0
    mark_href: str = ""
    db_id: str = ""

    @property
    def total(self) -> int:
        """名单总人数 = 已交 + 未交。页面上两个计数分开给，这里不重复存。"""
        return self.submitted + self.unsubmitted


@dataclass(frozen=True)
class SubmissionRow:
    name: str
    student_no: str
    submit_time: str
    status: str
    answer_id: str
    work_id: str
    submit_ip: str = ""
    # 操作栏里进入作答页的链接。行内还有 onclick="rebackOne(...)" 的「打回」链接，
    # 那个不是交付入口，不能混进来。
    answer_href: str = ""

    @property
    def has_submission(self) -> bool:
        """是否有提交：有 ``workAnswerId`` 且状态为待批/已批（``未交`` 不算）。

        这只判「提交存在」；能不能判分还要看附件能不能取到、能不能读
        （见 :func:`parse_answer_block` 与 ``Lms.get_answer_attachment``）。
        """
        return bool(self.answer_id) and self.status in _SUBMITTED_STATUSES


@dataclass(frozen=True)
class Attachment:
    objectid: str
    filename: str
    answer_id: str = ""
    work_id: str = ""


# --------------------------------------------------------------------------- #
# 纯解析函数
# --------------------------------------------------------------------------- #

def parse_answer_block(html: str) -> list[Attachment]:
    """从单人作答页 HTML 里取作答附件。

    只认 ``dd.stuAnswerWords`` 内部；没有就返回空列表（= 未真交或只点提交）。
    """
    out: list[Attachment] = []
    for block in _STU_ANSWER_BLOCK.findall(html):
        for tag in re.findall(r"<iframe[^>]*>", block):
            oid = _OBJECTID.search(tag)
            if not oid:
                continue
            name = _FILENAME.search(tag)
            out.append(
                Attachment(
                    objectid=oid.group(1),
                    filename=name.group(1) if name else "",
                )
            )
    return out


def parse_assignment_list(html: str) -> list[Assignment]:
    """从课程作业列表页解析每次作业。

    真实结构（2026-12 落盘核对，夹具 ``tests/fixtures/assignment_list.html``）::

        <li id="work600000006">
          <h2 class="list_li_tit"
              onclick="viewWork('<enc>','44444444','200000002')">第5章第2次作业</h2>
          <p class="piyuePcon">
            <span><em class="fs28">18</em>Unreview</span>
            <span>18 submitted</span>
            <span>80 unsubmitted</span>
          </p>
          <a class="piyueBtn" href="/mooc2-ans/work/mark?...&id=600000006...">Review</a>
        </li>

    ``workId`` 只认 ``viewWork`` 的第二个参数；``mark`` 入口的 ``id`` 是作业
    数据库 id（``<li id="work<dbId>">`` 里那个），两者不可互换。

    **不再支持旧构造结构**：真实页面里 ``review-work`` 出现 0 次，按它写的
    旧分块逻辑对真实页面返回 0 条（静默失败）。现在 ``review-work`` 链接一律
    忽略，旧结构返回空列表——调用方据此报错，而不是以为「没有作业」。

    缺标题的块跳过；缺计数的块保留，计数记 0（作业本身是存在的）。
    """
    results: list[Assignment] = []
    for chunk in _WORK_BLOCK_SPLIT.split(html):
        li_id = _WORK_LI_ID.search(chunk)
        if not li_id:
            continue
        title_m = _WORK_TITLE.search(chunk)
        if not title_m:
            continue
        title = _clean(title_m.group(1))
        db_id = li_id.group(1)

        view = _view_work_args(chunk)
        work_id = view[1] if view else ""
        if not work_id:
            # 没有 workId 就无法用 config.review_work_url / mark_list_url 取
            # 名单与作答，这个块留着只会让调用方以为能取到。跳过而不是抛，
            # 让其它块照常解析。
            continue

        counts = {
            kind.lower(): int(num)
            for num, kind in _WORK_COUNT.findall(chunk)
        }
        href = _mark_href(chunk)
        results.append(
            Assignment(
                title=title,
                work_id=work_id,
                submitted=counts.get("submitted", 0),
                unreviewed=counts.get("unreview", 0),
                unsubmitted=counts.get("unsubmitted", 0),
                mark_href=href,
                db_id=db_id,
            )
        )
    return results


def _view_work_args(chunk: str) -> tuple[str, str, str] | None:
    """取 ``viewWork(enc, workId, clazzid)`` 的三个参数。

    属性用双引号包时，内层引号可能写成 ``"``（非法但浏览器能容错）或
    ``&quot;``。先把实体还原成普通引号再匹配，省掉为每种组合写一遍正则。
    """
    m = _VIEW_WORK.search(html_lib.unescape(chunk))
    if not m:
        return None
    return m.group(2).strip(), m.group(4).strip(), m.group(6).strip()


def _mark_href(chunk: str) -> str:
    """块内 ``piyueBtn``（批阅按钮）的 href，HTML 实体已还原。"""
    for tag in _LINK_TAG.findall(chunk):
        classes = _TAG_CLASS.search(tag)
        if not classes or "piyueBtn" not in classes.group(1).split():
            continue
        href = _TAG_HREF.search(tag)
        if href:
            return html_lib.unescape(href.group(1))
    return ""


def _clean(cell: str) -> str:
    text = _TAG.sub("", cell)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def parse_mark_list(html: str, work_id: str) -> list[SubmissionRow]:
    """从批阅名单页解析每行学生。

    真实结构（2026-12 实测，夹具 ``tests/fixtures/mark_list_row.html``）::

        <ul class="dataBody_td mark-time-row" id="<answerId>">
          <li class="dataBody_check">…</li>
          <li class="taskBody_name"><div class="py_name">姓名</div></li>
          <li>学号</li><li>提交时间</li><li>IP</li>
          <li>状态</li><li>批阅人</li><li>批阅时间</li><li>分数</li>
          <li><p class="caozuo">
            <a onclick="toMarkWork(this)" data="…review-work?…workAnswerId=…">Review</a>
            <a onclick="rebackOne(33333333);">return</a>
          </p></li>
        </ul>

    ``ul`` 的 ``id`` 就是 ``answerId``，比从操作栏的链接里抠更稳。操作栏另有
    ``rebackOne()`` 的「打回」链接，指向 ``javascript:;``；这里只认 ``data`` 里带
    ``review-work`` 的那条，不会把打回误当成交付入口。

    行缺学号时跳过（拿不到人，留着也没用）；缺 ``answerId`` 的行仍返回，
    ``answer_id`` 为空，:attr:`SubmissionRow.has_submission` 因而为假。
    """
    rows: list[SubmissionRow] = []
    for attrs, block in _ROW_LIST.findall(html):
        if "mark-time-row" not in attrs:
            continue
        cells = [_clean(c) for c in _CELL.findall(block)]
        non_empty = [c for c in cells if c]
        student_no = next(
            (c for c in non_empty if re.fullmatch(r"\d{6,}", c)), ""
        )
        if not student_no:
            continue

        id_m = _UL_ID.search(attrs)
        answer_href = ""
        href_m = _ANSWER_HREF.search(block)
        if href_m:
            answer_href = html_lib.unescape(href_m.group(1))
        answer_id = id_m.group(1) if id_m else ""
        if not answer_id and answer_href:
            ans_m = _ANSWER_ID.search(answer_href)
            answer_id = ans_m.group(1) if ans_m else ""

        name_m = _NAME.search(block)
        name = _clean(name_m.group(1)) if name_m else ""
        if not name:
            idx = non_empty.index(student_no)
            name = non_empty[idx - 1] if idx > 0 else ""

        submit_time = ""
        ip = ""
        idx = non_empty.index(student_no)
        tail = non_empty[idx + 1:]
        if tail:
            submit_time = tail[0]
        if len(tail) > 1:
            ip = tail[1]
        status = ""
        for cell in tail:
            mapped = _STATUS_WORDS.get(cell.strip().lower())
            if mapped:
                status = mapped
                break
        rows.append(
            SubmissionRow(
                name=name,
                student_no=student_no,
                submit_time=submit_time,
                status=status,
                answer_id=answer_id,
                work_id=work_id,
                submit_ip=ip,
                answer_href=answer_href,
            )
        )
    return rows


@dataclass(frozen=True)
class ReviewPageState:
    """批阅页在服务端渲染出来的当场状态（只读解析，不含姓名学号）。

    写分链路的用处有两处：写前判断这份是否已经批过、提交版本是否变了；写后
    重新载入同一页，用 ``status`` 与 ``question_score`` 做回读对账。
    """

    status: str = ""            # 待批=3 左右，已批=4；空表示没解析到
    question_score: str = ""    # 逐题分输入框的 value（未批为空串）
    total_score: str = ""       # 总分输入框 tmpscore 的 value
    mark_type: str = ""         # 0=按逐题分累加，1=总分被直接覆盖
    question_rid: str = ""
    upload_time_stamp: str = ""
    upload_enc: str = ""


def parse_review_state(html: str) -> ReviewPageState:
    """从批阅页 HTML 解析当场状态。

    只认静态属性，不执行页面脚本：写分与回读必须看到「服务端返回了什么」，
    而不是「页面 JS 算出了什么」。
    """
    text = html or ""
    if "save-review" not in text:
        raise LmsError("页面里没有 save-review 表单，可能不是批阅页或会话已失效")
    score_tag = re.search(r'<input[^>]*class="[^"]*questionScore[^"]*"[^>]*>', text)
    rid = ""
    score = ""
    if score_tag:
        tag = score_tag.group(0)
        rid_m = re.search(r'\brid="(\d+)"', tag)
        rid = rid_m.group(1) if rid_m else ""
        value_m = re.search(r'\bvalue="([^"]*)"', tag)
        score = value_m.group(1) if value_m else ""
    return ReviewPageState(
        status=_hidden_input_value(text, "status"),
        question_score=score,
        total_score=_hidden_input_value(text, "tmpscore"),
        mark_type=_hidden_input_value(text, "markType"),
        question_rid=rid,
        upload_time_stamp=_hidden_input_value(text, "uploadTimeStamp"),
        upload_enc=_hidden_input_value(text, "uploadEnc"),
    )


def _hidden_input_value(html: str, elem_id: str) -> str:
    """取 ``id=<elem_id>`` 的 input 的 value 属性；找不到返回空串。"""
    m = re.search(rf'<input[^>]*\bid="{re.escape(elem_id)}"[^>]*>', html)
    if not m:
        return ""
    value_m = re.search(r'\bvalue="([^"]*)"', m.group(0))
    return value_m.group(1) if value_m else ""


_COUNTS = re.compile(r"(\d+)\s*Unreview", re.I)
_SUBMITTED = re.compile(r"(\d+)\s*submitted", re.I)
_UNSUBMITTED = re.compile(r"(\d+)\s*unsubmitted", re.I)


def _counts_from_text(title: str, item_texts: list[str]) -> tuple[int, int, int]:
    """从列表项文字里取 (已交, 待批, 未交)。

    找到含该标题的列表项再取数：作业之间的计数挨着，不能只取页面第一组。
    """
    for text in item_texts:
        if title and title in text:
            unreviewed = _COUNTS.search(text)
            submitted = _SUBMITTED.search(text)
            unsubmitted = _UNSUBMITTED.search(text)
            return (int(submitted.group(1)) if submitted else 0,
                    int(unreviewed.group(1)) if unreviewed else 0,
                    int(unsubmitted.group(1)) if unsubmitted else 0)
    return (0, 0, 0)


def parse_status_json(payload: str) -> dict[str, Any]:
    """解析 ``ananas/status`` 的返回。"""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise LmsError("ananas/status 返回的不是对象")
    if data.get("status") != "success":
        raise LmsError(f"ananas/status 返回 status={data.get('status')!r}")
    if not data.get("download"):
        raise LmsError("ananas/status 没有 download 地址")
    return data


# --------------------------------------------------------------------------- #
# 取数：只读页面访问
# --------------------------------------------------------------------------- #

class Lms:
    """学习通读取层。所有方法只读；不提供任何提交/写分入口。"""

    def __init__(self, config: Config, session: browser.Session):
        self.config = config
        self.session = session

    def prepare(self, url: str = f"{MOOC1}/") -> None:
        """让 Agent 窗口里有一个停在学习通域内的标签页。

        新建会话的标签页是 ``about:``，这种页面无法在页面上下文里 ``fetch``，
        必须先载入一次学习通页面。用 ``tab create --url`` 而不是 ``navigate``：
        学习通页头有轮播，严格观测量会在导航前失效。
        """
        self._tab_id = browser.open_tab(self.session, url)

    def close(self) -> None:
        tab_id = getattr(self, "_tab_id", None)
        if tab_id:
            browser.close_tab(self.session, tab_id)
            self._tab_id = None

    # -- 页面读取 ---------------------------------------------------------- #

    def _page_html(self, url: str) -> str:
        """载入页面并取渲染后的 HTML。

        不能页面内 ``fetch``：``mooc1`` 与 ``mooc2-ans`` 是不同子域，会被 CORS 拦成
        ``TypeError: Failed to fetch``；也不能用本地进程直连，未带登录态会被重定向到登录页。
        只能让浏览器标签页自己载入，再落 HTML。
        """
        html = browser.read_page_html(self.session, url)
        if "<html" not in html.lower():
            raise LmsError(f"取页面失败，返回内容不是 HTML：{url[:80]}")
        if "用户登录" in html[:4000] and "passport" in html:
            raise LmsError("会话已失效：页面被重定向到学习通登录页，请重新登录教师账号。")
        return html

    def list_assignments(self) -> list[Assignment]:
        """从课程作业列表页取作业。

        地址由 :attr:`Config.work_list_url` 按 courseid/clazzid/cpi 拼装，
        调用方不用再记 URL 参数。空列表通常意味着页面结构变了，别当成「没作业」。
        """
        return parse_assignment_list(self._page_html(self.config.work_list_url))

    def list_submissions(self, work_id: str, size: int = 200) -> list[SubmissionRow]:
        url = self.config.mark_list_url.format(work_id=work_id, size=size)
        return parse_mark_list(self._page_html(url), work_id)

    def list_assignments_dom(self) -> list[Assignment]:
        """用 DOM 读取作业列表（真实页面由脚本渲染，静态 HTML 里没有列表）。

        作业的 ``workId`` 只出现在标题的 ``onclick="viewWork(enc, workId, clazzid)"``
        里；计数在同一个 ``li`` 的可见文字里。两样都按位置对齐，标题做键。
        """
        tab = browser.open_tab(self.session, self.config.work_list_url)
        try:
            if not browser.wait_element(self.session, tab, '[onclick*="viewWork"]',
                                        timeout_ms=25000):
                raise LmsError("作业列表没有渲染出任何作业（可能会话失效或页面改版）")
            titles = browser.read_values(
                self.session, tab, '[onclick*="viewWork"]',
                [{"key": "onclick", "read": "attribute", "attribute": "onclick"},
                 {"key": "text", "read": "text"}])
            items = browser.read_values(self.session, tab, "li",
                                        [{"key": "text", "read": "text"}])
        finally:
            browser.close_tab(self.session, tab)

        rows: list[Assignment] = []
        for entry in titles:
            onclick = (entry.get("values") or {}).get("onclick") or ""
            title = _clean((entry.get("values") or {}).get("text") or "")
            args = re.findall(r"'([^']*)'", onclick)
            if len(args) < 2 or not title:
                continue
            work_id = args[1]
            counts = _counts_from_text(title, [e.get("values", {}).get("text", "")
                                               for e in items])
            rows.append(Assignment(
                title=title, work_id=work_id,
                submitted=counts[0], unreviewed=counts[1], unsubmitted=counts[2],
                mark_href="", db_id=""))
        return rows

    def get_answer_attachment(self, work_id: str, answer_id: str) -> list[Attachment]:
        url = self.config.review_work_url.format(work_id=work_id, answer_id=answer_id)
        return parse_answer_block(self._page_html(url))

    # -- 下载 -------------------------------------------------------------- #

    def resolve_download_url(self, objectid: str) -> dict[str, Any]:
        """问状态接口拿临时签名地址。

        这个接口**不需要登录态**（旧项目的 cookie 客户端也只是顺带带上），
        因此由本地进程带浏览器 UA 与 Referer 直接请求，比让浏览器跳一次更快，
        也避开跨子域 CORS。
        """
        import urllib.request

        url = f"{MOOC1}/ananas/status/{objectid}"
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Referer": f"{MOOC1}/"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status != 200:
                raise LmsError(f"附件状态接口 HTTP {resp.status}")
            payload = resp.read().decode("utf-8", "ignore")
        return parse_status_json(payload)

    def download_pdf(self, objectid: str, out_path: Path) -> Path:
        """本地带 UA + Referer 下载，并校验 HTTP 200、字节数、``%PDF-`` 头。

        必须由本地进程发起：页面内 fetch cldisk 会被跨域/混合内容拦截，
        而 ``ananas/status`` 直接无 UA/Referer 打开会得到 403 页。
        """
        import urllib.request

        meta = self.resolve_download_url(objectid)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(
            meta["download"],
            headers={"User-Agent": USER_AGENT, "Referer": f"{MOOC1}/"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status != 200:
                raise LmsError(f"附件下载 HTTP {resp.status}")
            raw = resp.read()

        expected = meta.get("length")
        if expected and len(raw) != int(expected):
            raise LmsError(f"附件字节数不符：期望 {expected}，实得 {len(raw)}")
        if not raw.startswith(b"%PDF-"):
            raise LmsError(f"附件不是 PDF，前 8 字节：{raw[:8].hex()}")
        out_path.write_bytes(raw)
        return out_path
