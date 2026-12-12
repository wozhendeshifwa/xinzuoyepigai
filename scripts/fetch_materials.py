"""下载某次作业的题目与参考答案 PDF（教师侧材料，不含学生作答）。

评分细则要按题目一条条定，得先有题目和参考答案。这两个附件在每位学生的批阅页
里都有（``filename`` 含「作业」「答案」），所以取任意一份待批作答的页面即可定位。

产出落 ``work_dir/materials/<workId>/``：题目 PDF、答案 PDF、渲染页、以及
``text.txt``（能抽到文本时）。**不落学生作答**，也不打印学生附件名。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import browser, config, lms, pdf  # noqa: E402

_IFRAME = re.compile(r"<iframe[^>]*>")
_OBJECTID = re.compile(r'objectid="([0-9a-f]{32})"')
_FILENAME = re.compile(r'filename="([^"]*)"')


def find_materials(html: str) -> dict[str, tuple[str, str]]:
    """从批阅页 HTML 里找题目/答案附件：返回 {"question": (objectid, name), ...}。"""
    out: dict[str, tuple[str, str]] = {}
    for tag in _IFRAME.findall(html or ""):
        oid = _OBJECTID.search(tag)
        name = _FILENAME.search(tag)
        if not oid or not name:
            continue
        filename = name.group(1)
        if "答案" in filename and "answer" not in out:
            out["answer"] = (oid.group(1), filename)
        elif "作业" in filename and "answer" not in filename and "question" not in out:
            out["question"] = (oid.group(1), filename)
    return out


def _pdf_text(path: Path) -> str:
    """抽 PDF 文本；抽不到（扫描件）就返回空串，由渲染页兜底。"""
    import pymupdf

    with pymupdf.open(str(path)) as doc:
        return "\n".join(page.get_text() for page in doc)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python scripts/fetch_materials.py <workId>")
        return 2
    work_id = sys.argv[1]
    cfg = config.load_config()
    dest = cfg.work_dir / "materials" / work_id
    dest.mkdir(parents=True, exist_ok=True)

    browser.ensure_daemon()
    session = browser.session_start(agent_name="xzp-materials")
    api = lms.Lms(cfg, session)
    try:
        api.prepare()
        rows = [r for r in api.list_submissions(work_id) if r.has_submission]
        if not rows:
            print("这次作业没有待批提交，取不到批阅页。")
            return 1
        html = api._page_html(cfg.review_work_url.format(
            work_id=work_id, answer_id=rows[0].answer_id))
        found = find_materials(html)
        if "question" not in found:
            print("批阅页里没找到题目附件，页面结构可能变了。")
            return 1
        for key, (objectid, name) in found.items():
            suffix = Path(name).suffix or ".pdf"
            path = dest / f"{key}{suffix}"
            api.download_pdf(objectid, path)
            print(f"{key}: {path.name} {path.stat().st_size} 字节")
            if suffix.lower() == ".pdf":
                pages = pdf.render_pages(path, dest / f"{key}_pages")
                text = _pdf_text(path)
                if text.strip():
                    (dest / f"{key}.txt").write_text(text, encoding="utf-8")
                print(f"  渲染 {len(pages)} 页；文本 {len(text)} 字")
        return 0
    finally:
        try:
            api.close()
        except Exception:
            pass
        browser.session_stop(session.session_id)


if __name__ == "__main__":
    raise SystemExit(main())
