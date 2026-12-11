"""处理状态落盘：断点恢复与「不重复写分」的依据。

事实来源：``docs/adr/0002-batch-pacing-and-resume.md``（键与语义）、
``docs/adr/0003-exception-list-workflow.md``（清单只是呈现层，去重靠状态文件）。

本模块只做一件事：把「哪份作答、哪个提交版本、目前处理到哪一步」可靠地记在
``work_dir/state/<workId>.json`` 里，让进程重启后能按 ``answerId`` 找回结论。
它**不**碰平台、**不**碰网络，也**不**判断该不该写分——那是调用方的事。

几条刻意「宁可失败」的约定：

* 文件损坏、字段缺失、状态值不认识 ⇒ 抛 :class:`StateError` 并整批停止。
  ADR-0002 明确「不猜」：宁可人工看一眼，也不要因为读不懂状态而重复写分。
* 写文件先写临时文件再 ``os.replace``，避免断点处留下半截 JSON。
* 「已确认」指回读对账一致（见 :mod:`xzp.write` 的 ``reconcile()`` /
  ``WriteResult.confirmed``），不是「写请求返回了 200」。本模块只存这个结论，
  不自己下判定；接入时由调用方在回读一致后 ``record(..., status=CONFIRMED)``。
* 提交版本一变，旧的写分结论一律不能用（学生重交后旧分不代表当前作答）。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator, Mapping

# 处理状态。ADR-0002 只给了四种：未写 / 已写未确认 / 已确认 / 异常。
PENDING = "pending"        # 未写（或判分完成待写）
WRITTEN = "written"        # 写请求已发，尚未回读确认
CONFIRMED = "confirmed"    # 回读对账一致，可以跳过
EXCEPTION = "exception"    # 进异常清单，不自动重试写分
STATUSES = frozenset({PENDING, WRITTEN, CONFIRMED, EXCEPTION})

# Windows 上目标文件被读取时 os.replace 会短暂失败，重试次数按毫秒级累计。
# 80 次 × 5ms = 400ms，足以跨过一次 read_text 的窗口；仍是有界的，失败到底照旧抛错。
_REPLACE_ATTEMPTS = 80
_REPLACE_BACKOFF_S = 0.005


class StateError(RuntimeError):
    """状态文件不可读、不可解析、字段不合语义，或写入失败。"""


@dataclass(frozen=True)
class SubmissionVersion:
    """提交版本：平台 ``uploadTimeStamp`` + ``uploadEnc``。

    两个字段都来自批阅页隐藏字段。只要任一项变化就视为学生重交，
    旧的写分结论作废——因此相等性是**逐字段精确比较**，不做归一化猜测。
    """

    upload_time_stamp: str = ""
    upload_enc: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "upload_time_stamp", str(self.upload_time_stamp))
        object.__setattr__(self, "upload_enc", str(self.upload_enc))

    def to_dict(self) -> dict[str, str]:
        return {
            "upload_time_stamp": self.upload_time_stamp,
            "upload_enc": self.upload_enc,
        }

    @classmethod
    def from_dict(cls, raw: object) -> "SubmissionVersion":
        if not isinstance(raw, Mapping):
            raise StateError(f"提交版本不是对象：{raw!r}")
        ts = raw.get("upload_time_stamp")
        enc = raw.get("upload_enc")
        if not isinstance(ts, str) or not isinstance(enc, str):
            raise StateError(f"提交版本缺少 upload_time_stamp / upload_enc：{raw!r}")
        return cls(ts, enc)


@dataclass(frozen=True)
class Record:
    """一份作答在某个提交版本上的处理结论。"""

    answer_id: str
    version: SubmissionVersion
    status: str
    target_score: int | None = None
    updated_at: str = ""
    note: str = ""
    # 判分轮次摘要等自由字段：判分侧的东西放这里，本模块只负责原样持久化。
    detail: Mapping[str, object] = field(default_factory=dict)

    @property
    def confirmed(self) -> bool:
        return self.status == CONFIRMED

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "version": self.version.to_dict(),
            "status": self.status,
            "updated_at": self.updated_at,
            "note": self.note,
            "detail": dict(self.detail),
        }
        if self.target_score is not None:
            payload["target_score"] = self.target_score
        return payload

    @classmethod
    def from_dict(cls, answer_id: str, raw: object) -> "Record":
        if not isinstance(raw, Mapping):
            raise StateError(f"{answer_id} 的记录不是对象：{raw!r}")
        for key in ("version", "status", "updated_at"):
            if key not in raw:
                raise StateError(f"{answer_id} 的记录缺少字段 {key}")
        status = raw["status"]
        if status not in STATUSES:
            raise StateError(f"{answer_id} 的状态值非法：{status!r}")
        target = raw.get("target_score")
        if target is not None:
            if isinstance(target, bool) or not isinstance(target, int):
                raise StateError(f"{answer_id} 的目标分不是整数：{target!r}")
            if not 0 <= target <= 100:
                raise StateError(f"{answer_id} 的目标分越界：{target}")
        note = raw.get("note", "")
        if not isinstance(note, str):
            raise StateError(f"{answer_id} 的 note 不是字符串：{note!r}")
        detail = raw.get("detail", {})
        if not isinstance(detail, Mapping):
            raise StateError(f"{answer_id} 的 detail 不是对象：{detail!r}")
        updated_at = raw["updated_at"]
        if not isinstance(updated_at, str):
            raise StateError(f"{answer_id} 的 updated_at 不是字符串：{updated_at!r}")
        return cls(
            answer_id=str(answer_id),
            version=SubmissionVersion.from_dict(raw["version"]),
            status=str(status),
            target_score=target,
            updated_at=updated_at,
            note=note,
            detail=dict(detail),
        )


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _replace_with_retry(tmp: Path, path: Path) -> None:
    """``os.replace``，在 Windows 上对「目标正被读」做有界重试。

    Windows 上 ``os.replace`` 要求目标文件没被别的进程以不共享删除的方式打开，
    而 Python 的 ``open()`` 正是这种打开方式。于是「有人正在读状态文件」会让
    替换以 ``PermissionError`` 失败——这不是数据冲突，只是读取窗口尚未关闭。
    重试很短（累计最多几十毫秒），失败到底仍然抛错：写不进去就该停，不能假装成功。
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_BACKOFF_S)


