"""判分：调用视觉模型，把作答图变成逐得分点档位。

只接受**教师侧材料或经授权的样本**图片。学生作答属敏感个人信息，是否可外发
必须由用户明确授权；本模块不做任何自动去身份，也不把「裁掉页首」当成去身份。
"""

from __future__ import annotations

import base64
import io
import time
import urllib.error
import json
import re
from collections import Counter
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


def build_prompt(rb: rubric.Rubric | None = None) -> str:
    scope = rb or rubric.DEFAULT
    lines = [PROMPT_HEADER]
    for p in scope.points:
        lines.append(f"- {p.id}（第 {p.question} 题，{p.score:g} 分）：{p.description}")
    return "\n".join(lines)


#: 外发图片的最长边与 JPEG 质量。学生用手机拍/大屏截图时单页能到 17MB，
#: 九页的 base64 请求几十 MB，连接会被上游直接重置（实测 ConnectionResetError）。
#: 压到 1400px、q80 后单页约 150–250KB，手写体仍然看得清。
MAX_IMAGE_SIDE = 1400
JPEG_QUALITY = 80


def _shrink(path: Path) -> tuple[bytes, str]:
    """把一页压成适合外发的 JPEG；已经够小的图原样发，不重复编码。"""
    raw = path.read_bytes()
    suffix = path.suffix.lower().lstrip(".")
    mime = "jpeg" if suffix in {"jpg", "jpeg"} else suffix
    from PIL import Image

    with Image.open(path) as im:
        if len(raw) <= 400 * 1024 and max(im.size) <= MAX_IMAGE_SIDE:
            return raw, mime
        im = im.convert("RGB")
        scale = min(1.0, MAX_IMAGE_SIDE / max(im.size))
        if scale < 1.0:
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                           Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue(), "jpeg"


