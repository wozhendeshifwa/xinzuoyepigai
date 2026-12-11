"""试运行报告与异常清单。

两个输出刻意分开：

* **报告**：每份作答的逐题得分、原始分、最终分、把握度。只给人看总览。
* **异常清单**：只列需要人去学习通页面处理的那些，带平台定位与原因。

两者都不写 Excel（地图明确「不生成 Excel 复核表」），都用 Markdown + JSON。
报告里不出现姓名与学号：定位只用 ``answerId``，人凭它回平台查。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

# 异常原因 -> 人需要做什么。清单不只报错，还要给出下一步。
REASON_GUIDE: dict[str, str] = {
    "no_attachment": "作答区没有附件：只点了提交没传文件，或已撤回。去平台确认后打回。",
    "no_objectid": "附件 iframe 里取不到 objectid：页面结构可能变了，需要人工看一眼。",
    "attachment_unreadable": "附件下载或校验失败（非 PDF / 字节数不符 / 0 页）。让学重传或人工下载检查。",
    "possible_missing_page": "页数明显少于题目量，疑似漏页。人工核对是否需要打回。",
    "low_confidence": "模型对某题把握为「低」。人工判这份。",
    "point_disagreement": "三次重复判分的得分点档位不一致。人工判这份。",
    "unparseable_output": "模型输出不是合法 JSON 或缺少得分点。可重跑一次；仍失败则人工。",
    "score_out_of_range": "算出的分越界。检查评分细则或模型输出。",
    "no_submission_content": "整份空白。不写分。",
    "off_topic": "与五题考点零对应。不写分。",
}


@dataclass
class GradedItem:
    """一份作答的判分结果。``answer_id`` 是平台定位，姓名学号不进来。"""

    answer_id: str
    work_id: str
    points: dict[str, str] = field(default_factory=dict)
    raw_total: float | None = None
    final_score: int | None = None
    confidence: dict[str, str] = field(default_factory=dict)
    pages: int = 0

    @property
    def low_confidence(self) -> bool:
        return any(v == "低" for v in self.confidence.values())


@dataclass
class ExceptionEntry:
    answer_id: str
    work_id: str
    stage: str          # ingest | render | grade | reconcile
    reason: str
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "answer_id": self.answer_id,
            "work_id": self.work_id,
            "stage": self.stage,
            "reason": self.reason,
            "guide": REASON_GUIDE.get(self.reason, "未分类异常，人工判断。"),
            "detail": self.detail,
        }


def find_point_disagreements(runs: Sequence[dict[str, str]]) -> list[str]:
    """多次判分里档位不一致的得分点。

    只看最终分不够：映射会压缩差异（实测出现过最终分一致但点级不同）。
    """
    if len(runs) < 2:
        return []
    keys = set()
    for run in runs:
        keys |= set(run)
    unstable = []
    for key in sorted(keys):
        values = {run.get(key) for run in runs}
        if len(values) > 1:
            unstable.append(key)
    return unstable


def build_report(items: Iterable[GradedItem], exceptions: Iterable[ExceptionEntry],
                 *, work_id: str, title: str = "试运行报告") -> str:
    """生成 Markdown 报告。写给人看，不写进仓库时由调用方决定。"""
    items = list(items)
    exceptions = list(exceptions)
    scored = [i for i in items if i.final_score is not None]

    lines = [f"# {title}", "", f"作业：`{work_id}`", ""]

    lines += ["## 总览", ""]
    lines.append(f"- 已判分：{len(scored)} 份")
    lines.append(f"- 异常：{len(exceptions)} 份")
    if scored:
        scores = sorted(i.final_score for i in scored)  # type: ignore[arg-type]
        lines.append(f"- 分数范围：{scores[0]} – {scores[-1]}")
        lines.append(f"- 中位数：{scores[len(scores) // 2]}")
        lines.append(f"- 平均分：{sum(scores) / len(scores):.1f}")
        lines.append("")
        lines.append("平均分只作观测，**不据此回头调整任何已算出的分数**。")
    lines.append("")

    if scored:
        lines += ["## 逐份结果", "",
                  "| 作答 | 页数 | 原始分 | 写分 | 低把握题 |",
                  "| --- | ---: | ---: | ---: | --- |"]
        for item in scored:
            low = ",".join(k for k, v in item.confidence.items() if v == "低") or "—"
            lines.append(
                f"| `{item.answer_id}` | {item.pages} | {item.raw_total} | "
                f"{item.final_score} | {low} |"
            )
        lines.append("")

    if exceptions:
        lines += ["## 异常清单", "",
                  "| 作答 | 阶段 | 原因 | 要怎么处理 | 细节 |",
                  "| --- | --- | --- | --- | --- |"]
        for entry in exceptions:
            guide = REASON_GUIDE.get(entry.reason, "未分类异常，人工判断。")
            detail = (entry.detail or "").replace("|", "/")[:120]
            lines.append(
                f"| `{entry.answer_id}` | {entry.stage} | `{entry.reason}` | "
                f"{guide} | {detail} |"
            )
        lines.append("")
    else:
        lines += ["## 异常清单", "", "无。", ""]

    lines += ["## 边界", "",
              "- 报告只含平台 `answerId` 与分数，不含姓名、学号与作答内容。",
              "- 本报告不构成写分授权；写分须单独授权并逐份回读对账。", ""]
    return "\n".join(lines)


def write_report(out_path: Path | str, markdown: str,
                 items: Iterable[GradedItem] | None = None,
                 exceptions: Iterable[ExceptionEntry] | None = None) -> Path:
    """落盘 Markdown，可选同时落一份 JSON 供程序读。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8")

    if items is not None or exceptions is not None:
        payload = {
            "items": [
                {
                    "answer_id": i.answer_id,
                    "work_id": i.work_id,
                    "pages": i.pages,
                    "raw_total": i.raw_total,
                    "final_score": i.final_score,
                    "confidence": i.confidence,
                    "points": i.points,
                }
                for i in (items or [])
            ],
            "exceptions": [e.to_dict() for e in (exceptions or [])],
        }
        out_path.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return out_path
