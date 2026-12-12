"""``bsk`` 浏览器扩展 CLI 的薄封装。

不自己启动 daemon：本机 Job Object 不允许脱离父进程，daemon 必须由外部以
``bsk daemon start --foreground`` 常驻。检测不到时给出可执行的报错，而不是静默重试。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BSK = os.environ.get("BSK_EXE", "bsk")


class BskError(RuntimeError):
    """``bsk`` 返回了错误对象或非零退出。"""

    def __init__(self, message: str, *, code: str | None = None, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.hint = hint


@dataclass
class Session:
    session_id: str
    browser_instance_id: str | None = None
    # 最近一次 cooperate sync 返回的控制上下文。多个动作都要求它是最新的，
    # 因此每做完一次 sync 就记下来，动作前再刷新一次。
    context: str | None = None


def _run(args: list[str], *, timeout: int = 120) -> str:
    env = dict(os.environ, BSK_AUTO_START="0")
    proc = subprocess.run(
        [BSK, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        # bsk 会把错误对象打到 stdout；优先用它，比 stderr 更结构化。
        payload = _maybe_json(out) or _maybe_json(err)
        if isinstance(payload, dict):
            # 动作类命令把细节埋在 action.error 里（例如「需要先 sync」），
            # 顶层 message 经常是空的；两层都试，报错要能直接看出下一步。
            detail = payload.get("action", {}).get("error", {}) if isinstance(
                payload.get("action"), dict) else {}
            message = (detail.get("message") or payload.get("message")
                       or payload.get("hint") or f"bsk {args[0]} 失败")
            if detail.get("code"):
                message = f"{message}（{detail['code']}）"
            raise BskError(message, code=detail.get("code") or payload.get("code"),
                           hint=detail.get("data", {}).get("recovery")
                           or payload.get("hint"))
        raise BskError(f"bsk {' '.join(args)} 退出码 {proc.returncode}: {err or out}")
    return out


def _maybe_json(text: str) -> Any:
    text = (text or "").strip()
    if not text.startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def daemon_status() -> dict[str, Any]:
    return json.loads(_run(["status", "--json"]))


def ensure_daemon() -> dict[str, Any]:
    try:
        return daemon_status()
    except BskError as exc:
        raise BskError(
            "bsk daemon 不可用。请另开一个常驻终端运行 "
            "`bsk daemon start --foreground`，然后重试。",
            code=exc.code,
            hint=exc.hint,
        ) from exc


def session_start(agent_name: str = "xzp", project: str = "xinzuoyepigai",
                  browser_instance: str | None = None) -> Session:
    args = ["session", "start", "--agent-name", agent_name, "--project", project, "--json"]
    if browser_instance:
        args += ["--browser", browser_instance]
    data = json.loads(_run(args))
    return Session(
        session_id=data["session_id"],
        browser_instance_id=data.get("browser_instance_id"),
    )


def session_stop(session_id: str) -> None:
    """停会话。会话已经被平台回收时视作成功，不让收尾动作把整批结论带崩。"""
    try:
        _run(["session", "stop", session_id, "--json"])
    except BskError as exc:
        if "not registered" in str(exc):
            return
        raise


def session_alive(session: Session) -> bool:
    """会话是否还活着。daemon 会把长时间没动作的会话回收，长跑前必须先问一次。"""
    try:
        _run(["tab", "list", "--session", session.session_id, "--json"], timeout=30)
        return True
    except BskError:
        return False


def ensure_session(session: Session, agent_name: str = "xzp") -> Session:
    """会话被回收就换一个新的，返回可用的会话（调用方要接住返回值）。"""
    return session if session_alive(session) else session_start(agent_name=agent_name)


def open_tab(session: Session, url: str) -> int:
    """在会话窗口里直接开一个新标签页并载入 ``url``。

    比 ``navigate`` 可靠：学习通页头有轮播，严格观测量几乎立刻失效，
    而 ``tab create --url`` 不受观测校验约束。
    """
    out = _run(["tab", "create", "--url", url, "--session", session.session_id,
                "--json"], timeout=120)
    return int(json.loads(out)["tab_id"])


def close_tab(session: Session, tab_id: int) -> None:
    try:
        _run(["tab", "close", str(tab_id), "--session", session.session_id, "--json"])
    except BskError:
        pass


def sync(session: Session, *, max_tokens: int = 4000, tab_id: int | None = None) -> dict[str, Any]:
    args = ["sync", "--session", session.session_id, "--json",
            "--max-tokens", str(max_tokens)]
    if tab_id is not None:
        args += ["--tab-id", str(tab_id)]
    data = json.loads(_run(args))
    if data.get("ctx"):
        session.context = data["ctx"]
    return data


def observation_id(session: Session) -> str:
    """取一次 ``sync`` 的顶层 observation_id，供后续一次性动作使用。"""
    data = sync(session, max_tokens=600)
    return data["observation_id"]


def evaluate(session: Session, expression: str, *, timeout: int = 120) -> Any:
    """在页面上下文执行 JS。

    先 ``sync`` 拿最新的控制上下文（动作要求它是最新的），再用 ``--unverified``
    跳过页面比对：学习通页头有轮播，严格观测量几乎立刻失效。脚本自己会检查
    前置条件并在不满足时抛错。
    """
    data = sync(session, max_tokens=200)
    out = _run(
        ["evaluate", expression, "--session", session.session_id,
         "--context", data["ctx"],
         "--unverified", "--json", "--timeout", f"{timeout}s"],
        timeout=timeout + 30,
    )
    result = json.loads(out)
    if not result.get("ok"):
        raise BskError(f"页面内脚本执行失败：{result.get('error')}")
    return result.get("value")


def current_url(session: Session) -> str:
    return sync(session, max_tokens=200).get("url") or ""


def navigate(session: Session, url: str, *, timeout: int = 60) -> str:
    obs = observation_id(session)
    out = _run(["navigate", url, "--session", session.session_id,
                "--observation", obs, "--json"], timeout=timeout)
    return json.loads(out).get("final_url") or url


def step(session: Session, tab_id: int, action: str, params: dict[str, Any], *,
         until_visible: str | None = None, wait_ms: int = 8000,
         max_tokens: int = 800, timeout: int = 120,
         observation: bool = False) -> dict[str, Any]:
    """执行一个已决定好的动作并返回动作后的同步状态。

    走 ``bsk step`` 而不是 ``bsk click/fill``：它把「动作 → 等就绪 → 同步」
    包在一次调用里，省掉手工拿 observation 的时序问题。
    """
    args = ["step", "--session", session.session_id, "--tab-id", str(tab_id),
            "--action", action, "--params", json.dumps(params, ensure_ascii=False),
            "--json", "--wait-timeout-ms", str(wait_ms),
            "--max-tokens", str(max_tokens)]
    # 动作要求「最新一次 cooperate sync 的控制上下文」：先 sync，再把 ctx 带上，
    # 否则平台侧会判 permission_denied（cooperation_sync_required）。键盘类动作
    # 还要一次性 observation，但学习通页头轮播会让它立刻过期，所以默认不传，
    # 改用「点一个中性元素」触发表单的 blur 处理（见 write_scores）。
    synced = sync(session, max_tokens=200, tab_id=tab_id)
    if session.context:
        args += ["--context", session.context]
    if observation and synced.get("observation_id"):
        args += ["--observation", synced["observation_id"]]
    if until_visible:
        args += ["--until-visible", until_visible]
    return json.loads(_run(args, timeout=timeout))


def _step_with_resync(session: Session, tab_id: int, action: str,
                     params: dict[str, Any], *, until_visible: str | None = None,
                     max_tokens: int = 200) -> dict[str, Any]:
    """动作前先保证观测是最新的。

    学习通的批阅页在填分后会异步重渲染，这时拿着旧观测去点会得到
    ``permission_denied: ... synchronize before clicking``——动作根本没执行，
    属于可安全重来的前置拒绝。这里遇到就 ``sync`` 一次再重试，别的错误照旧抛出。
    """
    try:
        return step(session, tab_id, action, params, until_visible=until_visible,
                    max_tokens=max_tokens)
    except BskError as exc:
        if "synchronize" not in str(exc):
            raise
        sync(session, tab_id=tab_id)
        return step(session, tab_id, action, params, until_visible=until_visible,
                    max_tokens=max_tokens)


def fill_field(session: Session, tab_id: int, selector: str, value: str,
               *, retries: int = 1) -> dict[str, Any]:
    return _with_retry(
        lambda: _step_with_resync(session, tab_id, "fill",
                                  {"selector": selector, "value": value}),
        retries=retries)


def press_key(session: Session, tab_id: int, key: str) -> dict[str, Any]:
    return step(session, tab_id, "press", {"key": key}, max_tokens=200,
                observation=True)


def click_selector(session: Session, tab_id: int, selector: str, *,
                   until_visible: str | None = None, retries: int = 1) -> dict[str, Any]:
    return _with_retry(
        lambda: _step_with_resync(session, tab_id, "click", {"selector": selector},
                                  until_visible=until_visible, max_tokens=600),
        retries=retries)


#: 页面重渲染导致的瞬时节点失效。重试一次通常就好；这不是「不明失败」，
#: 所以对只读/幂等的动作可以重试，对提交不行（提交重试可能写两遍）。
_TRANSIENT = ("Could not find node", "No node with given id", "Node is detached")


def _with_retry(action, *, retries: int) -> dict[str, Any]:
    attempt = 0
    while True:
        attempt += 1
        try:
            return action()
        except BskError as exc:
            if attempt > retries or not any(text in str(exc) for text in _TRANSIENT):
                raise
            time.sleep(1.0)


def read_values(session: Session, tab_id: int, selector: str,
                fields: list[dict[str, str]]) -> list[dict[str, Any]]:
    """按 ``bsk read`` 读 DOM 字段（不执行 JS）。

    ``fields`` 形如 ``[{"key": "value", "read": "value"}]``；返回每项的 ``values``。
    """
    out = _run(["read", "--session", session.session_id, "--tab-id", str(tab_id),
                "--selector", selector, "--fields-json", json.dumps(fields),
                "--json"], timeout=60)
    return json.loads(out).get("items", [])


def wait_element(session: Session, tab_id: int, selector: str, *,
                 state: str = "visible", timeout_ms: int = 15000) -> bool:
    """等元素到达指定状态；超时返回 ``False``（不抛错，由调用方判处置）。"""
    try:
        _run(["wait-for-element", selector, "--session", session.session_id,
              "--tab-id", str(tab_id), "--state", state,
              "--timeout", f"{timeout_ms}ms", "--json"],
             timeout=timeout_ms / 1000 + 30)
        return True
    except BskError:
        return False


def get_html_tab(session: Session, tab_id: int, out_path: Path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run(["get-html", "--session", session.session_id, "--tab-id", str(tab_id),
          "--out", str(out_path), "--json"], timeout=180)
    if not out_path.exists():
        raise BskError(f"bsk get-html 未写出文件：{out_path}")
    return out_path


def read_page_html(session: Session, url: str, *, timeout: float = 30.0,
                   poll: float = 0.8) -> str:
    """载入 ``url`` 并返回渲染后的 HTML。

    走「新建标签页 → 落 HTML → 关标签页」，而不是页面内 ``fetch``：
    学习通各子域（``mooc1`` / ``mooc2-ans``）之间是跨域，页面内 fetch 会被
    CORS 拦成 ``TypeError: Failed to fetch``。
    """
    import tempfile
    import time

    tab_id = open_tab(session, url)
    try:
        deadline = time.monotonic() + timeout
        last_len = -1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.html"
            while time.monotonic() < deadline:
                try:
                    get_html_tab(session, tab_id, path)
                except BskError:
                    time.sleep(poll)
                    continue
                html = path.read_text(encoding="utf-8", errors="replace")
                # 必须等文档闭合：落盘常常只抓到 <head>，长度会先涨后停。
                if "</html>" in html.lower() and len(html) > 4000:
                    return html
                # 长度连续两轮不变但文档仍不闭合 -> 页面被截断，报错而不是返回半页。
                if len(html) == last_len and len(html) > 4000:
                    raise BskError(
                        f"页面未闭合但内容不再增长（{len(html)} 字节）：{url[:100]}"
                    )
                last_len = len(html)
                time.sleep(poll)
        raise BskError(f"页面在 {timeout:.0f}s 内未渲染完成：{url[:100]}")
    finally:
        close_tab(session, tab_id)
