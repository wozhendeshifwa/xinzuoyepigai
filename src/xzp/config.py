"""配置读取。

所有平台特定标识（课程、班级、cpi、浏览器实例）都放在仓库根目录的
``config.local.json`` 里，该文件已被 ``.gitignore`` 排除。代码与测试里不出现
任何真实课程号、真实 objectid 或学生数据。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.local.json"
DEFAULT_WORK_DIR = REPO_ROOT / "work.local"

_REQUIRED = ("course_id", "clazz_id", "cpi")


class ConfigError(RuntimeError):
    """配置缺失或不可用。"""


@dataclass(frozen=True)
class Config:
    course_id: str
    clazz_id: str
    cpi: str
    work_dir: Path
    browser_instance: str | None = None
    model_base_url: str = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    model_name: str = "qwen3.7-plus"
    model_api_key: str | None = None
    # 外发白名单：只有落在这些目录里的图片才允许发给外部模型。空 = 一张都不发。
    # 这是「失败关闭」的防误发闸门，不是数据分类器：目录里的东西仍可能是学生作答，
    # 加目录并不等于获得外发授权（见 ADR-0006）。
    egress_allowlist: tuple[Path, ...] = ()

    @property
    def work_list_url(self) -> str:
        """课程作业列表页。

        真实形态（2026-12 落盘核对）::

            https://mooc2-ans.chaoxing.com/mooc2-ans/work/list
                ?courseid=…&clazzid=…&cpi=…
        """
        base = "https://mooc2-ans.chaoxing.com/mooc2-ans/work/list"
        return (
            f"{base}?courseid={self.course_id}&clazzid={self.clazz_id}"
            f"&cpi={self.cpi}"
        )

    @property
    def review_work_url(self) -> str:
        base = "https://mooc2-ans.chaoxing.com/mooc2-ans/work/library/review-work"
        return (
            f"{base}?courseid={self.course_id}&clazzid={self.clazz_id}"
            "&workId={work_id}&workAnswerId={answer_id}"
            "&groupId=0&from=&sort=0&order=0&status=0&pages=1&size=20&topicid=0"
        )

    @property
    def mark_list_url(self) -> str:
        base = "https://mooc2-ans.chaoxing.com/mooc2-ans/work/mark-list"
        return (
            f"{base}?courseid={self.course_id}&clazzid={self.clazz_id}"
            "&workid={work_id}&submit=true&status=0"
            f"&cpi={self.cpi}&evaluation=0&groupId=0&sort=0&from=&topicid=0"
            "&order=0&pages=1&size={size}"
        )


def load_config(path: Path | str | None = None) -> Config:
    """读配置。缺文件或缺必填字段时抛出可读错误，而不是静默失败。"""
    path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not path.exists():
        raise ConfigError(
            f"缺少配置文件 {path}。请复制 config/config.local.example.json 为 "
            "config.local.json 并填入 course_id / clazz_id / cpi。"
        )
    try:
        # Windows 上的编辑器常写出带 BOM 的 UTF-8，这里一并接受。
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:  # pragma: no cover - 手工配置错误
        raise ConfigError(f"配置文件 {path} 不是合法 JSON：{exc}") from exc

    missing = [k for k in _REQUIRED if not str(raw.get(k, "")).strip()]
    if missing:
        raise ConfigError(f"配置文件 {path} 缺少必填字段：{', '.join(missing)}")

    work_dir = Path(raw.get("work_dir") or DEFAULT_WORK_DIR)
    if not work_dir.is_absolute():
        work_dir = REPO_ROOT / work_dir

    egress_allowlist = _parse_egress_allowlist(raw.get("egress_allowlist"), path)

    return Config(
        course_id=str(raw["course_id"]),
        clazz_id=str(raw["clazz_id"]),
        cpi=str(raw["cpi"]),
        work_dir=work_dir,
        browser_instance=raw.get("browser_instance") or None,
        model_base_url=raw.get("model_base_url") or Config.model_base_url,
        model_name=raw.get("model_name") or Config.model_name,
        model_api_key=raw.get("model_api_key") or None,
        egress_allowlist=egress_allowlist,
    )


def _parse_egress_allowlist(raw: object, config_path: Path) -> tuple[Path, ...]:
    """把配置里的目录列表解析成绝对路径。

    坏形状直接报错而不是忽略：静默丢弃一项白名单，会让用户以为已放行、
    实际仍被拒绝（或反过来），两种误解都危险。
    """
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ConfigError(
            f"配置文件 {config_path} 的 egress_allowlist 必须是字符串数组"
        )
    roots: list[Path] = []
    for item in raw:
        text = item.strip()
        if not text:
            raise ConfigError(
                f"配置文件 {config_path} 的 egress_allowlist 含空字符串"
            )
        root = Path(text)
        if not root.is_absolute():
            root = REPO_ROOT / root
        roots.append(root.resolve())
    return tuple(roots)
