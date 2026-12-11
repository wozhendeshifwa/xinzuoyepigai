"""只读冒烟验证：名单解析 + 单人作答附件下载。

不打印姓名与学号，只打印聚合计数与 PDF 元数据。运行前需有常驻 ``bsk daemon``
与一个已登录教师账号的浏览器会话。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import browser, config, lms  # noqa: E402


def main() -> int:
    cfg = config.load_config()
    browser.ensure_daemon()
    session = browser.session_start(agent_name="xzp-smoke")
    try:
        api = lms.Lms(cfg, session)
        api.prepare()
        work_id = sys.argv[1]
        rows = api.list_submissions(work_id)
        print(f"名单行数：{len(rows)}")
        print(f"有提交（待批/已批且有 answerId）行数：{sum(1 for r in rows if r.has_submission)}")
        print(f"状态取值：{sorted({r.status for r in rows})}")

        downloadable = None
        for row in rows:
            if not row.has_submission:
                continue
            attachments = api.get_answer_attachment(work_id, row.answer_id)
            if attachments:
                downloadable = (row, attachments[0])
                break
        if not downloadable:
            print("未找到带附件的作答（可能都已批改或结构变化）")
            return 1

        row, att = downloadable
        print(f"附件 objectid 长度：{len(att.objectid)}，文件名后缀：{att.filename[-4:]}")
        meta = api.resolve_download_url(att.objectid)
        print(f"status 接口 pagenum={meta.get('pagenum')} length={meta.get('length')}")

        out = cfg.work_dir / "smoke" / f"{att.objectid}.pdf"
        api.download_pdf(att.objectid, out)
        size = out.stat().st_size
        head = out.read_bytes()[:8]
        print(f"下载落盘：{size} 字节，文件头 {head!r}")
        print(f"校验：字节数与 length 一致={size == int(meta.get('length') or -1)}")
        return 0
    finally:
        try:
            api.close()
        except NameError:
            pass
        browser.session_stop(session.session_id)


if __name__ == "__main__":
    raise SystemExit(main())