def _image_block(path: Path) -> dict[str, Any]:
    data, mime = _shrink(path)
    b64 = base64.b64encode(data).decode("ascii")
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
               temperature: float = 0, rb: rubric.Rubric | None = None,
               model: str | None = None) -> str:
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
    content.append({"type": "text", "text": build_prompt(rb)})

    payload = {
        "model": model or config.model_name,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 4000,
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
    data = None
    for attempt in range(3):
        try:
            with request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise GradingError(f"模型调用 HTTP {resp.status}")
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            # 只重试「没拿到响应」的调用：已拿到 JSON 的绝不重发。
            if attempt == 2:
                raise GradingError(f"模型接口连接失败：{exc}") from exc
            time.sleep(5 * (attempt + 1))
    assert data is not None
    try:
        return (data["choices"][0]["message"].get("content") or "").strip()
    except (KeyError, IndexError) as exc:
        raise GradingError(f"模型响应结构异常：{str(data)[:200]}") from exc


_POINT_PAIR = re.compile(r'"([Qq]?\d+(?:\.\d+)*)"\s*:\s*"(full|partial|none)"')


def parse_response(text: str) -> tuple[dict[str, str], dict[str, str], str]:
    """从模型输出里取 ``points`` / ``confidence`` / ``notes``。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0:
        raise GradingError(f"模型输出里没有 JSON 对象：{text[:200]}")
    if end <= start:
        # 连闭合的大括号都没有 = 输出被截断，按已写出的键值捡。
        salvaged = {m.group(1): m.group(2) for m in _POINT_PAIR.finditer(cleaned)}
        if len(salvaged) < 3:
            raise GradingError(f"模型输出被截断且捡不回得分点：{text[:200]}")
        data = {"points": salvaged, "confidence": {},
                "notes": "（输出被截断，按已解析部分判分）"}
        points = data.get("points")
        if not isinstance(points, dict) or not points:
            raise GradingError("模型输出缺少 points")
        return (
            {k: str(v).lower() for k, v in points.items()},
            {},
            str(data.get("notes") or ""),
        )
    try:
        data = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        # 输出被截断时（34 个得分点容易撞上输出上限）整段 JSON 不合法，
        # 但已经写出的 "编号": "档位" 仍然可信：用正则把完整的键值捡回来，
        # 缺的键交给上层按 missing_points 处理，不整份丢掉。
        salvaged = {m.group(1): m.group(2) for m in _POINT_PAIR.finditer(cleaned)}
        if len(salvaged) < 3:
            raise GradingError(f"模型输出不是合法 JSON：{exc}") from exc
        data = {"points": salvaged, "confidence": {},
                "notes": "（输出被截断，按已解析部分判分）"}

    points = data.get("points")
    if not isinstance(points, dict) or not points:
        raise GradingError("模型输出缺少 points")
    normalized: dict[str, str] = {}
    for key, value in points.items():
        grade = str(value).strip().lower()
        if grade not in (rubric.GRADE_FULL, rubric.GRADE_PARTIAL, rubric.GRADE_NONE):
            raise GradingError(f"得分点 {key} 的档位非法：{value!r}")
        normalized[key] = grade
    raw_confidence = data.get("confidence")
    confidence = ({str(k): str(v) for k, v in raw_confidence.items()}
                  if isinstance(raw_confidence, dict) else {})
    return normalized, confidence, str(data.get("notes") or "")


def grade_pages(config: Config, images: list[Path],
                rb: rubric.Rubric | None = None) -> GradeResult:
    """判分一张或多张作答图（单轮）。"""
    scope = rb or rubric.DEFAULT
    # 细则必须进到 prompt 里：``_grade_once`` 只负责对照打分，
    # call 不带上 rb 的话模型收到的是内置默认细则（S 编号），整份解析必然对不上。
    return _grade_once(config, images,
                       lambda cfg, imgs: call_model(cfg, imgs, rb=scope), scope)


def _grade_once(config: Config, images: list[Path],
                call: Callable[[Config, list[Path]], str],
                rb: rubric.Rubric | None = None) -> GradeResult:
    """一次独立判分。``call`` 可注入，测试因此不联网、不需要凭据。"""
    text = call(config, images)
    points, confidence, notes = parse_response(text)
    scope = rb or rubric.DEFAULT
    raw = scope.raw_score(points)
    return GradeResult(
        points=points,
        confidence=confidence,
        raw_total=raw,
        final_score=scope.map_to_target(raw),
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
    "point_tie",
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
                   retries: int = 1,
                   rb: rubric.Rubric | None = None,
                   models: Sequence[str] | None = None,
                   tiebreak_on_tie: bool = True) -> RepeatedGradeResult:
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
    scope = rb or rubric.DEFAULT
    graded: list[GradeResult] = []
    failures: list[RunFailure] = []
    for run_index in range(1, runs + 1):
        # 第 i 轮用第 i 个模型：两轮分别由不同模型独立判，一致才算稳。
        model_name = models[run_index - 1] if models and run_index <= len(models) else None
        run_call = call or (lambda cfg, imgs, name=model_name:  # noqa: E731
                            call_model(cfg, imgs, rb=scope, model=name))
        attempt = 0
        while True:
            attempt += 1
            try:
                result = _grade_once(config, images, run_call, scope)
                # 记下这一轮实际用的模型：两轮口径要靠它认出「权威模型那一轮」。
                result.model = model_name or config.model_name
                graded.append(result)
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

    def _reasons() -> tuple[set[str], list]:
        found: set[str] = set()
        if len(graded) < MIN_STABILITY_RUNS:
            found.add("insufficient_runs")
        if failures:
            found.add("unparseable_output")
        expected_questions = scope.questions
        expected_points = [p.id for p in scope.points]
        for result in graded:
            if any(point_id not in result.points for point_id in expected_points):
                found.add("missing_points")
            if set(result.confidence) != expected_questions:
                found.add("question_set_mismatch")
            if result.low_confidence:
                found.add("low_confidence")
        found_disagreements = report.find_point_disagreements([r.points for r in graded])
        if found_disagreements and "missing_points" not in found:
            found.add("point_disagreement")
        return found, list(found_disagreements)

    found, disagreements = _reasons()

    # 两轮出现逐点分歧时补一轮：1-1 取不到多数，加一轮就有 2/3 的依据了。
    # 只在「本来会作废」的份上多打一次，不影响两轮就一致的多数份。
    if tiebreak_on_tie and "point_disagreement" in found and len(graded) < 3:
        model_name = models[-1] if models else None
        extra_call = call or (lambda cfg, imgs, name=model_name:  # noqa: E731
                              call_model(cfg, imgs, rb=scope, model=name))
        try:
            graded.append(_grade_once(config, images, extra_call, scope))
        except Exception as exc:  # noqa: BLE001 - 补一轮失败就按原结论作废
            failures.append(RunFailure(run=len(graded) + 1, attempt=1,
                                       kind="output", error=f"{type(exc).__name__}: {exc}"))
        found, disagreements = _reasons()

    return RepeatedGradeResult(
        runs=graded,
        failures=failures,
        reasons=[reason for reason in REPEAT_REASON_ORDER if reason in found],
        disagreements=disagreements,
    )


# --------------------------------------------------------------------------- #
# 稳定性口径 → 最终判分结论
# --------------------------------------------------------------------------- #

#: ``unanimous``：三轮逐点必须完全一致（初始口径，最保守）。
#: ``majority``：逐点取多数，要求至少 2/3 一致；1-1-1 的三方分歧仍判不可写。
CONSISTENCY_POLICIES = ("unanimous", "majority", "two_round_avg")

#: 两轮口径（默认）：分数差在这个值以内取平均，超过就以权威模型那一轮为准。
TWO_ROUND_GAP = 5
#: 权威模型。qwen3.6-flash 实测把一份满分判成 80，不能当权威；plus 与 max 的差在 1–5 分内。
AUTHORITY_MODEL = "qwen3.7-plus"


@dataclass
class Judgement:
    """一次重复判分的最终结论：要写的分、以及为什么不能写。"""

    points: dict[str, str]
    confidence: dict[str, str]
    raw_total: float
    final_score: int
    blocking: list[str]          # 非空 ⇒ 不可自动写分
    minority: list[str]          # 多数口径下少数派得分点（写分后仍要留痕）

    @property
    def auto_writable(self) -> bool:
        return not self.blocking


def _decide_two_round_avg(outcome: RepeatedGradeResult,
                         scope: rubric.Rubric) -> Judgement:
    """两轮口径（默认）：分数差 ≤ ``TWO_ROUND_GAP`` 取平均，超过以 ``AUTHORITY_MODEL`` 为准。

    为什么允许这样：写出去的是最终分。两轮只差一两分时，平均更接近「两个独立
    判分者的共识」；差到 5 分以上就说明两边看到的不是同一份答案，这时不猜，直接
    采用更稳的那个模型的结论。逐点档位不一致只留痕，不再阻止写分。
    """
    runs = list(outcome.runs)
    expected_points = [p.id for p in scope.points]
    usable = [run for run in runs
              if all(point_id in run.points for point_id in expected_points)]

    if len(usable) < 2:
        blocking = ["unparseable_output"] if (not usable and outcome.failures) \
            else ["insufficient_runs"]
        representative = outcome.representative
        return Judgement(
            points=dict(representative.points) if representative else {},
            confidence=dict(representative.confidence) if representative else {},
            raw_total=representative.raw_total if representative else 0.0,
            final_score=outcome.final_score if outcome.final_score is not None else 0,
            blocking=blocking,
            minority=list(outcome.disagreements),
        )

    first, second = usable[0], usable[1]
    gap = abs(first.final_score - second.final_score)
    authority = next((run for run in usable
                      if getattr(run, "model", "") == AUTHORITY_MODEL), second)

    if gap > TWO_ROUND_GAP:
        chosen = authority
        final_score = authority.final_score
    else:
        final_score = int((first.final_score + second.final_score) / 2 + 0.5)
        chosen = min(usable, key=lambda run: abs(run.final_score - final_score))

    confidence = dict(chosen.confidence)
    for run in usable:
        for question, value in run.confidence.items():
            confidence.setdefault(question, value)

    return Judgement(
        points=dict(chosen.points),
        confidence=confidence,
        raw_total=chosen.raw_total,
        final_score=final_score,
        blocking=[],
        minority=list(outcome.disagreements),
    )


def decide(outcome: RepeatedGradeResult, *, policy: str = "two_round_avg",
           rb: rubric.Rubric | None = None) -> Judgement:
    """把重复判分聚合成「写什么分 / 能不能写」。

    ``two_round_avg``（默认，见 :func:`_decide_two_round_avg`）：两轮分数差 ≤5 取平均，
    超过以权威模型为准，逐点分歧只留痕。

    ``majority``：模型对个别得分点的档位有抖动，三次里两次一致通常说明这个点判得稳；
    三方各说各话的 1-1-1 没有多数，照样不可写。分数由**多数派得分点重新累加**得出，
    而不是照抄某一轮——否则写的分和留痕的得分点对不上。
    """
    if policy not in CONSISTENCY_POLICIES:
        raise ValueError(f"未知一致性口径：{policy!r}")
    scope = rb or rubric.DEFAULT
    runs = list(outcome.runs)
    blocking: list[str] = []

    if policy == "two_round_avg":
        return _decide_two_round_avg(outcome, scope)

    if policy == "unanimous" or not runs:
        representative = outcome.representative
        return Judgement(
            points=dict(representative.points) if representative else {},
            confidence=dict(representative.confidence) if representative else {},
            raw_total=representative.raw_total if representative else 0.0,
            final_score=outcome.final_score if outcome.final_score is not None else 0,
            blocking=list(outcome.reasons),
            minority=list(outcome.disagreements),
        )

    # 多数口径：缺轮次、漏得分点、题号集合不符这类「结构性问题」仍然不可写；
    # 只有「逐点档位不一致」由多数派吸收。
    if len(runs) < MIN_STABILITY_RUNS:
        blocking.append("insufficient_runs")
    if outcome.failures:
        blocking.append("unparseable_output")
    expected_points = [p.id for p in scope.points]
    expected_questions = scope.questions
    for run in runs:
        if any(point_id not in run.points for point_id in expected_points):
            blocking.append("missing_points")
        # 把握度缺项不单独判死：学生跳过某题时模型常常不写这一题的把握度，
        # 得分点覆盖（missing_points）才是「读没读全」的硬判据。

    points: dict[str, str] = {}
    minority: list[str] = []
    ties: list[str] = []
    for point in scope.points:
        values = [run.points.get(point.id, "") for run in runs]
        counts = Counter(values)
        winner, count = counts.most_common(1)[0]
        if count < 2:
            ties.append(point.id)
            continue
        points[point.id] = winner
        if len(counts) > 1:
            minority.append(point.id)

    confidence: dict[str, str] = {}
    for question in sorted(scope.questions):
        values = [run.confidence.get(question, "") for run in runs]
        winner, _ = Counter(values).most_common(1)[0]
        confidence[question] = winner

    if ties:
        blocking.append("point_tie")
    # 把握度按多数派算：三轮里只有一轮说「低」更像噪声（题多时尤其如此），
    # 两轮说低才说明这个词模型自己反复不确定。单轮的「低」仍留在 minor 证据里。
    if any(value == "低" for value in confidence.values()):
        blocking.append("low_confidence")

    raw_total = scope.raw_score(points) if not ties else 0.0
    final_score = scope.map_to_target(raw_total) if not ties else 0
    return Judgement(
        points=points,
        confidence=confidence,
        raw_total=raw_total,
        final_score=final_score,
        blocking=[r for r in REPEAT_REASON_ORDER if r in set(blocking)] or blocking,
        minority=minority,
    )
