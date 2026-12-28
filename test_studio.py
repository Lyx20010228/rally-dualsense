"""桌面设置、遥测热切换和旧启动项迁移。只操作临时目录与仿真数据。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import dr2_telemetry as dr
import legacy
import settings
import studio
import wrc_telemetry as wt


class TestPreferences(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/"settings.json"
        self.p=settings.Preferences(self.path)

    def test_all_profiles_save_and_load_independently(self):
        for n,key in enumerate(settings.KEYS):
            self.assertTrue(self.p.apply(dict(cmd="tune",name="left",key=key,value=n*30)))
        self.p.apply(dict(cmd="game",value="wrc9"))
        self.p.apply(dict(cmd="paused",value=True))
        self.p.apply(dict(cmd="theme",value="light"))
        self.p.save()
        p=settings.Preferences(self.path)
        self.assertEqual([p.profiles[k]["left"] for k in settings.KEYS], [0,30,60])
        self.assertEqual((p.game,p.theme,p.paused),("wrc9","light",True))
        self.assertFalse(p.dirty or p.error)
        self.assertEqual(list(self.root.iterdir()),[self.path])

    def test_limits_commands_and_invalid_values(self):
        for name,limit in settings.LIMITS.items():
            for bad in (-1,limit+1,"100",True,False,.5,None,[],{},float("nan")):
                self.assertFalse(self.p.apply(dict(cmd="tune",key="dr2.dualsense",name=name,value=bad)))
        for cmd,v in (("theme","web"),("paused","true"),("controller","all"),
                      ("game","foo"),("preset","user"),("launch","program.exe")):
            self.assertFalse(self.p.apply(dict(cmd=cmd,key="dr2.dualsense",value=v)))
        self.assertFalse(self.p.dirty)
        self.assertTrue(self.p.apply(dict(cmd="preset",value="light",key="wrc7.dualsense")))
        self.assertEqual(self.p.profiles["wrc7.dualsense"],settings.PRESETS["light"])
        self.assertEqual(self.p.profiles["wrc9.dualsense"],settings.PRESETS["normal"])

    def test_import_keeps_only_official_dualsense_profiles(self):
        data = dict(schema=1, game="wrc7", controller="other", theme="light",
                    profiles={"wrc7.dualsense":{"rt":82},"wrc7.other":{"rt":12}},
                    custom={"wrc9.other":dict(settings.PRESETS["normal"])})
        self.path.write_text(json.dumps(data))
        p=settings.Preferences(self.path)
        self.assertTrue(p.dirty)
        self.assertEqual(p.profiles["wrc7.dualsense"]["rt"],82)
        self.assertEqual(p.theme,"light")
        p.save()
        after=json.loads(self.path.read_bytes())
        self.assertEqual(set(after["profiles"]),set(settings.KEYS))
        self.assertNotIn("controller",after)
        self.assertNotIn("other",self.path.read_text())
        self.assertFalse(settings.Preferences(self.path).dirty)

    def test_future_settings_not_overwritten(self):
        self.path.write_text('{"schema":999}')
        p=settings.Preferences(self.path)
        self.assertTrue(p.error)
        p.apply(dict(cmd="theme",value="light"))
        p.save()
        self.assertEqual(self.path.read_text(),'{"schema":999}')

    def test_queued_save_cannot_swallow_a_later_edit(self):
        self.p.apply(dict(cmd="theme",value="light"))
        value=self.p.pending()
        self.p.apply(dict(cmd="theme",value="dark"))
        self.p.store(value)
        self.assertTrue(self.p.dirty)
        self.p.save()
        self.assertEqual(settings.Preferences(self.path).theme,"dark")

    def test_save_failure_is_visible(self):
        self.p.apply(dict(cmd="theme",value="light"))
        with patch.object(settings,"atomic_write",side_effect=OSError):
            self.p.save()
            self.assertTrue(self.p.error)
        self.assertFalse(self.path.exists())

    def test_custom_survives_a_preset_and_restart(self):
        self.p.apply(dict(cmd="tune",key="wrc7.dualsense",name="right",value=132))
        self.p.apply(dict(cmd="preset",key="wrc7.dualsense",value="normal"))
        self.p.save()
        s=settings.Preferences(self.path)
        self.assertEqual(s.profiles["wrc7.dualsense"]["right"],100)
        self.assertTrue(s.apply(dict(cmd="preset",key="wrc7.dualsense",value="custom")))
        self.assertEqual(s.profiles["wrc7.dualsense"]["right"],132)
        self.assertFalse(s.apply(dict(cmd="preset",key="wrc9.dualsense",value="custom")))


class TestSources(unittest.TestCase):
    def setUp(self):
        self.w1=Mock(drain_max=1,stuck_odd=False)
        self.w2=Mock(drain_max=1,stuck_odd=False)
        self.d=Mock(drain_max=4,stuck_odd=False)
        self.wo=self.enterContext(patch.object(wt,"ShmReader",side_effect=[self.w1,self.w2]))
        self.do=self.enterContext(patch.object(dr,"UdpReader",return_value=self.d))
        self.s=studio.Source()
        self.addCleanup(self.s.close)

    def test_follows_new_process_and_closes_old_reader(self):
        self.assertFalse(self.s.select("auto",(),0))
        self.assertIsNone(self.s.reader)
        self.assertTrue(self.s.select("auto",("wrc7",),1))
        self.assertIs(self.s.reader,self.w1)
        self.w1.read.side_effect=["old","new"]
        self.assertEqual(self.s.read(1.05),[])
        self.assertEqual(self.s.read(1.10),["new"])
        self.s.select("auto",("wrc7","dr2"),2)
        self.w1.close.assert_called_once()
        self.d.read.side_effect=["1","2","3","4",None]
        self.assertEqual(self.s.read(2.06),["1","2","3","4"])
        self.assertFalse(self.s.select("auto",("dr2",),3))
        self.assertTrue(self.s.select("auto",("wrc9",),4))
        self.d.close.assert_called_once()
        self.assertIs(self.s.reader,self.w2)
        self.assertTrue(self.s.select("auto",(),5))
        self.w2.close.assert_called_once()

    def test_wrc_collision_and_locked_absent_game_blocked(self):
        self.s.select("wrc7",("wrc9",),0)
        self.s.select("wrc7",("wrc7","wrc9"),1)
        self.assertTrue(self.s.error)
        self.wo.assert_not_called()
        self.s.select("auto",("wrc7","wrc9"),2)
        self.assertIsNone(self.s.reader)
        self.s.select("auto",("wrc7",),3)
        self.assertIs(self.s.reader,self.w1)
        self.assertFalse(self.s.error)

    def test_manual_switch_with_two_running(self):
        pair=("wrc7","dr2")
        self.s.select("wrc7",pair,0)
        self.s.select("dr2",pair,1)
        self.assertIs(self.s.reader,self.d)
        self.s.select("wrc7",pair,2)
        self.assertIs(self.s.reader,self.w2)
        self.w1.close.assert_called_once()
        self.d.close.assert_called_once()

    def test_udp_conflict_retries_without_losing_engine(self):
        self.do.side_effect=[OSError(10048,"occupied"),self.d]
        self.s.select("dr2",("dr2",),0)
        self.assertIn("20777",self.s.error)
        self.s.select("dr2",("dr2",),.8)
        self.do.assert_called_once()
        self.s.select("dr2",("dr2",),1.1)
        self.assertIs(self.s.reader,self.d)
        self.assertFalse(self.s.error)

    def test_unreadable_reader_is_closed(self):
        self.s.select("auto",("wrc9",),0)
        self.w1.read.side_effect=OSError()
        self.assertEqual(self.s.read(.05),[])
        self.assertTrue(self.s.error)
        self.w1.close.assert_called_once()
        self.s.select("auto",("wrc9",),1.1)
        self.assertIs(self.s.reader,self.w2)


def vdf():
    lines=['"UserLocalConfigStore"',"{",'\t"SOFTWARE" { "Valve" { "Steam" { "Apps" {']
    for app in legacy.WRAPPERS:
        lines.extend(['\t\t"'+app+'"',"\t\t{",'\t\t\t"LaunchOptions"\t\t'+legacy.quoted(legacy.launch_value(app)),
                      '\t\t\t"Other" "中文 { } // \\\""','\t\t}'])
    lines.extend(['"987" { "LaunchOptions" "--keep" }',"} } } }",
                  '// comments', '"Other" { "621830" { "LaunchOptions" "not a game" } }','}'])
    return ("\ufeff"+"\r\n".join(lines)+"\r\n").encode("utf-8")


class TestLegacy(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/"localconfig.vdf"
        self.original=vdf()
        self.path.write_bytes(self.original)
        self.backup=self.root/"legacy-launchers.json"
        self.config=self.enterContext(patch.object(legacy,"config_file",return_value=self.path))
        self.wrapper=self.enterContext(patch.object(legacy,"is_wrapper",return_value=True))
        self.running=self.enterContext(patch.object(legacy,"steam_open",return_value=False))

    def run_action(self,action):
        return legacy.perform(action,self.root)

    def test_portable_wrapper_locations_and_unicode(self):
        folder=self.root/"game"
        folder.mkdir()
        entry=folder/"launch.bat"
        entry.write_text("Rally-DualSense.exe")
        app=self.root/"RallyDS"
        app.mkdir()
        (self.root/"launch_dr2.bat").write_text("Rally-DualSense.exe")
        with patch.object(legacy.launcher,"_steam_libraries",return_value=()), \
                patch.object(legacy.launcher,"_game_in_libraries",return_value=folder):
            found=legacy.wrapper_paths(app)
        self.assertEqual(found["621830"][1],str(entry))
        self.assertEqual(found["690790"][1],str(self.root/"launch_dr2.bat"))
        self.assertIn("赛车",legacy.quoted("赛车"))

    def test_remove_restore_roundtrip_no_account_copy(self):
        status,msg=self.run_action("scan")
        self.assertEqual(status["targets"],["wrc7","wrc9","dr2"])
        self.assertFalse(self.backup.exists())
        state,msg=self.run_action("migrate")
        self.assertEqual(state["targets"],[])
        self.assertTrue(state["restore"])
        expected=self.original
        for app in legacy.WRAPPERS:
            expected=expected.replace(legacy.quoted(legacy.launch_value(app)).encode(),b'""')
        self.assertEqual(self.path.read_bytes(),expected)
        backup=json.loads(self.backup.read_text())
        self.assertEqual(set(backup),{"folder","apps"})
        self.assertEqual(backup["apps"],list(legacy.WRAPPERS))
        self.assertNotIn("Other",self.backup.read_text())
        self.run_action("restore")
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertFalse(self.run_action("scan")[0]["restore"])

    def test_restore_if_steam_removed_empty_keys(self):
        self.run_action("migrate")
        empty=self.path.read_bytes().replace(b'\t\t\t"LaunchOptions"\t\t""\r\n',b'')
        self.path.write_bytes(empty)
        self.run_action("restore")
        restored=self.path.read_bytes()
        self.assertEqual(legacy.known(legacy.options(restored.decode())),list(legacy.WRAPPERS))
        for app in legacy.WRAPPERS:
            restored=restored.replace(b'\t\t\t"LaunchOptions"\t\t'+
                                      legacy.quoted(legacy.launch_value(app)).encode()+b'\r\n',b'')
        self.assertEqual(restored,empty)

    def test_running_steam_or_changed_wrapper_block_change(self):
        self.running.return_value=True
        self.run_action("migrate")
        self.assertEqual(self.path.read_bytes(),self.original)
        self.running.return_value=False
        self.wrapper.return_value=False
        self.run_action("migrate")
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertFalse(self.backup.exists())

    def test_recheck_just_before_write(self):
        self.running.side_effect=[False,True]
        self.run_action("migrate")
        self.assertEqual(self.path.read_bytes(),self.original)

    def test_restore_does_not_overwrite_new_option(self):
        self.run_action("migrate")
        new=self.path.read_bytes().replace(b'""',b'"--my-custom-option"',1)
        self.path.write_bytes(new)
        self.run_action("restore")
        self.assertEqual(self.path.read_bytes(),new)

    def test_custom_option_and_other_keys_preserved(self):
        new=self.original.replace(b'%command%',b'%command% -windowed',1)
        self.path.write_bytes(new)
        info=self.run_action("scan")[0]
        self.assertEqual(info["targets"],["wrc9","dr2"])
        self.run_action("migrate")
        self.assertIn(b"%command% -windowed",self.path.read_bytes())
        self.assertIn(b'"not a game"',self.path.read_bytes())
        self.run_action("restore")
        self.assertEqual(self.path.read_bytes(),new)

    def test_different_folder_and_mutated_record(self):
        self.run_action("migrate")
        original=self.path.read_bytes()
        self.backup.write_text(json.dumps(dict(folder=123,apps=["621830"])))
        self.run_action("restore")
        self.assertEqual(self.path.read_bytes(),original)
        self.backup.write_text(json.dumps(dict(folder=self.root.stat().st_ino,apps=["other"])))
        self.run_action("restore")
        self.assertEqual(self.path.read_bytes(),original)

    def test_malformed_or_duplicated_vdf_rejected(self):
        content=self.original.decode("utf-8")
        for data in (content[:-5],content+'}',content.replace('"LaunchOptions"','"LaunchOptions" "foo" "LaunchOptions"')):
            with self.assertRaises(ValueError):
                legacy.rewrite(data.encode(),list(legacy.WRAPPERS),False)


if __name__=="__main__":
    unittest.main()
