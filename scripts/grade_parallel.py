"""并行判分：只打模型，不碰浏览器、不写状态文件。

配合 ``run_batch.py --no-grade`` 用：先用它把附件取下来、页面渲染好，落 manifest；
再用本脚本按并发把每份的 3 轮判分缓存补齐；最后 ``run_batch --redecide`` 出报告、
``write_scores.py`` 串行写分。

为什么这么拆：判分是纯网络 IO，可以并行；取数和写分都要浏览器，必须串行。
把并行面限制在「只读、可重试」的模型调用上，ADR-0002 的边界就还在。

    python scripts/grade_parallel.py 58722776 58130491 --workers 6
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import run_batch  # noqa: E402  （复用缓存文件名/目录约定，别再发明一套）
from xzp import config, grading, rubric  # noqa: E402

_print_lock = threading.Lock()


def _say(message: str) -> None:
    with _print_lock:
        print(message, flush=True)


def pending_jobs(cfg: config.Config, work_id: str) -> list[dict]:
    """manifest 里取数成功、但还没有判分缓存的条目。"""
    out_root = cfg.work_dir / "trial" / work_id
    manifest = out_root / "manifest.json"
    if not manifest.exists():
        raise SystemExit(f"没有 manifest：{manifest}（先跑 run_batch.py {work_id} --no-grade）")
    records = json.loads(manifest.read_text(encoding="utf-8"))["records"]
    jobs = []
    for rec in records:
        answer_id = str(rec.get("answer_id", ""))
        if not rec.get("ok") or not answer_id:
            continue
        if run_batch._load_cache(out_root, answer_id) is not None:
            continue
        pages = sorted((out_root / f"{answer_id}_pages").glob("p*.png"))
        if not pages:
            continue
        jobs.append({"answer_id": answer_id, "pages": pages, "out_root": out_root})
    return jobs


MODELS: list[str] = []


def grade_one(cfg: config.Config, work_id: str, job: dict, *, runs: int) -> str:
    answer_id, pages, out_root = job["answer_id"], job["pages"], job["out_root"]
    rb = rubric.load(work_id)
    grading.ensure_egress_allowed(cfg, pages)
    try:
        outcome = grading.grade_repeated(cfg, pages, runs=runs, rb=rb, models=MODELS,
                                         tiebreak_on_tie=False)
    except grading.GradingError as exc:
        return f"{answer_id} 判分失败：{exc}"
    payload = run_batch._outcome_payload(work_id, answer_id, len(pages), outcome,
                                         runs, "two_round_avg", rb)
    run_batch._save_cache(out_root, answer_id, payload)
    verdict = "可写" if payload.get("auto_writable") else "不可写(" + ",".join(payload.get("reasons") or []) + ")"
    return f"{answer_id} 分={payload.get('final_score')} {verdict}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="并行判分（只打模型）")
    parser.add_argument("work_id", nargs="+", help="作业 id，可给多个")
    parser.add_argument("--workers", type=int, default=6, help="并发份数，默认 6")
    parser.add_argument("--runs", type=int, default=2, help="每份判分轮数，默认 2")
    parser.add_argument("--models", default="qwen3.7-plus",
                        help="每轮用哪个模型，逗号分隔；第 i 轮用第 i 个（默认两轮都用 qwen3.7-plus）")
    parser.add_argument("--limit", type=int, default=0, help="每个作业最多处理几份（0=全部）")
    args = parser.parse_args(argv)

    cfg = config.load_config()
    global MODELS
    MODELS = [m.strip() for m in args.models.split(",") if m.strip()]
    _say(f"模型：{MODELS}，每份 {args.runs} 轮")
    jobs: list[tuple[str, dict]] = []
    for work_id in args.work_id:
        jobs_for_work = pending_jobs(cfg, str(work_id))
        if args.limit:
            jobs_for_work = jobs_for_work[:args.limit]
        _say(f"{work_id}：待判 {len(jobs_for_work)} 份")
        jobs.extend((str(work_id), job) for job in jobs_for_work)

    if not jobs:
        _say("没有待判的份，收工")
        return 0

    _say(f"开始判分：共 {len(jobs)} 份，{args.workers} 并发，每份 {args.runs} 轮")
    done = 0
    failed = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(grade_one, cfg, work_id, job, runs=args.runs): (work_id, job)
                   for work_id, job in jobs}
        for future in as_completed(futures):
            done += 1
            try:
                line = future.result()
            except Exception as exc:  # noqa: BLE001 - 单份失败不该带崩整批
                failed += 1
                line = f"未预期错误：{exc}"
            _say(f"[{done}/{len(jobs)}] {line}")
    _say(f"判分结束：完成 {done} 份，其中未预期错误 {failed} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
