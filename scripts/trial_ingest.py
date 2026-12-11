"""只读试运行：取数 + 渲染，产出清单；**不调用模型、不写平台**。

判分需要把学生作答发给外部模型，这一步需要用户明确授权，因此本脚本刻意不包含
模型调用。它只回答一个问题：整批取数与渲染能否稳定跑完。

产出写到 ``work_dir/trial/``（已 gitignore）：每人的 PDF、渲染页、以及一份
``manifest.json``。清单里只放平台定位标识，不放姓名与学号明文。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import browser, config, lms, pdf  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python scripts/trial_ingest.py <workId> [人数，默认 3]")
        return 2
    work_id = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 3

    cfg = config.load_config()
    browser.ensure_daemon()
    session = browser.session_start(agent_name="xzp-trial")
    out_root = cfg.work_dir / "trial" / work_id
    out_root.mkdir(parents=True, exist_ok=True)

    api = lms.Lms(cfg, session)
    records: list[dict] = []
    try:
        api.prepare()
        rows = api.list_submissions(work_id)
        # 先筛「有提交」：有 workAnswerId 且状态为待批/已批；未交的即便有
        # answerId 也不算，进去只会拿到空附件。是否真的可评分，取决于后面
        # 能不能取到可读附件，那一层由 get_answer_attachment 判。
        candidates = [r for r in rows if r.has_submission]
        print(
            f"名单 {len(rows)} 行，有提交 {len(candidates)} 行，"
            f"未交 {sum(1 for r in rows if not r.has_submission)} 行"
        )

        processed = 0
        for row in candidates:
            if processed >= limit:
                break
            started = time.monotonic()
            rec: dict = {
                "answer_id": row.answer_id,
                "work_id": work_id,
                "submit_time": row.submit_time,
                "status": row.status,
            }
            try:
                attachments = api.get_answer_attachment(work_id, row.answer_id)
                if not attachments:
                    rec.update(ok=False, reason="no_attachment")
                    records.append(rec)
                    continue
                att = attachments[0]
                if not att.objectid:
                    rec.update(ok=False, reason="no_objectid")
                    records.append(rec)
                    continue
                pdf_path = out_root / f"{row.answer_id}.pdf"
                api.download_pdf(att.objectid, pdf_path)
                pages = pdf.render_pages(pdf_path, out_root / f"{row.answer_id}_pages")
                rec.update(
                    ok=True,
                    objectid=att.objectid,
                    pdf_bytes=pdf_path.stat().st_size,
                    pages=len(pages),
                )
                processed += 1
            except Exception as exc:  # noqa: BLE001 - 单人失败不拖垮整批
                rec.update(ok=False, reason=type(exc).__name__, detail=str(exc)[:200])
            rec["seconds"] = round(time.monotonic() - started, 1)
            records.append(rec)
            # 串行 + 间隔，避免对平台造成突发压力。
            time.sleep(2)

        manifest = out_root / "manifest.json"
        manifest.write_text(
            json.dumps({"work_id": work_id, "records": records},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        ok = sum(1 for r in records if r.get("ok"))
        print(f"完成 {ok}/{len(records)} 份；清单：{manifest}")
        print("注意：本脚本没有调用模型，也没有写平台。")
        return 0 if ok == len(records) and ok > 0 else 1
    finally:
        try:
            api.close()
        except Exception:
            pass
        browser.session_stop(session.session_id)


if __name__ == "__main__":
    raise SystemExit(main())