def _dumps(payload: object) -> str:
    """状态文件的唯一序列化口径：UTF-8 中文不转义、缩进两格。"""
    try:
        return json.dumps(payload, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as exc:
        raise StateError(f"状态内容无法序列化成 JSON：{exc}") from exc


class BatchState:
    """一份作业的处理状态：``work_dir/state/<workId>.json``。

    构造即加载。文件不存在 ⇒ 全新状态（首次运行是正常情况）；文件存在但读不懂
    ⇒ :class:`StateError`，绝不静默重建——重建等于把「已确认」全部忘掉，
    下次运行就可能重复写分。
    """

    def __init__(self, work_dir: Path | str, work_id: str) -> None:
        self.work_dir = Path(work_dir)
        self.work_id = str(work_id)
        self._records: dict[str, Record] = {}
        self._history: dict[str, list[Record]] = {}
        self._load()

    @property
    def path(self) -> Path:
        return self.work_dir / "state" / f"{self.work_id}.json"

    # -- 读 ----------------------------------------------------------------- #

    def get(self, answer_id: str, version: SubmissionVersion) -> Record | None:
        """按 ``answerId`` + 提交版本精确取记录。

        版本对不上 ⇒ 返回 ``None``：旧结论代表的是旧作答，不能用。
        """
        rec = self._records.get(str(answer_id))
        if rec is None or rec.version != version:
            return None
        return rec

    def stored(self, answer_id: str) -> Record | None:
        """该作答现存的记录，不比较版本。

        用于发现「版本变了但旧版本写过分」——ADR-0002 把这种情况列为整批不可用，
        要交人决定，所以不能因为版本不匹配就把证据藏起来。
        """
        return self._records.get(str(answer_id))

    def should_skip(self, answer_id: str, version: SubmissionVersion) -> bool:
        """只有「已确认」且版本相同才跳过。

        返回 ``True`` 意味着这份作答已经写分并回读一致，再做一次就是重复写分。
        """
        rec = self.get(answer_id, version)
        return bool(rec and rec.confirmed)

    def superseded(self, answer_id: str) -> tuple[Record, ...]:
        """该作答被版本变化作废掉的旧记录，按时间先后。

        ADR-0002 把「同一份作答提交版本变了且已写过旧版本」列为**整批不可用**：
        是否覆盖旧分（可能是人工改过的）要人决定。因此作废不是删除——证据留着。
        """
        return tuple(self._history.get(str(answer_id), ()))

    def records(self) -> tuple[Record, ...]:
        return tuple(self._records[key] for key in sorted(self._records))

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[Record]:
        return iter(self.records())

    # -- 写 ----------------------------------------------------------------- #

    def record(self, answer_id: str, version: SubmissionVersion, *,
               status: str, target_score: int | None = None, note: str = "",
               detail: Mapping[str, object] | None = None) -> Record:
        """写入/更新一份作答的结论并落盘。

        落盘失败时内存状态一起回滚并抛 :class:`StateError`：调用方看到异常就该停，
        绝不能因为「内存里已经有了」而继续往下写分。
        """
        if status not in STATUSES:
            raise StateError(f"状态值非法：{status!r}")
        rec = Record(
            answer_id=str(answer_id),
            version=version,
            status=status,
            target_score=target_score,
            updated_at=_now(),
            note=note,
            detail=dict(detail or {}),
        )
        # 先探一次序列化：detail 里混进不可 JSON 化的东西要在这里暴露，
        # 而不是在 save 中途才发现（那时文件可能已被动过）。
        _dumps(rec.to_dict())

        old = self._records.get(rec.answer_id)
        old_history = list(self._history.get(rec.answer_id, ()))
        if old is not None and old.version != rec.version:
            self._history.setdefault(rec.answer_id, []).append(old)
        self._records[rec.answer_id] = rec
        try:
            self.save()
        except BaseException:
            if old is None:
                self._records.pop(rec.answer_id, None)
            else:
                self._records[rec.answer_id] = old
            if old_history:
                self._history[rec.answer_id] = old_history
            else:
                self._history.pop(rec.answer_id, None)
            raise
        return rec

    def save(self) -> Path:
        """落盘。

        先整份序列化，再写临时文件、``os.replace`` 覆盖目标：任何一步失败都不会
        让目标文件变成半截，读的一方要么看到旧版本、要么看到新版本。
        """
        payload = {
            "work_id": self.work_id,
            "saved_at": _now(),
            "records": {aid: rec.to_dict() for aid, rec in sorted(self._records.items())},
            "superseded": {
                aid: [rec.to_dict() for rec in recs]
                for aid, recs in sorted(self._history.items())
            },
        }
        text = _dumps(payload) + "\n"

        path = self.path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
        except OSError as exc:
            raise StateError(f"状态文件 {path} 无法创建临时文件：{exc}") from exc

        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_with_retry(tmp, path)
        except BaseException as exc:
            tmp.unlink(missing_ok=True)
            if isinstance(exc, OSError):
                raise StateError(f"状态文件 {path} 写入失败：{exc}") from exc
            raise
        return path

    # -- 内部 ---------------------------------------------------------------- #

    def _load(self) -> None:
        path = self.path
        if not path.exists():
            return
        # Windows 上写方 os.replace 的瞬间，读方可能短暂拿到 PermissionError。
        # 这是原子替换的正常窗口，不是文件损坏——重试到窗口结束。
        text = ""
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                text = path.read_text(encoding="utf-8-sig")
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_BACKOFF_S)
        try:
            raw = json.loads(text)
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
            raise StateError(f"状态文件 {path} 不是合法 JSON：{exc}") from exc
        if not isinstance(raw, Mapping):
            raise StateError(f"状态文件 {path} 顶层不是对象")
        if "records" not in raw:
            raise StateError(f"状态文件 {path} 缺少 records")
        stored_work_id = raw.get("work_id")
        if stored_work_id is not None and str(stored_work_id) != self.work_id:
            raise StateError(
                f"状态文件 {path} 记的是作业 {stored_work_id}，不是 {self.work_id}"
            )
        records = raw["records"]
        if not isinstance(records, Mapping):
            raise StateError(f"状态文件 {path} 的 records 不是对象")
        self._records = {}
        self._history = {}
        for answer_id, rec_raw in records.items():
            rec = Record.from_dict(str(answer_id), rec_raw)
            self._records[rec.answer_id] = rec
        old_raw = raw.get("superseded", {})
        if not isinstance(old_raw, Mapping):
            raise StateError(f"状态文件 {path} 的 superseded 不是对象")
        for answer_id, items in old_raw.items():
            if not isinstance(items, list):
                raise StateError(f"{answer_id} 的 superseded 不是数组")
            self._history[str(answer_id)] = [
                Record.from_dict(str(answer_id), item) for item in items
            ]
