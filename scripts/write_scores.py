"""逐人写分（不可逆）：原生 UI 填分 → 提交 → 立刻回读对账。

前置：用户已明确授权这一批的写分范围（ADR-0005 第 6 条），且判分报告里该份
``auto_writable`` 为真。本脚本**不判分**，只写已经判定可写的那部分，异常一律
交人，不猜、不重发。

为什么走 UI 而不是直接 POST：写分请求体没有幂等标记，盲重发可能把同一份写两遍
（``docs/research/issue-4-write-path-2026-12-11.md`` §5）。走页面原生的「提交」
按钮等于让页面自己发那一次请求，次数与时机由页面决定，比自建重试安全。

判定与处置沿用 ADR-0002：失败单份进异常清单，连续 N 份失败中止整批；
写后回读要求「状态已批 + 逐题分等于目标分」，两者缺一都算失败。

用法：
    python scripts/write_scores.py <workId> [--limit N] [--dry-run]
                                         [--interval 5] [--max-consecutive-failures 3]
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import browser, config, lms, report, state  # noqa: E402

# 页面上的逐题分输入框（本作业整份只有一个题目区块，满分 100）。
SCORE_INPUT = "input.questionScore"
# 底部「提交」按钮（``markAction(0)`` 是「提交并进入下一份」，这里要的是留在本页的提交）。
SUBMIT_BUTTON = 'a[onclick="markAction(1)"]'
# 平台「已批」的 status 值；写前看到它就说明已经有人批过。
STATUS_REVIEWED = "4"

DEFAULT_INTERVAL_S = 5.0
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="write_scores.py",
        description="把判分报告里可自动写分的作答逐份写进平台，并立即回读对账。",
    )
    parser.add_argument("work_id", help="平台作业 id")
    parser.add_argument("--report", help="判分报告 JSON（默认 work_dir/trial/<workId>/report.json）")
    parser.add_argument("--limit", type=int, default=0, help="最多写 N 份（0 = 全部）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打开批阅页核对状态与分数，不填分、不提交")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S,
                        help=f"相邻写请求间隔秒数，默认 {DEFAULT_INTERVAL_S:g}（保守值，非实测）")
    parser.add_argument("--max-consecutive-failures", type=int,
                        default=DEFAULT_MAX_CONSECUTIVE_FAILURES,
                        help="连续失败多少份即中止整批")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error(f"--limit 不能为负，收到 {args.limit}")
    if args.interval < 0:
        parser.error(f"--interval 不能为负，收到 {args.interval}")
    return args


def load_writable(report_path: Path) -> list[dict]:
    """从判分报告里取可自动写分的条目（带目标分）。"""
    data = json.loads(report_path.read_text(encoding="utf-8"))
    out = [
        item for item in data.get("items", [])
        if item.get("auto_writable") and item.get("final_score") is not None
    ]
    out.sort(key=lambda item: item["answer_id"])
    return out


def _page_html(session: browser.Session, tab_id: int) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.html"
        browser.get_html_tab(session, tab_id, path)
        return path.read_text(encoding="utf-8", errors="replace")


def _is_login_page(html: str) -> bool:
    """登录页特征：``passport`` 域名片段 + 登录文案（ADR-0004）。"""
    return "passport" in html and "用户登录" in html


class LoginExpired(RuntimeError):
    """会话失效。ADR-0004：整批中止，不跳过单份。"""


def _version_of(page: lms.ReviewPageState, fallback: str) -> state.SubmissionVersion:
    if page.upload_time_stamp or page.upload_enc:
        return state.SubmissionVersion(
            upload_time_stamp=page.upload_time_stamp or fallback,
            upload_enc=page.upload_enc or "",
        )
    return state.SubmissionVersion(upload_time_stamp=fallback, upload_enc="")


def _read_back(session: browser.Session, url: str) -> lms.ReviewPageState:
    """重开一次批阅页，读服务端返回的当场状态（不是页面 JS 算出来的）。"""
    last: Exception | None = None
    for attempt in range(2):
        tab = browser.open_tab(session, url)
        try:
            browser.wait_element(session, tab, SCORE_INPUT, timeout_ms=20000)
            html = _page_html(session, tab)
            if _is_login_page(html):
                raise LoginExpired("批阅页返回登录页，会话已失效")
            return lms.parse_review_state(html)
        except browser.BskError as exc:
            # 页面重渲染时会出现「找不到节点」这类瞬时错误，重开一次通常就好。
            last = exc
            time.sleep(1.0)
        finally:
            browser.close_tab(session, tab)
    raise last  # type: ignore[misc]


def write_one(session: browser.Session, cfg: config.Config, work_id: str,
              answer_id: str, target: int, *, dry_run: bool) -> tuple[str, str]:
    """写一份并回读。返回 ``(结论, 细节)``；结论是 ``confirmed`` 或 ``exception``。"""
    url = cfg.review_work_url.format(work_id=work_id, answer_id=answer_id)
    tab = browser.open_tab(session, url)
    try:
        if not browser.wait_element(session, tab, SCORE_INPUT, timeout_ms=25000):
            if _is_login_page(_page_html(session, tab)):
                raise LoginExpired("批阅页返回登录页，会话已失效")
            return "exception", "批阅页没有出现分数字段（可能会话失效或页面结构变化）"
        page = lms.parse_review_state(_page_html(session, tab))
        if page.status == STATUS_REVIEWED:
            if target <= 0 or page.question_score.strip() == str(target):
                return "confirmed", "写前已批且分值一致，未重复写入"
            return "exception", (
                f"写前已批但分值不同（页面 {page.question_score!r}，目标 {target}），交人决定")
        if dry_run:
            return "dry_run", (
                f"状态={page.status!r} 当前分={page.question_score!r} 目标={target}")

        try:
            browser.fill_field(session, tab, SCORE_INPUT, str(target))
        except browser.BskError as exc:
            return "exception", f"填逐题分失败：{exc}"
        # 点总分框把焦点移走，触发逐题分的 onblur（markScoreItem）把总分算出来；
        # 键盘 Tab 在学习通上会因观测过期被拒，点击是稳定的等价做法。
        try:
            browser.click_selector(session, tab, "#tmpscore")
        except browser.BskError as exc:
            return "exception", f"触发总分计算失败：{exc}"
        values = browser.read_values(session, tab, "#tmpscore", [{"key": "value", "read": "value"}])
        total = values[0]["values"].get("value") if values else None
        if total != str(target):
            # 总分没有跟着逐题分走就绝不提交：宁可报异常，也不写一个错的分数。
            return "exception", f"总分未随逐题分更新（tmpscore={total!r}，目标 {target}）"

        submit_error = ""
        try:
            # 提交动作不重试：请求可能已经发出，重试等于写两遍。
            browser.click_selector(session, tab, SUBMIT_BUTTON, retries=0)
        except browser.BskError as exc:
            submit_error = str(exc)
        # 页面自己发请求并跳转；给足时间再回读，避免读到提交前的页面。
        time.sleep(6)
    finally:
        browser.close_tab(session, tab)

    # 无论提交动作报了什么，都以回读结果为准：这是唯一能证明「平台到底收没收到」的证据。
    back = _read_back(session, url)
    if back.status != STATUS_REVIEWED:
        return "exception", (
            f"提交后回读状态={back.status!r}，未变已批"
            + (f"；提交动作报错：{submit_error}" if submit_error else ""))
    if back.question_score.strip() != str(target):
        return "exception", (
            f"提交后回读逐题分={back.question_score!r}，目标 {target}")
    return "confirmed", "回读一致：已批且逐题分等于目标分"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    work_id = args.work_id
    cfg = config.load_config()
    report_path = Path(args.report) if args.report else (
        cfg.work_dir / "trial" / work_id / "report.json")
    if not report_path.exists():
        print(f"缺少判分报告：{report_path}", flush=True)
        return 2

    items = load_writable(report_path)
    if args.limit:
        items = items[:args.limit]
    if not items:
        print("报告里没有可自动写分的条目，什么也没做。", flush=True)
        return 0
    print(f"可写 {len(items)} 份，模式：{'dry-run' if args.dry_run else '真实写分'}", flush=True)

    batch = state.BatchState(cfg.work_dir, work_id)
    browser.ensure_daemon()
    session = browser.session_start(agent_name="xzp-write")
    api = lms.Lms(cfg, session)
    exceptions: list[report.ExceptionEntry] = []
    confirmed = skipped = failed_in_a_row = 0
    aborted = ""
    try:
        api.prepare()
        # 提交版本用名单里的「提交时间」：批阅页的 uploadTimeStamp / uploadEnc 每次都
        # 按渲染时刻生成，拿它当版本会让「已确认」永远对不上，跳过逻辑形同虚设。
        submit_times = {row.answer_id: row.submit_time
                        for row in api.list_submissions(work_id)}
        for index, item in enumerate(items, 1):
            answer_id = str(item["answer_id"])
            target = int(item["final_score"])
            version = state.SubmissionVersion(
                upload_time_stamp=submit_times.get(answer_id, ""), upload_enc="")
            try:
                if batch.should_skip(answer_id, version):
                    skipped += 1
                    print(f"[{index}/{len(items)}] {answer_id} 已确认写过，跳过", flush=True)
                    continue
                if not browser.session_alive(session):
                    session = browser.session_start(agent_name="xzp-write")
                verdict, detail = write_one(session, cfg, work_id, answer_id, target,
                                            dry_run=args.dry_run)
                if verdict == "dry_run":
                    print(f"[{index}/{len(items)}] {answer_id} dry-run：{detail}", flush=True)
                    continue
                if verdict == "confirmed":
                    confirmed += 1
                    failed_in_a_row = 0
                    batch.record(answer_id, version, status=state.CONFIRMED,
                                 target_score=target, note=detail,
                                 detail={"ui": True, "target": target})
                    print(f"[{index}/{len(items)}] {answer_id} 写分确认：{target}", flush=True)
                else:
                    failed_in_a_row += 1
                    batch.record(answer_id, version, status=state.EXCEPTION,
                                 target_score=target, note=detail,
                                 detail={"ui": True, "target": target})
                    exceptions.append(report.ExceptionEntry(
                        answer_id=answer_id, work_id=work_id, stage="write",
                        reason="readback_mismatch", detail=detail[:200],
                        version=version.upload_time_stamp, attempts=1))
                    print(f"[{index}/{len(items)}] {answer_id} 异常：{detail}", flush=True)
            except LoginExpired as exc:
                aborted = f"会话失效：{exc}；请重新登录教师账号后重跑"
                exceptions.append(report.ExceptionEntry(
                    answer_id=answer_id, work_id=work_id, stage="write",
                    reason="session_expired", detail=str(exc)[:200], attempts=1))
                print(f"[{index}/{len(items)}] 会话失效，整批中止", flush=True)
                break
            except browser.BskError as exc:
                # 页面重渲染会偶发「找不到节点」。不能就此判失败：先回读一次，
                # 若平台其实已批且分值正确，那就是成功，只是动作层报错了。
                verified = ""
                try:
                    back = _read_back(session, cfg.review_work_url.format(
                        work_id=work_id, answer_id=answer_id))
                    if (back.status == STATUS_REVIEWED
                            and back.question_score.strip() == str(target)):
                        verified = "回读确认已批且分值一致（动作层报过错）"
                except Exception:  # noqa: BLE001 - 回读也失败就按失败记
                    verified = ""
                if verified:
                    confirmed += 1
                    failed_in_a_row = 0
                    batch.record(answer_id, version, status=state.CONFIRMED,
                                 target_score=target, note=verified,
                                 detail={"ui": True, "target": target,
                                         "transient_error": str(exc)[:120]})
                    print(f"[{index}/{len(items)}] {answer_id} 写分确认（补验）：{target}",
                          flush=True)
                else:
                    failed_in_a_row += 1
                    exceptions.append(report.ExceptionEntry(
                        answer_id=answer_id, work_id=work_id, stage="write",
                        reason="write_failed", detail=str(exc)[:200], attempts=1))
                    print(f"[{index}/{len(items)}] {answer_id} 浏览器动作失败：{exc}",
                          flush=True)
            if failed_in_a_row >= args.max_consecutive_failures:
                aborted = f"连续 {failed_in_a_row} 份失败，按 ADR-0002 中止整批"
                break
            if index < len(items):
                time.sleep(args.interval)
    finally:
        try:
            api.close()
        except Exception:
            pass
        browser.session_stop(session.session_id)

    if exceptions:
        md_path, json_path = report.write_exception_list(
            cfg.work_dir, work_id, exceptions, aborted=aborted)
        print(f"异常清单：{md_path}", flush=True)
        print(f"异常清单（JSON）：{json_path}", flush=True)
    print(f"写分确认 {confirmed} 份，跳过 {skipped} 份，异常 {len(exceptions)} 份"
          + (f"；整批中止：{aborted}" if aborted else ""), flush=True)
    return 0 if not exceptions and not aborted else 1


if __name__ == "__main__":
    raise SystemExit(main())
