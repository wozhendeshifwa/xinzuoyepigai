"""只读试运行：把 manifest 里的作答判分并出报告。

三段：渲染 → 判分 → 报告。**不写平台**。判分要把作答图发给外部模型，
因此对真实学生作答运行本脚本前，必须已有用户的外发授权；未获授权时用
``--no-grade`` 只渲染并出「未判分」报告。

用法：
    python scripts/trial_grade.py <manifest.json> [--no-grade]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import config, grading, pdf, report  # noqa: E402


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    do_grade = "--no-grade" not in sys.argv
    if not args:
        print(__doc__)
        return 2
    manifest_path = Path(args[0])
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    work_id = data["work_id"]
    out_root = manifest_path.parent

    cfg = None
    if do_grade:
        cfg = config.load_config()
        key_file = Path(r"C:\Users\27263\hw_local_work\api_key.txt")
        if not key_file.exists():
            print("缺少本地 api_key.txt；若只想渲染请加 --no-grade")
            return 2
        cfg = config.Config(**{**cfg.__dict__,
                               "model_api_key": key_file.read_text(encoding="utf-8").strip()})

    items: list[report.GradedItem] = []
    exceptions: list[report.ExceptionEntry] = []

    for rec in data["records"]:
        answer_id = rec.get("answer_id", "")
        if not rec.get("ok"):
            reasons = {"no_attachment": "no_attachment",
                       "no_objectid": "no_objectid"}
            exceptions.append(report.ExceptionEntry(
                answer_id=answer_id, work_id=work_id, stage="ingest",
                reason=reasons.get(rec.get("reason", ""), "attachment_unreadable"),
                detail=rec.get("detail", ""),
            ))
            continue

        pages_dir = out_root / f"{answer_id}_pages"
        page_paths = sorted(pages_dir.glob("p*.png")) if pages_dir.exists() else []
        if not page_paths:
            try:
                page_paths = pdf.render_pages(out_root / f"{answer_id}.pdf", pages_dir)
            except Exception as exc:  # noqa: BLE001
                exceptions.append(report.ExceptionEntry(
                    answer_id, work_id, "render", "attachment_unreadable", str(exc)[:200]))
                continue

        if len(page_paths) > 8:
            exceptions.append(report.ExceptionEntry(
                answer_id, work_id, "render", "possible_missing_page",
                f"页数 {len(page_paths)} 偏多，需人工确认是否包含非作答页"))
            continue

        if not do_grade:
            items.append(report.GradedItem(
                answer_id=answer_id, work_id=work_id, pages=len(page_paths)))
            continue

        try:
            result = grading.grade_pages(cfg, page_paths)
        except Exception as exc:  # noqa: BLE001
            exceptions.append(report.ExceptionEntry(
                answer_id, work_id, "grade", "unparseable_output", str(exc)[:200]))
            continue

        item = report.GradedItem(
            answer_id=answer_id, work_id=work_id, points=result.points,
            raw_total=result.raw_total, final_score=result.final_score,
            confidence=result.confidence, pages=len(page_paths),
        )
        if result.low_confidence:
            exceptions.append(report.ExceptionEntry(
                answer_id, work_id, "grade", "low_confidence",
                ",".join(k for k, v in result.confidence.items() if v == "低")))
            continue
        items.append(item)

    md = report.build_report(items, exceptions, work_id=work_id)
    out = report.write_report(out_root / "report.md", md, items=items,
                              exceptions=exceptions)
    print(f"报告：{out}")
    print(f"判分 {len(items)} 份，异常 {len(exceptions)} 份，"
          f"模式：{'判分' if do_grade else '仅渲染（未判分）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
