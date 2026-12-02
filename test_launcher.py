"""只用临时目录和替身测试启动辅助功能。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import launcher


class SteamDiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "Steam"
        (self.root / "steamapps").mkdir(parents=True)
        self.libraries = self.root / "steamapps" / "libraryfolders.vdf"
        self.read_steam_path = lambda: str(self.root)

    @staticmethod
    def vdf_path(path):
        return str(path).replace("\\", "\\\\")

    def test_scans_multiple_libraries_and_matches_install_dir_ignoring_case(self):
        legacy = self.root.parent / "旧库"
        current = self.root.parent / "新库"
        self.libraries.write_text(
            f'"libraryfolders" {{\n'
            f'  "0" {{ "path" "{self.vdf_path(self.root)}" "apps" {{ }} }}\n'
            f'  "1" "{self.vdf_path(legacy)}"\n'
            f'  "2" {{ "path" "{self.vdf_path(current)}" "apps" {{ "621020" "1" }} }}\n'
            f'}}', encoding="utf-8-sig",
        )
        (legacy / "steamapps").mkdir(parents=True)
        (legacy / "steamapps" / "appmanifest_1.acf").write_text(
            '"AppState" { "name" "Other Game" "installdir" "Other Game" }', encoding="utf-8",
        )
        (current / "steamapps").mkdir(parents=True)
        (current / "steamapps" / "appmanifest_621020.acf").write_text(
            '"AppState" { "name" "Rally" "InstallDir" "wrc 7" }', encoding="utf-8",
        )
        self.assertEqual(launcher.find_game_dir(self.read_steam_path),
                         str(current / "steamapps" / "common" / "WRC 7"))
        with patch.object(launcher, "_read_steam_path", self.read_steam_path), patch("builtins.print") as output:
            self.assertEqual(launcher.main(["--find"]), 0)
            output.assert_any_call("Steam 库数量：3")

    def test_matches_title_in_apps_directory(self):
        self.libraries.write_text('"libraryfolders" { }', encoding="utf-8")
        apps = self.root / "apps"
        apps.mkdir()
        (apps / "appmanifest_123.acf").write_text(
            '"AppState" { "name" "Special Edition: wRc 7" "installdir" "Rally" }', encoding="utf-8",
        )
        self.assertEqual(launcher.find_game_dir(self.read_steam_path),
                         str(self.root / "steamapps" / "common" / "WRC 7"))

    def test_returns_none_when_registry_is_unavailable(self):
        reader = Mock(side_effect=FileNotFoundError)
        self.assertIsNone(launcher.find_game_dir(reader))

    def test_returns_none_when_library_file_is_missing_or_malformed(self):
        self.assertIsNone(launcher.find_game_dir(self.read_steam_path))
        self.libraries.write_text('"libraryfolders" { "0" {', encoding="utf-8")
        self.assertIsNone(launcher.find_game_dir(self.read_steam_path))

    def test_returns_none_without_matching_manifest(self):
        self.libraries.write_text('"libraryfolders" { }', encoding="utf-8")
        steamapps = self.root / "steamapps"
        (steamapps / "appmanifest_621020.acf").write_text('"AppState" {', encoding="utf-8")
        (steamapps / "appmanifest_2.acf").write_text(
            '"AppState" { "name" "WRC 8" "installdir" "WRC 8" }', encoding="utf-8",
        )
        self.assertIsNone(launcher.find_game_dir(self.read_steam_path))


class ProcessTests(unittest.TestCase):
    def test_game_running_matches_case_insensitively_and_closes_snapshot(self):
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 123
        names = iter(("launcher.exe", "wRc7.ExE"))

        def read_process(handle, entry):
            # 用替身填充 Win32 调用会写回的进程名，不枚举真实进程。
            entry._obj.szExeFile = next(names)
            return True

        kernel.Process32FirstW.side_effect = read_process
        kernel.Process32NextW.side_effect = read_process
        with patch.object(launcher, "_load_kernel32", return_value=kernel):
            self.assertTrue(launcher.game_running())
        kernel.CloseHandle.assert_called_once_with(123)

    def test_game_running_returns_false_when_enumeration_fails(self):
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 123
        kernel.Process32FirstW.return_value = False
        with patch.object(launcher, "_load_kernel32", return_value=kernel):
            self.assertFalse(launcher.game_running())
        kernel.CloseHandle.assert_called_once_with(123)

    def test_wait_game_exit_restarts_grace_when_game_reappears(self):
        with patch.object(launcher, "game_running", side_effect=[False, True, False, False, False]) as probe, \
                patch.object(launcher.time, "monotonic", side_effect=[0, 2, 4, 6, 8]), \
                patch.object(launcher.time, "sleep") as sleep:
            self.assertTrue(launcher.wait_game_exit(poll=2.0, grace=4.0))
        self.assertEqual(probe.call_count, 5)
        self.assertEqual(sleep.call_count, 4)


class PatchTests(unittest.TestCase):
    def test_requires_both_patch_files(self):
        with tempfile.TemporaryDirectory() as folder:
            game = Path(folder)
            payload = game / "WrcInjectionPayload.dll"
            backup = game / "PhysXCooking64_s_org.dll"
            self.assertFalse(launcher.patch_installed(None))
            self.assertFalse(launcher.patch_installed(game))
            payload.touch()
            self.assertFalse(launcher.patch_installed(game))
            payload.unlink()
            backup.touch()
            self.assertFalse(launcher.patch_installed(game))
            payload.touch()
            self.assertTrue(launcher.patch_installed(game))

class TestRunWiring(unittest.TestCase):
    """命令行开关必须真的接到主循环上——只测 launcher 自己会漏掉接线。"""

    def test_exit_with_game_reaches_live(self):
        import sys
        import run

        seen = {}

        def fake_live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *, trigger_scale=None):
            seen["exit_with_game"] = exit_with_game
            seen["seconds"] = seconds
            seen["trigger_scale"] = trigger_scale
            return 0

        old_live, old_argv = run.live, sys.argv
        run.live = fake_live
        sys.argv = ["run.py", "--exit-with-game", "-s", "3", "--trigger-scale", "0.5"]
        try:
            rc = run.main()
        finally:
            run.live, sys.argv = old_live, old_argv
        self.assertEqual(rc, 0)
        self.assertTrue(seen.get("exit_with_game"), "--exit-with-game 没传到 live()")
        self.assertEqual(seen.get("seconds"), 3)
        self.assertEqual(seen.get("trigger_scale"), 0.5)

    def test_default_keeps_running_forever(self):
        import sys
        import run

        seen = {}

        def fake_live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *, trigger_scale=None):
            seen["exit_with_game"] = exit_with_game
            seen["idle_exit"] = idle_exit
            return 0

        old_live, old_argv = run.live, sys.argv
        run.live = fake_live
        sys.argv = ["run.py"]
        try:
            run.main()
        finally:
            run.live, sys.argv = old_live, old_argv
        self.assertFalse(seen.get("exit_with_game"), "默认不该跟着游戏退出")
        self.assertEqual(seen.get("idle_exit"), 0)

class TestGrace(unittest.TestCase):
    """收尾宽限必须是常量且默认值跟着它走，否则改了常量不生效。"""

    def test_grace_constant_is_eight(self):
        self.assertEqual(launcher.GAME_GRACE, 8.0)

    def test_wait_game_exit_default_follows_constant(self):
        import inspect
        default = inspect.signature(launcher.wait_game_exit).parameters["grace"].default
        self.assertIsNone(default, "默认值应走 GAME_GRACE，不能另写一个数")

    def test_grace_returns_after_absent_window(self):
        # 游戏一直不在：等待时长应该落在宽限附近，而不是立刻返回
        import time as _t
        began = _t.monotonic()
        done = launcher.wait_game_exit(poll=0.05, grace=0.5)
        spent = _t.monotonic() - began
        self.assertTrue(done)
        self.assertGreaterEqual(spent, 0.5, "宽限没走完就返回了")
        self.assertLess(spent, 3.0, "宽限之后还在多等")

class TestSelftestProbe(unittest.TestCase):
    """自检必须区分「库打包进来了」和「硬件真的接着」。"""

    def test_probe_never_raises_and_names_both(self):
        import run
        out = run.probe_devices()
        self.assertIn("手柄=", out)
        self.assertIn("音圈端点=", out)

    def test_selftest_wording_separates_library_from_hardware(self):
        import io as _io, contextlib, run
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            run.selftest()
        text = buf.getvalue()
        self.assertIn("手柄库=", text, "不能再把库可用写成手柄可用")
        self.assertIn("设备探测：", text)
