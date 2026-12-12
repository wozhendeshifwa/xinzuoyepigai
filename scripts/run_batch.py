"""整批入口：取数 → 判分 → 报告，可中断续跑。

这是 ADR-0004 说的「人打开机器、确认登录 → 一键跑完整批」的入口，**只做只读
阶段**（取数、渲染、判分、出报告），不向平台写任何分。写分要另走授权门槛与
回读对账（ADR-0005）。

与 ``trial_ingest.py`` / ``trial_grade.py`` 的差别只有一个：**每判完一份就落盘**。
判分一次作业要几十分钟到几小时，进程中途被杀时不能把已花的模型调用全部丢掉。
落盘位置 ``work_dir/trial/<workId>/grades/<answerId>.json``；重跑时命中缓存即跳过，
``--force`` 才重判。

外发闸门照旧：未配置 ``egress_allowlist`` 时一份都不发（ADR-0006），本脚本不绕过。

用法：
    python scripts/run_batch.py <workId> [--limit N] [--runs 3] [--reingest]
                                        [--force] [--no-grade]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import browser, config, grading, lms, pdf, report, rubric  # noqa: E402

DEFAULT_RUNS = report.MIN_STABILITY_RUNS

# 取数时每人之间停一下，避免对平台造成突发压力（与 trial_ingest 一致）。
INGEST_GAP_S = 2.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_batch.py",
        description="整批只读流水线：取数、判分、出报告；每份判完即落盘，可续跑。",
    )
    parser.add_argument("work_id", help="平台作业 id")
    parser.add_argument("--limit", type=int, default=0,
                        help="只处理前 N 份（0 = 全部）")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS,
                        help=f"每份重复判分次数，默认 {DEFAULT_RUNS}")
    parser.add_argument("--reingest", action="store_true",
                        help="忽略已有 manifest，重新取数")
    parser.add_argument("--force", action="store_true",
                        help="忽略已落盘的判分缓存，重新判分")
    parser.add_argument("--no-grade", action="store_true",
                        help="只取数与渲染，不调用模型")
    parser.add_argument("--consistency", choices=grading.CONSISTENCY_POLICIES,
                        default="two_round_avg",
                        help="写分门槛：two_round_avg=两轮取平均/以权威模型为准（默认），unanimous=逐点全一致，majority=2/3 多数")
    parser.add_argument("--only", action="append", default=[],
                        help="只处理指定 answerId（可重复），用于补判某一份")
    parser.add_argument("--redecide", action="store_true",
                        help="不调模型，只按现有缓存重算结论（判分口径变了时用）")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error(f"--runs 必须 ≥ 1，收到 {args.runs}")
    if args.limit < 0:
        parser.error(f"--limit 不能为负，收到 {args.limit}")
    return args


# --------------------------------------------------------------------------- #
# 取数
# --------------------------------------------------------------------------- #

def ingest(cfg: config.Config, work_id: str, limit: int) -> list[dict]:
    """取名单 → 逐份下载 PDF 与渲染页。返回 manifest 记录列表。

    只处理「有提交」的行；单人失败只记一条失败记录，不拖垮整批。
    """
    browser.ensure_daemon()
    session = browser.session_start(agent_name="xzp-batch")
    out_root = cfg.work_dir / "trial" / work_id
    out_root.mkdir(parents=True, exist_ok=True)
    api = lms.Lms(cfg, session)
    records: list[dict] = []
    try:
        api.prepare()
        rows = api.list_submissions(work_id)
        candidates = [r for r in rows if r.has_submission]
        if limit:
            candidates = candidates[:limit]
        print(f"名单 {len(rows)} 行，待处理 {len(candidates)} 行", flush=True)

        for index, row in enumerate(candidates, 1):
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
                    print(f"[{index}/{len(candidates)}] {row.answer_id} 无附件", flush=True)
                    continue
                att = attachments[0]
                if not att.objectid:
                    rec.update(ok=False, reason="no_objectid")
                    records.append(rec)
                    continue
                pdf_path = out_root / f"{row.answer_id}.pdf"
                api.download_pdf(att.objectid, pdf_path)
                pages = pdf.render_pages(pdf_path, out_root / f"{row.answer_id}_pages")
                rec.update(ok=True, objectid=att.objectid,
                           pdf_bytes=pdf_path.stat().st_size, pages=len(pages))
                print(f"[{index}/{len(candidates)}] {row.answer_id} "
                      f"{len(pages)} 页", flush=True)
            except Exception as exc:  # noqa: BLE001 - 单人失败不拖垮整批
                rec.update(ok=False, reason=type(exc).__name__, detail=str(exc)[:200])
                print(f"[{index}/{len(candidates)}] {row.answer_id} 失败："
                      f"{type(exc).__name__}", flush=True)
            records.append(rec)
            time.sleep(INGEST_GAP_S)
        return records
    finally:
        try:
            api.close()
        except Exception:
            pass
        browser.session_stop(session.session_id)


# --------------------------------------------------------------------------- #
# 判分（每份判完即落盘）
# --------------------------------------------------------------------------- #

def _cache_path(out_root: Path, answer_id: str) -> Path:
    return out_root / "grades" / f"{answer_id}.json"


def _load_cache(out_root: Path, answer_id: str) -> dict | None:
    path = _cache_path(out_root, answer_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # 半截文件说明上次写到一半被杀；按「没判过」处理，宁可重判也不猜。
        return None


def _save_cache(out_root: Path, answer_id: str, payload: dict) -> None:
    path = _cache_path(out_root, answer_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _outcome_payload(work_id: str, answer_id: str, pages: int,
                     outcome: grading.RepeatedGradeResult, runs: int,
                     policy: str, rb: rubric.Rubric | None = None) -> dict:
    judgement = grading.decide(outcome, policy=policy, rb=rb)
    return {
        "answer_id": answer_id,
        "work_id": work_id,
        "pages": pages,
        "runs_requested": runs,
        "runs_ok": len(outcome.runs),
        "consistency": policy,
        "points": dict(judgement.points),
        "raw_total": judgement.raw_total,
        "final_score": judgement.final_score,
        "confidence": dict(judgement.confidence),
        "run_points": [dict(run.points) for run in outcome.runs],
        # 逐轮的把握度也存下来：多数口径要重新聚合它，不能只看某一轮。
        "run_confidence": [dict(run.confidence) for run in outcome.runs],
        "raw_totals": [run.raw_total for run in outcome.runs],
        "auto_writable": judgement.auto_writable,
        "reasons": list(judgement.blocking),
        "disagreements": list(judgement.minority),
        "failures": [
            {"run": f.run, "attempt": f.attempt, "kind": f.kind, "error": f.error}
            for f in outcome.failures
        ],
    }


def redecide_cache(payload: dict, *, policy: str,
                  rb: rubric.Rubric | None = None) -> dict:
    """按判分缓存里留下的逐轮得分点重算结论，**不重新调用模型**。

    判分口径改变（例如从「三轮全一致」放宽到「两轮取平均」）时，已花的模型调用
    不该重花：缓存里本来就有每一轮的得分点。
    """
    run_points = [dict(p) for p in payload.get("run_points") or []]
    confidences = [dict(c) for c in payload.get("run_confidence") or []]
    if not confidences:
        # 旧缓存只存了一份把握度：只能当作每一轮都相同，宁可按更严格的方式用。
        confidences = [dict(payload.get("confidence") or {}) for _ in run_points]
    totals = list(payload.get("raw_totals") or [])
    results: list[grading.GradeResult] = []
    for index, points in enumerate(run_points):
        confidence = confidences[index] if index < len(confidences) else {}
        raw_total = totals[index] if index < len(totals) else rubric.raw_score(points)
        results.append(grading.GradeResult(
            points=points, confidence=confidence, raw_total=raw_total,
            final_score=rubric.map_to_target(raw_total)))
    outcome = grading.RepeatedGradeResult(runs=results,
                                         failures=[],  # 失败轮次不在缓存里，重算不引入
                                         reasons=[], disagreements=[])
    judgement = grading.decide(outcome, policy=policy, rb=rb)
    updated = dict(payload)
    updated.update(
        consistency=policy,
        points=dict(judgement.points),
        raw_total=judgement.raw_total,
        final_score=judgement.final_score,
        confidence=dict(judgement.confidence),
        auto_writable=judgement.auto_writable,
        reasons=list(judgement.blocking),
        disagreements=list(judgement.minority),
    )
    return updated


def grade_all(cfg: config.Config, work_id: str, out_root: Path, records: list[dict],
              *, runs: int, force: bool, policy: str) -> None:
    """逐份多次判分，结果立刻落盘。返回时缓存即完整可复用的判分结果。"""
    rb = rubric.load(work_id)
    pending = [rec for rec in records if rec.get("ok")]
    total = len(pending)
    for index, rec in enumerate(pending, 1):
        answer_id = rec["answer_id"]
        if not force and _load_cache(out_root, answer_id) is not None:
            print(f"[{index}/{total}] {answer_id} 已有判分缓存，跳过", flush=True)
            continue
        pages_dir = out_root / f"{answer_id}_pages"
        page_paths = sorted(pages_dir.glob("p*.png"))
        started = time.monotonic()
        try:
            grading.ensure_egress_allowed(cfg, page_paths)
        except grading.GradingError as exc:
            print(f"外发白名单拒绝，整批停止：{exc}", flush=True)
            raise
        outcome = grading.grade_repeated(cfg, page_paths, runs=runs, rb=rb)
        payload = _outcome_payload(work_id, answer_id, len(page_paths), outcome,
                                   runs, policy, rb)
        _save_cache(out_root, answer_id, payload)
        elapsed = round(time.monotonic() - started, 1)
        verdict = "可写" if payload["auto_writable"] else "异常"
        print(f"[{index}/{total}] {answer_id} 判分完成 {verdict} "
              f"分={payload['final_score']} 用时={elapsed}s", flush=True)


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #

def build_outputs(work_id: str, out_root: Path, records: list[dict],
                  runs: int) -> tuple[int, int]:
    """把缓存与取数记录合成报告与异常清单。返回 (可写份数, 异常份数)。"""
    items: list[report.GradedItem] = []
    exceptions: list[report.ExceptionEntry] = []

    for rec in records:
        answer_id = rec.get("answer_id", "")
        cached = _load_cache(out_root, answer_id)
        if not rec.get("ok") and cached is None:
            reason = {"no_attachment": "no_attachment",
                      "no_objectid": "no_objectid"}.get(rec.get("reason", ""),
                                                        "attachment_unreadable")
            exceptions.append(report.ExceptionEntry(
                answer_id=answer_id, work_id=work_id, stage="ingest",
                reason=reason, detail=rec.get("detail", "")))
            continue

        if cached is None:
            exceptions.append(report.ExceptionEntry(
                answer_id=answer_id, work_id=work_id, stage="grade",
                reason="unparseable_output", detail="无判分缓存（未跑完或未判分）"))
            continue

        reasons = list(cached.get("reasons") or [])
        blocking = [r for r in reasons if r != "insufficient_runs"]
        if blocking:
            detail = "原因：" + ",".join(blocking)
            if cached.get("disagreements"):
                detail += "；分歧点：" + ",".join(cached["disagreements"])
            if cached.get("raw_totals"):
                detail += "；各轮原始分：" + "/".join(
                    f"{value:g}" for value in cached["raw_totals"] if value is not None)
            exceptions.append(report.ExceptionEntry(
                answer_id=answer_id, work_id=work_id, stage="grade",
                reason=blocking[0], detail=detail[:200]))
            continue

        items.append(report.GradedItem(
            answer_id=answer_id, work_id=work_id,
            points=dict(cached.get("points") or {}),
            raw_total=cached.get("raw_total"),
            final_score=cached.get("final_score"),
            confidence=dict(cached.get("confidence") or {}),
            pages=cached.get("pages") or 0,
            auto_writable=bool(cached.get("auto_writable")),
            reasons=reasons,
            disagreements=list(cached.get("disagreements") or []),
            run_points=[dict(points) for points in cached.get("run_points") or []],
        ))

    markdown = report.build_report(items, exceptions, work_id=work_id, runs=runs)
    out = report.write_report(out_root / "report.md", markdown, items=items,
                              exceptions=exceptions, runs=runs)
    writable = sum(1 for item in items if item.auto_writable)
    print(f"报告：{out}", flush=True)
    print(f"判分 {len(items)} 份，可自动写分 {writable} 份，异常 {len(exceptions)} 份，"
          f"每份 {runs} 次", flush=True)
    return writable, len(exceptions)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    work_id = args.work_id
    cfg = config.load_config()
    out_root = cfg.work_dir / "trial" / work_id
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "manifest.json"

    if args.reingest or not manifest_path.exists():
        records = ingest(cfg, work_id, args.limit)
        manifest_path.write_text(
            json.dumps({"work_id": work_id, "records": records},
                       ensure_ascii=False, indent=2),
            encoding="utf-8")
    else:
        records = json.loads(manifest_path.read_text(encoding="utf-8"))["records"]
        if args.limit:
            records = records[:args.limit]
    if args.only:
        wanted = set(args.only)
        records = [rec for rec in records if str(rec.get("answer_id")) in wanted]
        print(f"复用 manifest：{manifest_path}（{len(records)} 条）", flush=True)

    if args.no_grade:
        print("--no-grade：只取数与渲染，未调用模型。", flush=True)
        return 0

    try:
        rb = rubric.load(work_id)
    except rubric.RubricNotFound as exc:
        print(f"没有评分细则，不判分：{exc}", flush=True)
        return 2

    if args.redecide:
        changed = 0
        for rec in records:
            if not rec.get("ok"):
                continue
            cached = _load_cache(out_root, rec["answer_id"])
            if cached is None:
                continue
            updated = redecide_cache(cached, policy=args.consistency, rb=rb)
            if (updated.get("final_score"), updated.get("auto_writable")) != (
                    cached.get("final_score"), cached.get("auto_writable")):
                changed += 1
            _save_cache(out_root, rec["answer_id"], updated)
        print(f"按 {args.consistency} 口径重算 {len(records)} 条缓存，结论变化 {changed} 条",
              flush=True)
        build_outputs(work_id, out_root, records, args.runs)
        return 0

    if not cfg.egress_allowlist:
        print("未配置 egress_allowlist：默认拒绝把作答图发给外部模型。"
              "确需外发时在 config.local.json 显式写出目录（ADR-0006）。", flush=True)
        return 2

    try:
        grade_all(cfg, work_id, out_root, records, runs=args.runs, force=args.force,
                  policy=args.consistency)
    except grading.GradingError as exc:
        print(f"判分中止：{exc}", flush=True)
        return 2
    writable, exceptions = build_outputs(work_id, out_root, records, args.runs)
    if args.runs < report.MIN_STABILITY_RUNS:
        print("注意：判分次数少于 3，不构成稳定性证据。", flush=True)
    return 0 if exceptions == 0 or writable > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
