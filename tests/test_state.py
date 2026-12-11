"""状态落盘与断点恢复的离线单测。

期望值全部来自 ADR-0002（整批节奏、断点恢复）与 ADR-0003（清单只是呈现层）：

* 键是 ``answerId`` + 提交版本（``uploadTimeStamp`` + ``uploadEnc``）；
* 只有「已确认」且版本相同的记录才跳过；
* 版本一变，旧写分结论不得再用；
* 状态文件损坏或缺键就报错停机，不静默重建。

只通过公共接口观察行为：``state.BatchState``（含 ``should_skip``）与 ``state.StateError``，
不测私有 helper。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import state  # noqa: E402


def _version(ts: str = "1700000000000", enc: str = "beefdead") -> state.SubmissionVersion:
    """一份作答的提交版本：平台 ``uploadTimeStamp`` + ``uploadEnc``。"""
    return state.SubmissionVersion(ts, enc)


class _StateCase(unittest.TestCase):
    """每个用例一个空的 ``work_dir``，状态文件由被测代码自己建。"""

    work_id = "44444444"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work_dir = Path(self._tmp.name)

    def open_state(self) -> state.BatchState:
        return state.BatchState(self.work_dir, self.work_id)

    @property
    def state_path(self) -> Path:
        return self.work_dir / "state" / f"{self.work_id}.json"


class NewKeyTests(_StateCase):
    """新键：还没处理过的作答没有记录，读状态不该有副作用。"""

    def test_missing_state_file_is_an_empty_state(self):
        st = self.open_state()
        self.assertIsNone(st.get("33333333", _version()))
        self.assertFalse(st.should_skip("33333333", _version()))
        self.assertFalse(self.state_path.exists())

    def test_record_persists_to_work_dir_state_file(self):
        st = self.open_state()
        rec = st.record("33333333", _version(), status="pending")

        self.assertEqual(st.path, self.state_path)
        self.assertTrue(self.state_path.exists())
        self.assertEqual(rec.answer_id, "33333333")
        self.assertEqual(rec.version, _version())
        self.assertEqual(rec.status, "pending")
        self.assertIsNone(rec.target_score)
        self.assertEqual(rec.note, "")
        # ADR-0002 要求值里带时间戳；格式不限定，但必须能被解析回一个时刻。
        datetime.fromisoformat(rec.updated_at)

    def test_reload_sees_recorded_state(self):
        st = self.open_state()
        st.record("33333333", _version(), status="written",
                  target_score=88, note="第 1 轮")

        reloaded = self.open_state()
        rec = reloaded.get("33333333", _version())
        self.assertIsNotNone(rec)
        self.assertEqual(rec.status, "written")
        self.assertEqual(rec.target_score, 88)
        self.assertEqual(rec.note, "第 1 轮")
        self.assertEqual(len(reloaded), 1)


class VersionChangeTests(_StateCase):
    """学生重交：版本一变，旧的写分结论一律不能用（ADR-0002 断点恢复）。"""

    def test_old_version_never_skips_after_resubmission(self):
        st = self.open_state()
        old = _version("1700000000000", "beefdead")
        new = _version("1700000099999", "cafebabe")

        st.record("33333333", old, status=state.CONFIRMED, target_score=88)
        self.assertTrue(st.should_skip("33333333", old))

        self.assertFalse(st.should_skip("33333333", new))
        self.assertIsNone(st.get("33333333", new))
        self.assertEqual(len(st), 1)  # 查询不作废、也不新增记录

    def test_recording_a_new_version_supersedes_the_old_one(self):
        st = self.open_state()
        old = _version("1700000000000", "beefdead")
        new = _version("1700000099999", "cafebabe")
        st.record("33333333", old, status=state.CONFIRMED, target_score=88)

        st.record("33333333", new, status=state.PENDING, target_score=90)

        # 旧结论不再是「当前记录」，但仍留作证据（ADR-0002：写过的旧版本要交人决定）。
        self.assertIsNone(st.get("33333333", old))
        self.assertEqual(st.get("33333333", new).target_score, 90)
        self.assertEqual(len(st), 1)
        self.assertEqual([r.version for r in st.superseded("33333333")], [old])

        reloaded = self.open_state()
        self.assertFalse(reloaded.should_skip("33333333", old))
        self.assertEqual(reloaded.get("33333333", new).status, state.PENDING)
        self.assertEqual([r.version for r in reloaded.superseded("33333333")], [old])

    def test_same_version_keeps_a_single_record(self):
        st = self.open_state()
        v = _version()
        st.record("33333333", v, status=state.PENDING)
        st.record("33333333", v, status=state.WRITTEN, target_score=88)

        self.assertEqual(len(st), 1)
        self.assertEqual(st.get("33333333", v).status, state.WRITTEN)
        self.assertEqual(st.superseded("33333333"), ())


class SkipTests(_StateCase):
    """只有「已确认」才跳过。其余三种状态都要继续处理，但处置不同。"""

    def test_pending_and_written_do_not_skip(self):
        for status in (state.PENDING, state.WRITTEN):
            with self.subTest(status=status):
                st = self.open_state()
                st.record("33333333", _version(), status=status,
                          target_score=88, note="第 1 轮")
                self.assertFalse(st.should_skip("33333333", _version()))

    def test_exception_does_not_skip_and_stays_visible(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.EXCEPTION,
                  target_score=88, note="readback_score_mismatch")

        self.assertFalse(st.should_skip("33333333", _version()))
        # 不自动重试写分：调用方需要看到原因，而不是把异常当成没处理过。
        rec = st.get("33333333", _version())
        self.assertEqual(rec.status, state.EXCEPTION)
        self.assertEqual(rec.note, "readback_score_mismatch")
        self.assertEqual(rec.target_score, 88)

    def test_confirmed_skips_and_survives_reload(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.CONFIRMED, target_score=88)

        self.assertTrue(st.should_skip("33333333", _version()))
        self.assertTrue(self.open_state().should_skip("33333333", _version()))

    def test_confirmed_for_one_answer_does_not_skip_another(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.CONFIRMED, target_score=88)

        self.assertFalse(st.should_skip("33333334", _version()))
        self.assertFalse(st.should_skip("33333333", _version("1700000099999")))

    def test_invalid_status_is_rejected(self):
        st = self.open_state()
        with self.assertRaises(state.StateError):
            st.record("33333333", _version(), status="done")


class CorruptFileTests(_StateCase):
    """状态文件读不懂就停机报错，不静默重建（ADR-0002「不猜」）。"""

    def _write_state(self, text: str) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(text, encoding="utf-8")

    def _assert_still_corrupt(self, original: str) -> None:
        # 报错后不得覆盖成空状态：那等于把「已确认」全忘掉。
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), original)

    def test_unparseable_json_raises(self):
        original = '{"records": {"33333333": '
        self._write_state(original)
        with self.assertRaises(state.StateError):
            self.open_state()
        self._assert_still_corrupt(original)

    def test_empty_file_raises(self):
        self._write_state("")
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_top_level_not_an_object_raises(self):
        self._write_state("[]")
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_missing_records_key_raises(self):
        self._write_state('{"work_id": "44444444"}')
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_record_missing_status_raises(self):
        self._write_state(json.dumps({
            "work_id": self.work_id,
            "records": {"33333333": {
                "version": {"upload_time_stamp": "1", "upload_enc": "a"},
                "updated_at": "2026-12-11T22:00:00+08:00",
            }},
        }))
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_unknown_status_value_raises(self):
        self._write_state(json.dumps({
            "work_id": self.work_id,
            "records": {"33333333": {
                "version": {"upload_time_stamp": "1", "upload_enc": "a"},
                "status": "skipped",
                "updated_at": "2026-12-11T22:00:00+08:00",
            }},
        }))
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_state_file_for_another_work_id_raises(self):
        self._write_state(json.dumps({
            "work_id": "55555555",
            "records": {},
        }))
        with self.assertRaises(state.StateError):
            self.open_state()

    def test_corrupt_file_stops_the_batch_even_after_other_records_load(self):
        # 一条好记录 + 一条坏记录：仍然整批报错，不能只加载好的那半。
        self._write_state(json.dumps({
            "work_id": self.work_id,
            "records": {
                "33333333": {
                    "version": {"upload_time_stamp": "1", "upload_enc": "a"},
                    "status": "confirmed",
                    "updated_at": "2026-12-11T22:00:00+08:00",
                },
                "33333334": {"status": "confirmed"},
            },
        }))
        with self.assertRaises(state.StateError) as ctx:
            self.open_state()
        self.assertIn("33333334", str(ctx.exception))


class AtomicWriteTests(_StateCase):
    """原子写：断在写入中间不能留下半截文件（ADR-0002 断点恢复的前提）。"""

    def test_no_temp_file_left_behind(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.CONFIRMED, target_score=88)

        names = sorted(p.name for p in self.state_path.parent.iterdir())
        self.assertEqual(names, [self.state_path.name])

    def test_failed_save_leaves_the_previous_file_readable(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.CONFIRMED, target_score=88)
        before = self.state_path.read_bytes()

        with self.assertRaises(state.StateError):
            st.record("33333334", _version(), status=state.PENDING,
                      detail={"rounds": object()})

        self.assertEqual(self.state_path.read_bytes(), before)
        reloaded = self.open_state()
        self.assertTrue(reloaded.should_skip("33333333", _version()))
        self.assertIsNone(reloaded.get("33333334", _version()))
        # 内存里也不能留下「看起来已记录」的假象：调用方会以为写成了。
        self.assertIsNone(st.get("33333334", _version()))

    def test_concurrent_reload_never_sees_a_half_written_file(self):
        st = self.open_state()
        st.record("33333333", _version(), status=state.CONFIRMED, target_score=88)

        errors: list[str] = []
        stop = threading.Event()

        def reader() -> None:
            while not stop.is_set():
                try:
                    state.BatchState(self.work_dir, self.work_id).records()
                except BaseException as exc:  # noqa: BLE001 - 任何读取失败都要现形
                    # 半截文件、或撞上替换窗口却报 IO 错，都算失败：
                    # 读的一方只应看到「旧版本」或「新版本」。
                    errors.append(f"{type(exc).__name__}: {exc}")

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            for i in range(80):
                st.record(f"3333{i:04d}", _version(), status=state.PENDING,
                          target_score=80,
                          detail={"rounds": 3, "pad": "x" * 400})
        finally:
            stop.set()
            thread.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertTrue(self.open_state().should_skip("33333333", _version()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
