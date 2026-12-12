"""第5章第2次作业的评分细则与分数映射。

细则来源：``docs/scoring/ch5-hw2-rubric.md``。这里是它的可执行版本——
权重、得分点、三档取值与目标分区间映射都是**确定性函数**，不依赖班级统计量，
也不允许事后为凑均分调整。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

FULL_MARK = 100

# 三档：完全正确取满分，部分正确取半分，错误或缺失取 0。
GRADE_FULL = "full"
GRADE_PARTIAL = "partial"
GRADE_NONE = "none"

_GRADE_RATIO = {GRADE_FULL: 1.0, GRADE_PARTIAL: 0.5, GRADE_NONE: 0.0}


@dataclass(frozen=True)
class Point:
    id: str
    question: str
    description: str
    score: float


# 权重：19=10、22=30、24=15、28=30、30=15（合计 100）
POINTS: tuple[Point, ...] = (
    # 第 19 题（10）
    Point("S19.1", "19", "RIP 报文直接封装于 UDP", 3),
    Point("S19.2", "19", "OSPF 报文直接封装于 IP", 3),
    Point("S19.3", "19", "BGP 报文直接封装于 TCP", 3),
    Point("S19.4", "19", "三项齐全且无错配", 1),
    # 第 22 题（30）
    Point("S22.1", "22", "步骤①：C 的每条距离 +1 且下一跳记为 C", 6),
    Point("S22.2", "22", "表 (c) 六项数值全对 4/2/8/5/3/6", 4),
    Point("S22.3", "22", "步骤②：逐项比较的规则完整", 5),
    Point("S22.4", "22", "N1 = 4, C", 2),
    Point("S22.5", "22", "N2 = 2, F（等距保持原状）", 4),
    Point("S22.6", "22", "N3 = 8, C", 3),
    Point("S22.7", "22", "N4 = 5, C", 2),
    Point("S22.8", "22", "N5 = 1, D（更远保持原状）", 3),
    Point("S22.9", "22", "N6 = 6, C（新增条目）", 1),
    # 第 24 题（15）
    Point("S24.1", "24", "检测依据是 AS-PATH 属性", 4),
    Point("S24.2", "24", "AS-PATH 记录完整 AS 序列", 3),
    Point("S24.3", "24", "收到含自身 AS 号的路由即判无效", 5),
    Point("S24.4", "24", "结论：据此检测并避免环路", 3),
    # 第 28 题（30）
    Point("S28.1", "28", "(1) R2 与 R3 都需开启 NAT", 4),
    Point("S28.2", "28", "(1) R2 静态映射 203.10.2.2:80 ↔ 192.168.1.2:80", 7),
    Point("S28.3", "28", "(2) H2 发出：源 192.168.1.2", 3),
    Point("S28.4", "28", "(2) H2 发出：目的 203.10.2.2", 3),
    Point("S28.5", "28", "(2) 经 R3 后：源 203.10.2.6", 5),
    Point("S28.6", "28", "(2) 经 R3 后：目的 203.10.2.2", 3),
    Point("S28.7", "28", "(2) 经 R2 后：源 203.10.2.6", 2),
    Point("S28.8", "28", "(2) 经 R2 后：目的 192.168.1.2", 3),
    # 第 30 题（15）
    Point("S30.1", "30", "入口加标记、域内按标记交换", 4),
    Point("S30.2", "30", "入口决定域内转发路径＝显式路由", 4),
    Point("S30.3", "30", "标记与 FEC 一一对应，可按多字段定义 FEC", 4),
    Point("S30.4", "30", "结论：自定义 FEC 分配标记＝流量工程", 3),
)

POINT_INDEX = {p.id: p for p in POINTS}

# 目标分区间：正常有效作业 75–98，空白/答非所问可低于 75。
BAND_LOW = 75
BAND_HIGH = 98
R_THRESHOLD = 0.30


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def map_to_target(raw_total: float, full_mark: float = FULL_MARK) -> int:
    """原始得分（0–``full_mark``）→ 目标分区间分数（整数 0–100）。

    分段函数，只取决于作答质量：

        若 r < 0.30 : S = clamp(floor(75 * r / 0.30), 0, 74)
        否则        : S = clamp(round(75 + 23 * (r - 0.30) / 0.70), 75, 98)

    其中 ``r = raw_total / full_mark``。r=0.30 → 75，r=1.00 → 98，在 r=0.30 处连续。
    **不引入任何班级统计量**，因此不可能为凑均分而调分。
    """
    import math

    r = _clamp(float(raw_total) / float(full_mark), 0.0, 1.0)
    if r < R_THRESHOLD:
        return int(_clamp(math.floor(BAND_LOW * r / R_THRESHOLD), 0, BAND_LOW - 1))
    return int(_clamp(round(BAND_LOW + (BAND_HIGH - BAND_LOW) * (r - R_THRESHOLD)
                            / (1.0 - R_THRESHOLD)), BAND_LOW, BAND_HIGH))


def raw_score(grades: dict[str, str], points: tuple[Point, ...] = POINTS) -> float:
    """按得分点三档映射累加原始总分。

    ``grades`` 的键必须是得分点里的 id；缺项按「错误或缺失」计 0，这样模型漏输出
    某个得分点时是扣分而不是抛错。未知键直接报错，避免打分点串位。
    """
    index = {p.id for p in points}
    unknown = sorted(set(grades) - index)
    if unknown:
        raise ValueError(f"未知得分点：{', '.join(unknown)}")
    total = 0.0
    for point in points:
        grade = grades.get(point.id, GRADE_NONE)
        if grade not in _GRADE_RATIO:
            raise ValueError(f"得分点 {point.id} 的档位非法：{grade!r}")
        total += point.score * _GRADE_RATIO[grade]
    return total


def score_submission(grades: dict[str, str]) -> int:
    """得分点档位 → 平台要写的最终整数分。"""
    return map_to_target(raw_score(grades))


# --------------------------------------------------------------------------- #
# 按作业取评分细则
# --------------------------------------------------------------------------- #

SCOPE_DIR = Path(__file__).resolve().parent / "rubrics"


class RubricNotFound(RuntimeError):
    """这次作业还没有评分细则。宁可不判，也不拿别的细则去打分。"""


@dataclass(frozen=True)
class Rubric:
    """一次作业的评分细则：得分点集合、满分、以及分数映射。"""

    work_id: str
    title: str
    points: tuple[Point, ...]
    full_mark: float = FULL_MARK

    @property
    def questions(self) -> set[str]:
        return {p.question for p in self.points}

    def raw_score(self, grades: dict[str, str]) -> float:
        return raw_score(grades, self.points)

    def map_to_target(self, raw_total: float) -> int:
        return map_to_target(raw_total, self.full_mark)

    def score(self, grades: dict[str, str]) -> int:
        return self.map_to_target(self.raw_score(grades))


def _builtin_default() -> Rubric:
    return Rubric(work_id="59281099", title="第5章第2次作业", points=POINTS,
                  full_mark=FULL_MARK)


#: 内置细则：第5章第2次作业（手写作答、29 个得分点）。
DEFAULT = _builtin_default()


def load(work_id: str | None) -> Rubric:
    """取某次作业的细则。

    细则以 JSON 落 ``src/xzp/rubrics/<workId>.json``；没有就抛
    :class:`RubricNotFound`——用别的作业的细则打分，比不判危险得多。
    """
    if not work_id or str(work_id) == DEFAULT.work_id:
        return DEFAULT
    path = SCOPE_DIR / f"{work_id}.json"
    if not path.exists():
        raise RubricNotFound(f"作业 {work_id} 还没有评分细则：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    points = tuple(
        Point(str(item["id"]), str(item["question"]), str(item["description"]),
              float(item["score"]))
        for item in data["points"]
    )
    return Rubric(work_id=str(data.get("work_id") or work_id),
                  title=str(data.get("title") or ""), points=points,
                  full_mark=float(data.get("full_score") or FULL_MARK))


def supported() -> set[str]:
    """当前有细则的作业 id（内置的一份 + 目录里的 JSON）。"""
    ids = {DEFAULT.work_id}
    if SCOPE_DIR.exists():
        ids |= {path.stem for path in SCOPE_DIR.glob("*.json")}
    return ids
