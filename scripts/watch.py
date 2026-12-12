"""监听新提交并立刻批改：轮询待批清单 → 取数 → 判分 → 可写就写分 → 回读。

按 ADR-0004 的形态：**人在场**运行，不装计划任务、不无人值守。进程被杀或机器
休眠都不会丢进度：判分结果按作答落盘，写分结论落状态文件，重启后已确认的跳过。

判定口径由 ``--consistency`` 决定（默认 2/3 多数，见 ``grading.decide``）。
没有评分细则的作业会被跳过并在日志里说明——宁可不批，也不拿错的细则去打分。

用法：
    python scripts/watch.py [--interval 120] [--once] [--work-id 59281099]
                            [--max-per-cycle 5] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from xzp import browser, config, grading, lms, pdf, report, rubric, state  # noqa: E402

import run_batch  # noqa: E402
import write_scores  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="watch.py",
        description="轮询新提交并立即批改（判分 + 可写则写分 + 回读）。",
    )
    parser.add_argument("--interval", type=float, default=120.0,
                        help="两轮之间的间隔秒数，默认 120")
    parser.add_argument("--once", action="store_true", help="只跑一轮就退出")
    parser.add_argument("--work-id", action="append", default=[],
                        help="只处理指定作业（可重复）；默认全部有细则的作业")
    parser.add_argument("--max-per-cycle", type=int, default=5,
                        help="每轮最多处理几份，默认 5（避免一轮跑几个小时）")
    parser.add_argument("--consistency", choices=grading.CONSISTENCY_POLICIES,
                        default="two_round_avg", help="写分门槛，默认 2/3 多数")
    parser.add_argument("--runs", type=int, default=report.MIN_STABILITY_RUNS,
                        help="每份重复判分次数，默认 3")
    parser.add_argument("--dry-run", action="store_true",
                        help="只判分不写分（判分结果仍落盘）")
    return parser


def log(message: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def ingest_one(cfg: config.Config, api: lms.Lms, work_id: str, answer_id: str,
               row_status: str) -> dict:
    """取一份作答：下载 PDF、渲染页。返回与 manifest 同形状的记录。"""
    out_root = cfg.work_dir / "trial" / work_id
    rec: dict = {"answer_id": answer_id, "work_id": work_id, "status": row_status}
    attachments = api.get_answer_attachment(work_id, answer_id)
    if not attachments:
        rec.update(ok=False, reason="no_attachment")
        return rec
    att = attachments[0]
    if not att.objectid:
        rec.update(ok=False, reason="no_objectid")
        return rec
    try:
        pdf_path = out_root / f"{answer_id}.pdf"
        api.download_pdf(att.objectid, pdf_path)
        pages = pdf.render_pages(pdf_path, out_root / f"{answer_id}_pages")
    except Exception as exc:  # noqa: BLE001 - 单人失败不拖垮整轮
        rec.update(ok=False, reason="attachment_unreadable", detail=str(exc)[:200])
        return rec
    rec.update(ok=True, objectid=att.objectid, pdf_bytes=pdf_path.stat().st_size,
               pages=len(pages))
    return rec


def process_one(cfg: config.Config, api: lms.Lms, session: browser.Session,
                work_id: str, answer_id: str, row_status: str, submit_time: str, *,
                runs: int, consistency: str, dry_run: bool) -> str:
    """处理一份：取数 → 判分 → （可写）写分 + 回读。返回一句结论。"""
    out_root = cfg.work_dir / "trial" / work_id
    batch = state.BatchState(cfg.work_dir, work_id)
    rb = rubric.load(work_id)
    version = state.SubmissionVersion(upload_time_stamp=submit_time, upload_enc="")

    # 已有判分缓存就不要再花一次模型调用：缓存里的逐轮得分点足够重算结论。
    cached = run_batch._load_cache(out_root, answer_id)
    if cached is not None:
        payload = run_batch.redecide_cache(cached, policy=consistency, rb=rb)
        run_batch._save_cache(out_root, answer_id, payload)
    else:
        rec = ingest_one(cfg, api, work_id, answer_id, row_status)
        if not rec.get("ok"):
            # 取不到附件也要落状态：否则每一轮都会重新去平台翻同一份，白跑。
            if not dry_run:
                batch.record(answer_id, version, status=state.EXCEPTION,
                             note=f"取数失败：{rec.get('reason')}",
                             detail={"stage": "ingest", "reason": rec.get("reason"),
                                     "detail": rec.get("detail", "")})
            return f"取数失败：{rec.get('reason')}"
        page_paths = sorted((out_root / f"{answer_id}_pages").glob("p*.png"))
        grading.ensure_egress_allowed(cfg, page_paths)
        outcome = grading.grade_repeated(cfg, page_paths, runs=runs, rb=rb)
        payload = run_batch._outcome_payload(work_id, answer_id, len(page_paths),
                                             outcome, runs, consistency, rb)
        run_batch._save_cache(out_root, answer_id, payload)

    target = payload.get("final_score")
    blocking = list(payload.get("reasons") or [])
    if not payload.get("auto_writable") or target is None:
        # 判不动的交人：落一条异常状态，下一轮不再重判同一份（ADR-0002）。
        # 版本用提交时间：学生重交会改提交时间，届时这份会重新处理。
        if not dry_run:
            batch.record(answer_id, version, status=state.EXCEPTION,
                         note="判分不可写：" + ",".join(blocking),
                         detail={"consistency": consistency, "reasons": blocking})
        return f"判分不可写：{','.join(blocking)}"
    if dry_run:
        return f"判分完成（dry-run，目标分 {target}）"

    if batch.should_skip(answer_id, version):
        return "已确认写过，跳过"
    # 判分要跑好几分钟，daemon 可能已经把会话回收了；写分前先确认会话可用。
    session = browser.ensure_session(session, agent_name="xzp-watch")
    verdict, detail = write_scores.write_one(session, cfg, work_id, answer_id,
                                             int(target), dry_run=False)
    if verdict == "confirmed":
        batch.record(answer_id, version, status=state.CONFIRMED,
                     target_score=int(target), note=detail,
                     detail={"ui": True, "consistency": consistency})
        return f"已写分 {target} 并回读一致"
    batch.record(answer_id, version, status=state.EXCEPTION,
                 target_score=int(target), note=detail,
                 detail={"ui": True, "consistency": consistency})
    return f"写分异常：{detail}"


def pending_rows(api: lms.Lms, work_id: str) -> list[lms.SubmissionRow]:
    """待批清单，新的提交排前面。"""
    rows = [r for r in api.list_submissions(work_id) if r.has_submission]
    rows.sort(key=lambda r: r.submit_time or "", reverse=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = config.load_config()
    browser.ensure_daemon()
    targets = {str(work_id) for work_id in args.work_id}
    log(f"开始监听：间隔 {args.interval:g}s，每轮最多 {args.max_per_cycle} 份，"
        f"口径 {args.consistency}{'（dry-run）' if args.dry_run else ''}")

    session = browser.session_start(agent_name="xzp-watch")
    api = lms.Lms(cfg, session)
    try:
        api.prepare()
        while True:
            try:
                handled = _run_cycle(args, cfg, api, session)
            except browser.BskError as exc:
                # 浏览器层错误（会话被回收、页面结构瞬时异常）不该结束监听：
                # 换一个会话，下一轮继续。已经写成功的都在状态文件里，不会重写。
                log(f"浏览器层错误，重建会话后继续：{exc}")
                try:
                    api.close()
                except Exception:  # noqa: BLE001 - 旧会话可能已经没了
                    pass
                try:
                    session = browser.session_start(agent_name="xzp-watch")
                except browser.BskError as inner:
                    # 连会话都建不起来，多半是 daemon 没了（daemon 空闲十分钟会自己退）。
                    # 退出码 3 交给外层启动器：它负责把 daemon 拉起来再跑。
                    log(f"无法重建会话（daemon 可能已退出）：{inner}")
                    return 3
                api = lms.Lms(cfg, session)
                try:
                    api.prepare()
                except browser.BskError as inner:
                    log(f"新会话打不开页面，稍后重试：{inner}")
                handled = 0
            if args.once:
                return 0
            time.sleep(args.interval)
    finally:
        try:
            api.close()
        except Exception:
            pass
        browser.session_stop(session.session_id)


def _run_cycle(args: argparse.Namespace, cfg: config.Config, api: lms.Lms,
               session: browser.Session) -> int:
    """跑一轮：扫作业 → 处理最多 ``max_per_cycle`` 份。返回本轮处理份数。"""
    targets = {str(work_id) for work_id in args.work_id}
    assignments = api.list_assignments_dom()
    work = [a for a in assignments
            if a.unreviewed > 0 and (not targets or a.work_id in targets)]
    unsupported = [a for a in work if a.work_id not in rubric.supported()]
    if unsupported:
        titles = "、".join(f"{a.title}({a.work_id})" for a in unsupported)
        log(f"跳过没有评分细则的作业：{titles}")
    work = [a for a in work if a.work_id in rubric.supported()]
    if not work:
        return 0

    handled = 0
    for assignment in work:
        if handled >= args.max_per_cycle:
            break
        for row in pending_rows(api, assignment.work_id):
            if handled >= args.max_per_cycle:
                break
            batch = state.BatchState(cfg.work_dir, assignment.work_id)
            version = state.SubmissionVersion(
                upload_time_stamp=row.submit_time or "", upload_enc="")
            stored = batch.stored(row.answer_id)
            # 已确认过的、或这一版已经判过并记为异常的，都不再重复处理；
            # 学生重交会改提交时间，届时自然重新排队。
            if stored is not None and (stored.confirmed or stored.version == version):
                continue
            if not browser.session_alive(session):
                raise browser.BskError("会话已被回收")
            try:
                result = process_one(
                    cfg, api, session, assignment.work_id, row.answer_id,
                    row.status, row.submit_time or "", runs=args.runs,
                    consistency=args.consistency, dry_run=args.dry_run)
            except write_scores.LoginExpired as exc:
                log(f"会话失效，停止监听：{exc}")
                raise
            except grading.GradingError as exc:
                log(f"{row.answer_id} 判分失败：{exc}")
                handled += 1
                continue
            log(f"{assignment.title} {row.answer_id}：{result}")
            handled += 1
    return handled


if __name__ == "__main__":
    raise SystemExit(main())
