"""判分：调用视觉模型，把作答图变成逐得分点档位。

只接受**教师侧材料或经授权的样本**图片。学生作答属敏感个人信息，是否可外发
必须由用户明确授权；本模块不做任何自动去身份，也不把「裁掉页首」当成去身份。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib import request

from . import report, rubric
from .config import Config

PROMPT_HEADER = """你是一位计算机网络课程的助教，正在按给定的评分细则判分。

只输出 JSON，不要 markdown 围栏，不要解释。格式：
{"points": {"<得分点编号>": "full|partial|none", ...}, "confidence": {"<题号>": "高|中|低"}, "notes": "一句话"}

判定档位含义：
- full    = 完全正确，达到该得分点的全部要求
- partial = 方向正确但不完整，或含一处事实错误，或结论对而依据缺失
- none    = 错误、缺失、或只写了名词而没有构成回答

评分细则（必须逐条对照，编号必须原样使用）：
"""


class GradingError(RuntimeError):
    """模型调用失败或输出不可用。"""


@dataclass
class GradeResult:
    points: dict[str, str]
    confidence: dict[str, str]
    raw_total: float
    final_score: int
    notes: str = ""
    model: str = ""

    @property
    def low_confidence(self) -> bool:
        return any(v == "低" for v in self.confidence.values())


def build_prompt() -> str:
    lines = [PROMPT_HEADER]
    for p in rubric.POINTS:
        lines.append(f"- {p.id}（第 {p.question} 题，{p.score:g} 分）：{p.description}")
    return "\n".join(lines)


def _image_block(path: Path) -> dict[str, Any]:
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    suffix = path.suffix.lower().lstrip(".")
    mime = "jpeg" if suffix in {"jpg", "jpeg"} else suffix
    return {"type": "image_url", "image_url": {"url": f"data:image/{mime};base64,{b64}"}}


def ensure_egress_allowed(config: Config, images: Sequence[Path]) -> None:
    """外发白名单闸门：图片必须落在 ``config.egress_allowlist`` 的某个目录内。

    失败关闭：白名单为空时拒绝一切。逐张 ``resolve()`` 后比较目录，``..``
    穿越、前缀相近的兄弟目录、指向外部的符号链接都不算「在目录内」。

    **这不是数据分类器**：白名单只防「意外把不在名单里的图发出去」，不证明
    名单里的图可外发。真实学生作答是否可发给模型，仍须用户明确授权。
    """
    roots = tuple(Path(root).resolve() for root in config.egress_allowlist)
    if not roots:
        raise GradingError(
            "未配置 egress_allowlist，默认拒绝把任何图片发给外部模型。"
            "如确需外发（例如教师侧材料或合成样本），请在 config.local.json 的 "
            "egress_allowlist 里显式写出允许的目录。"
        )
    for image in images:
        resolved = Path(image).resolve()
        if not any(resolved.is_relative_to(root) for root in roots):
            raise GradingError(
                f"图片不在外发白名单目录内，拒绝发送：{resolved}"
                f"（白名单：{', '.join(str(root) for root in roots)}）"
            )


def call_model(config: Config, images: list[Path], *, timeout: int = 300,
               temperature: float = 0) -> str:
    """一次独立调用。不复用对话，保证每次判分互不影响。"""
    ensure_egress_allowed(config, images)
    if not config.model_api_key:
        raise GradingError("未配置 model_api_key；判分需要显式提供模型凭据。")
    content: list[dict[str, Any]] = []
    # 读与检查用同一个 resolve 后的路径：否则「检查 A 路径、读 B 路径」之间
    # 文件被重指，白名单就形同虚设（TOCTOU）。
    for i, path in enumerate(images, 1):
        resolved = Path(path).resolve()
        content.append({"type": "text", "text": f"第 {i} 页："})
        content.append(_image_block(resolved))
    content.append({"type": "text", "text": build_prompt()})

    payload = {
        "model": config.model_name,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 2000,
        "temperature": temperature,
    }
    req = request.Request(
        config.model_base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.model_api_key}",
            "Content-Type": "application/json",
        },
    )
    with request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise GradingError(f"模型调用 HTTP {resp.status}")
        data = json.loads(resp.read().decode("utf-8", "ignore"))
    try:
        return (data["choices"][0]["message"].get("content") or "").strip()
    except (KeyError, IndexError) as exc:
        raise GradingError(f"模型响应结构异常：{str(data)[:200]}") from exc


def parse_response(text: str) -> tuple[dict[str, str], dict[str, str], str]:
    """从模型输出里取 ``points`` / ``confidence`` / ``notes``。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise GradingError(f"模型输出里没有 JSON 对象：{text[:200]}")
    try:
        data = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise GradingError(f"模型输出不是合法 JSON：{exc}") from exc

    points = data.get("points")
    if not isinstance(points, dict) or not points:
        raise GradingError("模型输出缺少 points")
    normalized: dict[str, str] = {}
    for key, value in points.items():
        grade = str(value).strip().lower()
        if grade not in (rubric.GRADE_FULL, rubric.GRADE_PARTIAL, rubric.GRADE_NONE):
            raise GradingError(f"得分点 {key} 的档位非法：{value!r}")
        normalized[key] = grade
    confidence = {str(k): str(v) for k, v in (data.get("confidence") or {}).items()}
    return normalized, confidence, str(data.get("notes") or "")


