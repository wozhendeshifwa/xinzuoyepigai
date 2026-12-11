"""任务名单与作答附件的解析。

解析函数是**纯函数**（输入 HTML 字符串，输出结构化数据），这样离线单测不需要
浏览器。取数调用在 :class:`Lms` 里，只做只读页面访问。
"""

from __future__ import annotations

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

_ROW_LIST = re.compile(r"<ul([^>]*)>(.*?)</ul>", re.S)
_UL_ID = re.compile(r'(?<![a-zA-Z])id="(\d+)"')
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


class LmsError(RuntimeError):
    """页面结构与预期不符，或取数失败。"""


@dataclass(frozen=True)
class Assignment:
    title: str
    work_id: str
    submitted: int
    total: int
    review_href: str


@dataclass(frozen=True)
class SubmissionRow:
    name: str
    student_no: str
    submit_time: str
    status: str
    answer_id: str
    work_id: str
    submit_ip: str = ""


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

    **未在真实页面上验证**：作业列表页的 HTML 没有落过盘，本函数按课堂页
    可见结构（每个作业一块、含 `review-work` 链接与 Unreview/submitted/
    unsubmitted 计数）写成。单测用的是构造的 HTML。首次真实使用前应先把
    列表页 HTML 落盘核对，否则可能静默返回空列表。
    """
    results: list[Assignment] = []
    # 每个作业是一个含 Review 链接的块。
    for chunk in re.split(r"(?=<li[^>]*class=\"[^\"]*work)", html):
        href = re.search(r'href="([^"]*review-work[^"]*)"', chunk)
        if not href:
            continue
        # HTML 里的查询串常被转义成 &amp;，两种写法都要认。
        wid = re.search(r"[?&](?:amp;)?workId=(\d+)", href.group(1))
        if not wid:
            continue
        title = re.search(r'class="[^"]*title[^"]*"[^>]*>([^<]+)<', chunk)
        counts = re.findall(r"(\d+)\s*(Unreview|submitted|unsubmitted)", chunk)
        submitted = next((int(n) for n, k in counts if k == "submitted"), 0)
        total = submitted + next((int(n) for n, k in counts if k == "unsubmitted"), 0)
        results.append(
            Assignment(
                title=(title.group(1).strip() if title else ""),
                work_id=wid.group(1),
                submitted=submitted,
                total=total,
                review_href=href.group(1),
            )
        )
    return results


def _clean(cell: str) -> str:
    text = _TAG.sub("", cell)
    return re.sub(r"\s+", " ", text).strip()


def parse_mark_list(html: str, work_id: str) -> list[SubmissionRow]:
    """从批阅名单页解析每行学生。

    真实结构（2026-12 实测）::

        <ul class="dataBody_td mark-time-row" id="<answerId>">
          <li class="dataBody_check">…</li>
          <li class="taskBody_name"><div class="py_name">姓名</div></li>
          <li>学号</li><li>提交时间</li><li>IP</li>
          <li>状态</li><li>批阅人</li><li>批阅时间</li><li>分数</li><li>操作</li>
        </ul>

    ``ul`` 的 ``id`` 就是 ``answerId``，比从操作栏的链接里抠更稳。
    """
    rows: list[SubmissionRow] = []
    for attrs, block in _ROW_LIST.findall(html):
        if "mark-time-row" not in attrs:
            continue
        id_m = _UL_ID.search(attrs)
        if not id_m:
            continue
        answer_id = id_m.group(1)
        name_m = _NAME.search(block)
        cells = [_clean(c) for c in _CELL.findall(block)]
        # 第一格是勾选框，去掉空值后依次是姓名/学号/时间/IP/状态。
        non_empty = [c for c in cells if c]
        student_no = next(
            (c for c in non_empty if re.fullmatch(r"\d{6,}", c)), ""
        )
        if not student_no:
            continue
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
            )
        )
    return rows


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

    def list_assignments(self, course_url: str) -> list[Assignment]:
        """从课程作业列表页取作业。``course_url`` 需带课程页的完整参数。"""
        return parse_assignment_list(self._page_html(course_url))

    def list_submissions(self, work_id: str, size: int = 200) -> list[SubmissionRow]:
        url = self.config.mark_list_url.format(work_id=work_id, size=size)
        return parse_mark_list(self._page_html(url), work_id)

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
