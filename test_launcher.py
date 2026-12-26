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

    def write_manifest(self, appid, name, install_dir):
        self.libraries.write_text('"libraryfolders" { }', encoding="utf-8")
        manifest = self.root / "steamapps" / f"appmanifest_{appid}.acf"
        manifest.write_text(f'"AppState" {{ "name" "{name}" "installdir" "{install_dir}" }}', encoding="utf-8")
        return manifest.parent / "common" / install_dir

    def test_game_table_has_both_complete_entries(self):
        # DR2 走原生 UDP，额外带 udp 标记；其余字段与 WRC 条目结构一致。
        self.assertEqual(launcher.GAMES, {
            "wrc7": {"display_name": "WRC 7", "exe": "WRC7.exe", "app_ids": (621830, 621020),
                     "match_name": "WRC 7", "config_dir": "WRC7"},
            "wrc9": {"display_name": "WRC 9", "exe": "WRC9.exe", "app_ids": (1267540,),
                     "match_name": "WRC 9", "config_dir": "WRC9"},
            "dr2": {"display_name": "DiRT Rally 2.0", "exe": "dirtrally2.exe", "app_ids": (690790,),
                    "match_name": "DiRT Rally 2.0", "config_dir": "DiRT Rally 2.0", "udp": True},
        })

    def test_selects_game_by_key_and_defaults_to_wrc7(self):
        seven = self.write_manifest(621830, "WRC 7", "WRC 7")
        nine = self.write_manifest(1267540, "WRC 9 FIA World Rally Championship", "Rally Nine")
        with patch.object(launcher, "_read_steam_path", self.read_steam_path):
            self.assertEqual(launcher.find_game_dir(), str(seven))
            self.assertEqual(launcher.find_game_dir("wrc7"), str(seven))
            self.assertEqual(launcher.find_game_dir(game="wrc9"), str(nine))

    def test_matches_wrc9_title_without_appid_and_does_not_match_wrc7(self):
        nine = self.write_manifest(123, "WRC 9 FIA World Rally Championship", "Rally Nine")
        self.assertEqual(launcher.find_game_dir("wrc9", steam_path_reader=self.read_steam_path), str(nine))
        self.assertIsNone(launcher.find_game_dir("wrc7", steam_path_reader=self.read_steam_path))
        self.assertEqual(launcher.find_game_dir(self.read_steam_path), str(nine))

    def test_matches_partial_install_dir_without_appid(self):
        nine = self.write_manifest(123, "Rally", "Special Edition wRc 9")
        self.assertEqual(launcher.find_game_dir("wrc9", steam_path_reader=self.read_steam_path), str(nine))

    def test_wrong_name_does_not_match_even_with_preferred_appid(self):
        self.write_manifest(1267540, "WRC 8", "Rally")
        self.assertIsNone(launcher.find_game_dir("wrc9", steam_path_reader=self.read_steam_path))

    def test_find_lists_both_games_with_independent_patch_status(self):
        seven = self.write_manifest(621830, "WRC 7", "WRC 7")
        nine = self.write_manifest(1267540, "WRC 9 FIA World Rally Championship", "Rally Nine")
        nine.mkdir(parents=True)
        for filename in launcher.PATCH_FILES:
            (nine / filename).touch()
        with patch.object(launcher, "_read_steam_path", self.read_steam_path), patch("builtins.print") as output:
            self.assertEqual(launcher.main(["--find"]), 0)
        self.assertEqual([call.args[0] for call in output.call_args_list], [
            "游戏=WRC 7", f"游戏目录：{seven}", "遥测补丁：未检测到",
            "游戏=WRC 9", f"游戏目录：{nine}", "遥测补丁：已安装", "Steam 库数量：1",
        ])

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

    def test_auto_recognizes_either_game_and_explicit_checks_only_one_exe(self):
        for process_name, game in (("wRc7.ExE", "wrc7"), ("wRc9.ExE", "wrc9"), ("WRC8.exe", None)):
            with self.subTest(process_name=process_name):
                kernel = Mock()
                kernel.CreateToolhelp32Snapshot.return_value = 123
                kernel.Process32NextW.return_value = False

                def read_process(handle, entry):
                    entry._obj.szExeFile = process_name
                    return True

                kernel.Process32FirstW.side_effect = read_process
                with patch.object(launcher, "_load_kernel32", return_value=kernel):
                    self.assertEqual(launcher.game_running(), game is not None)
                    self.assertEqual(launcher.running_game(), game)
                    self.assertEqual(launcher.game_running("WRC7.exe"), game == "wrc7")
                    self.assertEqual(launcher.game_running("WRC9.exe"), game == "wrc9")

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

    def test_game_option_reaches_live_for_each_selection(self):
        import run
        for game in ("wrc7", "wrc9", "auto"):
            with self.subTest(game=game), patch("sys.argv", ["run.py", "--game", game]), \
                    patch.object(run, "live", return_value=0) as live:
                self.assertEqual(run.main(), 0)
                self.assertEqual(live.call_args.kwargs["game"], game)

    def test_live_auto_accepts_wrc9_then_exits_after_it_disappears(self):
        from itertools import count
        import run

        ticks = count(step=2)
        reader = Mock(stuck_odd=False)
        reader.read.return_value = None
        with patch.object(run, "load_outputs", return_value=(None, False)), \
                patch.object(run.wt, "ShmReader", return_value=reader), \
                patch.object(run.threading, "Thread") as thread, \
                patch.object(run.time, "monotonic", side_effect=lambda: next(ticks)), \
                patch.object(launcher, "running_game", side_effect=["wrc9", None, None, None]), \
                patch("builtins.print") as output:
            self.assertEqual(run.live(0, 1.60, exit_with_game=True, game="auto"), 0)
        self.assertEqual(reader.read.call_count, 3)
        reader.close.assert_called_once_with()
        thread.assert_called_once()
        output.assert_any_call("连续 8 秒未检测到 任何已知 WRC 游戏进程，自动退出。", flush=True)

    def test_game_option_reaches_dry_run(self):
        import run
        with patch("sys.argv", ["run.py", "--dry-run", "--game", "wrc9"]), \
                patch.object(run, "dry_run", return_value=0) as dry_run:
            self.assertEqual(run.main(), 0)
            self.assertEqual(dry_run.call_args.kwargs["game"], "wrc9")

    def test_invalid_game_has_exit_code_two_and_prints_error(self):
        import io
        import run
        with patch("sys.argv", ["run.py", "--dry-run", "--game", "bogus"]), \
                patch("sys.stderr", new_callable=io.StringIO) as stderr, \
                patch.object(run, "dry_run") as dry_run:
            with self.assertRaises(SystemExit) as result:
                run.main()
            self.assertEqual(result.exception.code, 2)
            self.assertIn("--game", stderr.getvalue())
            dry_run.assert_not_called()

    def test_exit_with_game_reaches_live(self):
        import sys
        import run

        seen = {}

        def fake_live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *, trigger_scale=None, game="wrc7", crash_mode=None):
            self.assertEqual(crash_mode, "strong")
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

        def fake_live(seconds, gain, wait=0.0, idle_exit=0.0, exit_with_game=False, *, trigger_scale=None, game="wrc7", crash_mode=None):
            self.assertEqual(crash_mode, "strong")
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


class SteamEntryTests(unittest.TestCase):
    def test_steam_launchers_check_command_before_starting_feedback(self):
        for name, game in (("launch.bat", "wrc7"), ("launch_wrc9.bat", "wrc9"),
                           ("launch_dr2.bat", "dr2")):
            with self.subTest(name=name):
                script = Path(__file__).with_name(name).read_text(encoding="utf-8")
                guard = script.index('if "%~1"=="" (')
                abort = script.index("exit /b 1", guard)
                self.assertLess(abort, script.index('start "" /min'))
                self.assertLess(abort, script.index("pushd "))
                self.assertIn("%%command%%", script[guard:abort])
                self.assertIn("--game " + game, script[guard:abort])
                self.assertIn("\npopd\n", script)
                self.assertTrue(script.endswith("\n%*\nexit /b %ERRORLEVEL%\n"))