def grade_pages(config: Config, images: list[Path]) -> GradeResult:
    """判分一张或多张作答图。"""
    return _grade_once(config, images, call_model)


def _grade_once(config: Config, images: list[Path],
                call: Callable[[Config, list[Path]], str]) -> GradeResult:
    """一次独立判分。``call`` 可注入，测试因此不联网、不需要凭据。"""
    text = call(config, images)
    points, confidence, notes = parse_response(text)
    raw = rubric.raw_score(points)
    return GradeResult(
        points=points,
        confidence=confidence,
        raw_total=raw,
        final_score=rubric.map_to_target(raw),
        notes=notes,
        model=config.model_name,
    )


def _is_transport_error(exc: BaseException) -> bool:
    """传输层偶发失败（对端断开、超时、连接错误），不是模型分歧。

    见 ``docs/research/vision-experiment-2026-12-11.md`` §2.4 / §5.5：这类失败
    应对**只读判分**重试一次，不计入一致性统计。
    """
    return isinstance(exc, (ConnectionError, TimeoutError, OSError))


@dataclass
class RunFailure:
    """一次判分失败（重试后仍失败）。不参与一致性统计，但要留痕。"""

    run: int
    attempt: int
    kind: str          # transport | output
    error: str


#: 稳定性判定所需的最少轮次。唯一定义在 :mod:`xzp.report`（判定口径与展示共用
#: 一份，避免两处漂移）；研究文件 §5.2 的口径是「三次重复调用」。
MIN_STABILITY_RUNS = report.MIN_STABILITY_RUNS

#: 原因的固定排列顺序，便于报告与 JSON 稳定可读。
REPEAT_REASON_ORDER: tuple[str, ...] = (
    "insufficient_runs",
    "unparseable_output",
    "missing_points",
    "question_set_mismatch",
    "low_confidence",
    "point_disagreement",
)


@dataclass
class RepeatedGradeResult:
    """N 次独立判分的聚合判定。

    ``representative`` 只用于报告展示与人工抽检，**不是**写分授权；是否可自动
    写分只看 ``auto_writable``。
    """

    runs: list[GradeResult] = field(default_factory=list)
    failures: list[RunFailure] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    disagreements: list[str] = field(default_factory=list)

    @property
    def auto_writable(self) -> bool:
        return not self.reasons

    @property
    def representative(self) -> GradeResult | None:
        return self.runs[0] if self.runs else None

    @property
    def final_score(self) -> int | None:
        representative = self.representative
        return representative.final_score if representative is not None else None


def grade_repeated(config: Config, images: list[Path], *, runs: int = 3,
                   call: Callable[[Config, list[Path]], str] | None = None,
                   retries: int = 1) -> RepeatedGradeResult:
    """同一组作答图独立判分 N 次，按得分点判定是否可自动写分。

    判定口径照 ``docs/research/vision-experiment-2026-12-11.md`` §5，不得只看
    最终分：75–98 映射会抹平原始分差（实测 95.5/98.0/98.0 三次都映射成 97，
    但 ``S22.3`` 有一次档位翻转）。

    任一轮漏得分点、题号集合不一致、输出不可解析或任一题把握为「低」，或任
    一得分点档位翻转，都判 ``auto_writable=False``；轮次少于
    :data:`MIN_STABILITY_RUNS` 时同样不构成稳定性证据。
    """
    if runs < 1:
        raise ValueError(f"runs 必须 ≥ 1，收到 {runs}")
    call = call or call_model

    graded: list[GradeResult] = []
    failures: list[RunFailure] = []
    for run_index in range(1, runs + 1):
        attempt = 0
        while True:
            attempt += 1
            try:
                graded.append(_grade_once(config, images, call))
            except Exception as exc:  # noqa: BLE001 - 分类后统一进异常清单
                transport = _is_transport_error(exc)
                if transport and attempt <= retries:
                    continue  # 只读判分，可安全重试该次
                failures.append(RunFailure(
                    run=run_index, attempt=attempt,
                    kind="transport" if transport else "output",
                    error=f"{type(exc).__name__}: {exc}",
                ))
                break
            break

    found: set[str] = set()
    if runs < MIN_STABILITY_RUNS:
        found.add("insufficient_runs")
    if failures:
        found.add("unparseable_output")

    expected_questions = {p.question for p in rubric.POINTS}
    expected_points = [p.id for p in rubric.POINTS]
    for result in graded:
        if any(point_id not in result.points for point_id in expected_points):
            found.add("missing_points")
        if set(result.confidence) != expected_questions:
            found.add("question_set_mismatch")
        if result.low_confidence:
            found.add("low_confidence")

    disagreements = report.find_point_disagreements([r.points for r in graded])
    if disagreements and "missing_points" not in found:
        found.add("point_disagreement")

    return RepeatedGradeResult(
        runs=graded,
        failures=failures,
        reasons=[reason for reason in REPEAT_REASON_ORDER if reason in found],
        disagreements=disagreements,
    )
