"""单份作答取数：定位附件、下载 PDF、渲染页并形成 manifest 记录。"""

from __future__ import annotations

from pathlib import Path

from . import lms


def ingest_submission(api: lms.Lms, row: lms.SubmissionRow, out_root: Path) -> dict:
    """取一份已提交作答；单份失败写入记录，不影响下一份。

    返回值与 ``manifest.json`` 的 records 条目一致。只包含定位标识和附件元数据，
    不放姓名、学号或作答内容。成功时页面位于 ``<answer_id>_pages/p*.png``。
    """
    rec: dict = {
        "answer_id": row.answer_id,
        "work_id": row.work_id,
        "submit_time": row.submit_time,
        "status": row.status,
    }
    try:
        attachments = api.get_answer_attachment(row.work_id, row.answer_id)
        if not attachments:
            rec.update(ok=False, reason="no_attachment")
            return rec
        att = attachments[0]
        if not att.objectid:
            rec.update(ok=False, reason="no_objectid")
            return rec

        pdf_path = out_root / f"{row.answer_id}.pdf"
        api.download_pdf(att.objectid, pdf_path)
        from . import pdf

        pages = pdf.render_pages(pdf_path, out_root / f"{row.answer_id}_pages")
        rec.update(ok=True, objectid=att.objectid,
                   pdf_bytes=pdf_path.stat().st_size, pages=len(pages))
    except Exception as exc:  # noqa: BLE001 - 单份失败留痕，不拖垮整批
        rec.update(ok=False, reason=type(exc).__name__, detail=str(exc)[:200])
    return rec
