"""判分：调用视觉模型，把作答图变成逐得分点档位。

只接受**教师侧材料或经授权的样本**图片。学生作答属敏感个人信息，是否可外发
必须由用户明确授权；本模块不做任何自动去身份，也不把「裁掉页首」当成去身份。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib import request

from . import rubric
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


def call_model(config: Config, images: list[Path], *, timeout: int = 300,
               temperature: float = 0) -> str:
    """一次独立调用。不复用对话，保证每次判分互不影响。"""
    if not config.model_api_key:
        raise GradingError("未配置 model_api_key；判分需要显式提供模型凭据。")
    content: list[dict[str, Any]] = []
    for i, path in enumerate(images, 1):
        content.append({"type": "text", "text": f"第 {i} 页："})
        content.append(_image_block(path))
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
    text = call_model(config, images)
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
