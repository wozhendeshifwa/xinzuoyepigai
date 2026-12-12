"""外发白名单：默认拒绝把图片发给外部模型。

事故背景见 ``docs/adr/0006-egress-allowlist.md``。这里只测闸门本身：不联网、
不需要真图片内容、不打印任何个人数据。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import config as config_module  # noqa: E402
from xzp import grading  # noqa: E402
from xzp.config import Config  # noqa: E402


def _config(allow: tuple[Path, ...] = (), *, key: str | None = "fake-key") -> Config:
    return Config(
        course_id="100000001",
        clazz_id="200000002",
        cpi="300000003",
        work_dir=Path(tempfile.gettempdir()) / "xzp-test-work",
        model_api_key=key,
        egress_allowlist=allow,
    )


class EgressGuardTests(unittest.TestCase):
    def test_empty_allowlist_rejects_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "page.png"
            image.write_bytes(b"not-a-real-png")
            with self.assertRaises(grading.GradingError) as ctx:
                grading.ensure_egress_allowed(_config(), [image])
        self.assertIn("egress_allowlist", str(ctx.exception))

    def test_image_inside_allowed_root_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "teacher"
            root.mkdir()
            image = root / "page.png"
            image.write_bytes(b"x")
            grading.ensure_egress_allowed(_config((root,)), [image])

    def test_image_outside_allowed_root_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "teacher"
            root.mkdir()
            image = Path(tmp) / "student" / "page.png"
            image.parent.mkdir()
            image.write_bytes(b"x")
            with self.assertRaises(grading.GradingError):
                grading.ensure_egress_allowed(_config((root,)), [image])

    def test_sibling_with_shared_prefix_is_not_inside(self):
        # "allow-evil" 以 "allow" 开头，字符串前缀判断会误放行；必须按目录判断。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "allow"
            root.mkdir()
            sibling = Path(tmp) / "allow-evil"
            sibling.mkdir()
            image = sibling / "page.png"
            image.write_bytes(b"x")
            with self.assertRaises(grading.GradingError):
                grading.ensure_egress_allowed(_config((root,)), [image])

    def test_parent_traversal_is_resolved_before_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "allow"
            root.mkdir()
            outside = Path(tmp) / "secret.png"
            outside.write_bytes(b"x")
            sneaky = root / ".." / "secret.png"
            with self.assertRaises(grading.GradingError):
                grading.ensure_egress_allowed(_config((root,)), [sneaky])

    @unittest.skipUnless(sys.platform == "win32", "junction 是 Windows 特性")
    def test_junction_pointing_outside_is_rejected(self):
        # Windows 建 junction 不需要管理员权限，是符号链接的等价绕过手法。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "allow"
            root.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            image = outside / "page.png"
            image.write_bytes(b"x")
            junction = root / "escape"
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
            )
            if result.returncode != 0:
                self.skipTest(f"本机无法创建 junction：{result.stderr!r}")
            with self.assertRaises(grading.GradingError):
                grading.ensure_egress_allowed(_config((root,)), [junction / "page.png"])

    def test_read_uses_resolved_path_not_original(self):
        """call_model 读的是 resolve 后的路径，检查与读取不会指向不同文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "teacher"
            root.mkdir()
            image = root / "page.png"
            image.write_bytes(b"x")
            with mock.patch("xzp.grading._image_block", return_value={}) as block:
                with mock.patch("xzp.grading.request.urlopen"):
                    try:
                        grading.call_model(_config((root,)), [image])
                    except Exception:
                        pass
            block.assert_called_once_with(image.resolve())

    def test_call_model_checks_allowlist_before_any_network(self):
        """越界时必须在读文件/发请求之前就失败。"""
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "page.png"
            image.write_bytes(b"x")
            with mock.patch("xzp.grading.request.urlopen") as urlopen:
                with self.assertRaises(grading.GradingError):
                    grading.call_model(_config(), [image])
            urlopen.assert_not_called()

    def test_call_model_with_allowed_image_stops_at_missing_key(self):
        """放行之后才轮到凭据检查：这里用无 key 配置证明没有继续走到网络。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "teacher"
            root.mkdir()
            image = root / "page.png"
            image.write_bytes(b"x")
            with mock.patch("xzp.grading.request.urlopen") as urlopen:
                with self.assertRaises(grading.GradingError) as ctx:
                    grading.call_model(_config((root,), key=None), [image])
            urlopen.assert_not_called()
        self.assertIn("model_api_key", str(ctx.exception))


class ConfigParsingTests(unittest.TestCase):
    def _write_config(self, tmp: str, allow: object) -> Path:
        payload = {
            "course_id": "100000001",
            "clazz_id": "200000002",
            "cpi": "300000003",
            "work_dir": "work.local",
            "egress_allowlist": allow,
        }
        path = Path(tmp) / "config.local.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_relative_allowlist_is_resolved_against_repo_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config_module.load_config(self._write_config(tmp, ["teacher_local"]))
        self.assertEqual(cfg.egress_allowlist, ((config_module.REPO_ROOT / "teacher_local").resolve(),))

    def test_missing_allowlist_means_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.local.json"
            path.write_text(json.dumps({
                "course_id": "1", "clazz_id": "2", "cpi": "3",
            }), encoding="utf-8")
            cfg = config_module.load_config(path)
        self.assertEqual(cfg.egress_allowlist, ())

    def test_bad_allowlist_shape_is_an_error_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_config(tmp, "teacher_local")
            with self.assertRaises(config_module.ConfigError):
                config_module.load_config(cfg_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
