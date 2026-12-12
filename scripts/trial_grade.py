"""只读试运行：把 manifest 里的作答判分并出报告。

三段：渲染 → 判分 → 报告。**不写平台**。判分要把作答图发给外部模型，
因此对真实学生作答运行本脚本前，必须已有用户的外发授权；未获授权时用
``--no-grade`` 只渲染并出「未判分」报告。

每份作答**默认判 2 次**并按最终分聚合（ADR-0007）；点级翻转只留痕不拦写分
（见 ``docs/research/vision-experiment-2026-12-11.md`` §2.2），所以两轮
逐点一致、且无低把握时才标 ``auto_writable=True``。``--runs 1`` 只判一次，
报告会明确标注「单次判分，不构成稳定性证据」。

用法：
    python scripts/trial_grade.py <manifest.json> [--no-grade] [--runs N]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import config, grading, pdf, report, rubric  # noqa: E402

DEFAULT_RUNS = report.MIN_STABILITY_RUNS


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。返回的 ``runs`` 是每份作答的重复判分次数。"""
    parser = argparse.ArgumentParser(
        prog="trial_grade.py",
        description="只读试运行：渲染、多次重复判分、出报告与异常清单。不写平台。",
    )
    parser.add_argument("manifest", help="trial_ingest.py 产出的 manifest.json")
    parser.add_argument("--no-grade", action="store_true",
                        help="只渲染，不调用模型（未获外发授权时用）")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS,
                        help=f"每份重复判分次数，默认 {DEFAULT_RUNS}；"
                             f"少于 {report.MIN_STABILITY_RUNS} 次不构成稳定性证据")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行；``--runs`` 必须 ≥ 1。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error(f"--runs 必须 ≥ 1，收到 {args.runs}")
    return args


def _grade_detail(outcome: grading.RepeatedGradeResult) -> str:
    """异常清单的细节：一次给全所有原因与分歧点。"""
    parts = [f"原因：{','.join(outcome.reasons)}"]
    if outcome.disagreements:
        parts.append(f"分歧点：{','.join(outcome.disagreements)}")
    if outcome.failures:
        parts.append("失败轮次：" + "; ".join(
            f"r{f.run}#{f.attempt} {f.kind}" for f in outcome.failures))
    raw = "/".join(f"{run.raw_total:g}" for run in outcome.runs)
    if raw:
        parts.append(f"各轮原始分：{raw}")
    return "；".join(parts)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    manifest_path = Path(args.manifest)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    work_id = data["work_id"]
    out_root = manifest_path.parent
    runs = args.runs

    cfg = None
    if not args.no_grade:
        cfg = config.load_config()
        if not cfg.egress_allowlist:
            print("未配置 egress_allowlist：默认拒绝把作答图发给外部模型。")
            print("若只想渲染请加 --no-grade；确需外发时在 config.local.json 里"
                  "显式写出允许的目录（见 ADR-0006）。")
            return 2
        if not cfg.model_api_key:
            key_path = os.environ.get("XZP_API_KEY_FILE", "")
            if not key_path:
                print("缺少模型凭据：在 config.local.json 填 model_api_key，"
                      "或设 XZP_API_KEY_FILE 指向本地密钥文件。")
                return 2
            key_file = Path(key_path)
            if not key_file.exists():
                print(f"XZP_API_KEY_FILE 指向的文件不存在：{key_file}")
                return 2
            cfg = dataclasses.replace(
                cfg, model_api_key=key_file.read_text(encoding="utf-8").strip())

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

        if args.no_grade:
            items.append(report.GradedItem(
                answer_id=answer_id, work_id=work_id, pages=len(page_paths)))
            continue

        try:
            grading.ensure_egress_allowed(cfg, page_paths)
        except grading.GradingError as exc:
            print(f"外发白名单拒绝，整轮停止：{exc}")
            return 2
        scope = rubric.load(work_id)
        outcome = grading.grade_repeated(cfg, page_paths, runs=runs, rb=scope)
        representative = outcome.representative
        if representative is None:
            exceptions.append(report.ExceptionEntry(
                answer_id, work_id, "grade", "unparseable_output",
                _grade_detail(outcome)[:200]))
            continue

        item = report.GradedItem(
            answer_id=answer_id, work_id=work_id, points=representative.points,
            raw_total=representative.raw_total,
            final_score=outcome.final_score,
            confidence=representative.confidence, pages=len(page_paths),
            auto_writable=outcome.auto_writable,
            reasons=list(outcome.reasons),
            disagreements=list(outcome.disagreements),
            run_points=[dict(run.points) for run in outcome.runs],
        )
        # 「只判了一次」是对整批的提醒，不是某位学生要人去平台处理的问题：
        # 它留在报告的逐份结果与顶部标注里，不进异常清单。
        blocking = [r for r in outcome.reasons if r != "insufficient_runs"]
        if blocking:
            exceptions.append(report.ExceptionEntry(
                answer_id, work_id, "grade", blocking[0],
                _grade_detail(outcome)[:200]))
            continue
        items.append(item)

    md = report.build_report(items, exceptions, work_id=work_id, runs=runs)
    out = report.write_report(out_root / "report.md", md, items=items,
                              exceptions=exceptions, runs=runs)
    writable = sum(1 for item in items if item.auto_writable)
    print(f"报告：{out}")
    print(f"判分 {len(items)} 份，可自动写分 {writable} 份，异常 {len(exceptions)} 份，"
          f"每份 {runs} 次，模式：{'判分' if not args.no_grade else '仅渲染（未判分）'}")
    if runs < report.MIN_STABILITY_RUNS:
        print("注意：单次判分，不构成稳定性证据；结果只能当参考。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
