import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dr2_telemetry
import launcher
import run


class Dr2IntegrationTests(unittest.TestCase):
    def test_cli_dispatches_dr2_live_with_exit_with_game(self):
        argv = ["run.py", "--game", "dr2", "--exit-with-game"]
        with patch("sys.argv", argv), patch.object(run, "live", return_value=0) as live:
            self.assertEqual(run.main(), 0)
        self.assertEqual(live.call_args.kwargs["game"], "dr2")
        self.assertTrue(live.call_args.kwargs["exit_with_game"])

    def test_invalid_game_error_lists_dr2(self):
        with patch("sys.argv", ["run.py", "--game", "bogus"]), \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as result:
                run.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("wrc7、wrc9、dr2、auto", stderr.getvalue())

    def test_pedals_use_injected_telemetry_and_omit_missing_value(self):
        frame = object()
        signals = {"pedal": 42}
        telemetry = SimpleNamespace(to_signals=Mock(return_value=signals))
        pad = SimpleNamespace(state=SimpleNamespace(R2=42))
        self.assertIs(run.Pedals(pad, telemetry).signals(frame), signals)
        telemetry.to_signals.assert_called_once_with(frame, pedal=42)

    def test_dr2_steam_entry(self):
        self.assertEqual(launcher.GAMES["dr2"]["app_ids"], (690790,))
        self.assertIs(launcher.GAMES["dr2"]["udp"], True)

    def test_auto_ignores_dr2_but_explicit_process_check_finds_it(self):
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 123
        kernel.Process32NextW.return_value = False

        def first_process(handle, entry):
            entry._obj.szExeFile = "DiRTRally2.EXE"
            return True

        kernel.Process32FirstW.side_effect = first_process
        with patch.object(launcher, "_load_kernel32", return_value=kernel):
            self.assertIsNone(launcher.running_game())
            self.assertTrue(launcher.game_running("dirtrally2.exe"))

    def test_dr2_no_patch_needed_and_find_game_reports_native_udp(self):
        self.assertTrue(launcher.patch_installed(None, game="dr2"))
        with patch("sys.argv", ["run.py", "--find-game"]), \
                patch.object(launcher, "find_game_dir", return_value=None), \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(run.main(), 0)
        self.assertIn("游戏=DiRT Rally 2.0\n游戏目录：未找到\n遥测：原生 UDP，无需补丁", stdout.getvalue())

    def test_dr2_live_uses_udp_and_processes_first_frame_after_no_packet(self):
        frame = dr2_telemetry.parse(bytes(264), seq=1, ts=0.016)
        frame = dr2_telemetry.TelemetryState().update(frame)
        reader = SimpleNamespace(read=Mock(side_effect=[None, frame, None]), close=Mock())
        with patch.object(run, "load_outputs", return_value=(None, False)), \
                patch.object(run.threading, "Thread"), \
                patch.object(run.time, "monotonic", side_effect=[0, 0, 0, 0.016, 0.016, 0.033]), \
                patch.object(run.time, "sleep"), \
                patch.object(dr2_telemetry, "UdpReader", return_value=reader) as udp, \
                patch.object(dr2_telemetry, "to_signals", wraps=dr2_telemetry.to_signals) as signals, \
                patch.object(run.wt, "ShmReader") as shm, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(run.live(0.03, 1.6, game="dr2"), 0)
        udp.assert_called_once_with()
        signals.assert_called_once_with(frame)
        shm.assert_not_called()
        self.assertEqual(reader.read.call_count, 3)
        reader.close.assert_called_once_with()
        self.assertIn("等待 UDP 数据包（进赛道才会发包）", stdout.getvalue())

    def test_cli_dry_run_accepts_inline_seconds(self):
        argv = ["run.py", "--game", "dr2", "--dry-run", "3"]
        with patch("sys.argv", argv), patch.object(run, "dry_run", return_value=0) as dry_run:
            self.assertEqual(run.main(), 0)
        # 不带 --trigger-scale 时传 None，由 simulate 自己的默认值生效，
        # 免得这里写死一个数字把模块默认力度盖掉
        dry_run.assert_called_once_with(3.0, 1.6, trigger_scale=None, game="dr2", crash_mode="strong")

class TestCrashDemo(unittest.TestCase):
    def test_demo_without_telemetry(self):
        with patch("sys.argv", ["run.py", "--crash-demo"]), patch.object(run, "live") as live,                 patch.object(run, "crash_demo", return_value=0) as demo:
            self.assertEqual(run.main(), 0)
            demo.assert_called_once_with(1.6)
            live.assert_not_called()

    def test_only_dualsense_four_channels(self):
        speakers = [SimpleNamespace(name="Surround", channels=4),
                    SimpleNamespace(name="DualSense", channels=2)]
        soundcard = SimpleNamespace(all_speakers=lambda: speakers)
        self.assertIsNone(run.dualsense_endpoint(soundcard, None, None))
        speakers.append(SimpleNamespace(name="DualSense", channels=4))
        self.assertIs(run.dualsense_endpoint(soundcard, None, None).speaker, speakers[-1])

    def test_demo_sequence(self):
        waves = list(run.crash_samples(1.6))
        self.assertEqual(len(waves), 5)
        left, right, classic, strong, reverse = [w for name, w in waves]
        self.assertFalse(any(left[1::2]))
        self.assertFalse(any(right[::2]))
        self.assertTrue(any(left[::2]) and any(right[1::2]))
        self.assertTrue(classic != strong)
        self.assertTrue(strong[::2] == reverse[::2])
        self.assertTrue(strong[1::2] == [-v for v in reverse[1::2]])

    def test_live_mode(self):
        for mode in ("strong", "classic", "reverse"):
            with patch("sys.argv", ["run.py", "--crash-mode", mode]), patch.object(run, "live") as live:
                run.main()
                self.assertEqual(live.call_args.kwargs["crash_mode"], mode)
