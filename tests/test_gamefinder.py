"""自动查找游戏目录的测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from autolaunch import gamefinder
from autolaunch.config import AppConfig


def make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def make_launcher_root(root: Path, installs: list[tuple[str, str]]) -> Path:
    """在 root 下造一个启动器数据目录，installs 是 [(installPath, exeName)]。"""
    data_dir = root / "miHoYo" / "HYP" / "1_1" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    chunks = [b"\x00\x01\x02\x03biz"]
    for index, (install_path, exe_name) in enumerate(installs):
        obj = {
            "download_transaction_no": str(index),
            "gameBiz": "hyg_cn" if "Petit" in exe_name else "hk4e_cn",
            "gameInstallStatus": {"gameExeName": exe_name},
            "installPath": install_path,
        }
        chunks.append(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
    (data_dir / "gamedata.dat").write_bytes(b"".join(chunks))
    return root


class PathToolsTest(unittest.TestCase):
    def test_normalize_quotes_and_env(self):
        old = os.environ.get("FUS_TEST_DIR")
        os.environ["FUS_TEST_DIR"] = r"C:\games\demo"
        try:
            value = gamefinder.normalize_path('  "%FUS_TEST_DIR%\\app.exe" ')
        finally:
            if old is None:
                os.environ.pop("FUS_TEST_DIR", None)
            else:
                os.environ["FUS_TEST_DIR"] = old
        self.assertTrue(value.lower().endswith(r"app.exe"))
        self.assertTrue(value.lower().startswith("c:"))
        self.assertNotIn('"', value)

    def test_normalize_empty(self):
        self.assertEqual(gamefinder.normalize_path(None), "")
        self.assertEqual(gamefinder.normalize_path("   "), "")

    def test_usable_cwd_falls_back_to_exe_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = make_exe(Path(tmp) / "Game" / "Game.exe")
            self.assertEqual(
                gamefinder.usable_cwd(r"E:\not\here", str(exe)).lower(),
                str(exe.parent).lower())
            self.assertEqual(gamefinder.usable_cwd(str(exe.parent), str(exe)),
                             str(exe.parent))

    def test_expected_exe_names(self):
        app = AppConfig(key="petitplanet", name="星布谷地",
                        launch_path=r"E:\old\PetitPlanet Game\PetitPlanet.exe",
                        window_exe_names=["PetitPlanet.exe"],
                        process_names=["PetitPlanet.exe"])
        self.assertEqual(gamefinder.expected_exe_names(app), ["PetitPlanet.exe"])

    def test_known_defs_for_alias(self):
        app = AppConfig(key="genshin", name="原神")
        keys = [game.key for game in gamefinder.known_defs_for(app)]
        self.assertIn("genshin", keys)


class LauncherDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game_dir = self.root / "miHoYo Launcher" / "games" / "PetitPlanet Game"
        self.exe = make_exe(self.game_dir / "PetitPlanet.exe")
        make_launcher_root(self.root, [(str(self.game_dir), "PetitPlanet.exe")])

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_launcher_data(self):
        path = next(p for p in self.root.rglob("gamedata.dat"))
        entries = gamefinder.parse_launcher_data(path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["installPath"], str(self.game_dir))
        self.assertEqual(entries[0]["gameInstallStatus"]["gameExeName"], "PetitPlanet.exe")

    def test_launcher_entries(self):
        entries = gamefinder.launcher_entries([str(self.root)])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["exe_name"], "PetitPlanet.exe")

    def test_find_from_launcher_data(self):
        found = gamefinder.find_from_launcher_data(["PetitPlanet.exe"],
                                                   roots=[str(self.root)])
        self.assertEqual([item.exe for item in found], [str(self.exe)])

    def test_detect_app_uses_launcher_data(self):
        app = AppConfig(key="petitplanet", name="星布谷地",
                        launch_path=r"E:\NormalGame\miHoYo Launcher\games\PetitPlanet Game\PetitPlanet.exe",
                        window_exe_names=["PetitPlanet.exe"])
        detection = gamefinder.detect_app(app, roots=[str(self.root)], drives=[],
                                          include_scan=False)
        self.assertIsNotNone(detection.install)
        self.assertEqual(detection.install.exe, str(self.exe))
        self.assertEqual(detection.install.source, gamefinder.LAUNCHER_DATA_SOURCE)

    def test_ensure_launch_install_writes_back(self):
        app = AppConfig(key="petitplanet", name="星布谷地",
                        launch_path=r"E:\NormalGame\miHoYo Launcher\games\PetitPlanet Game\PetitPlanet.exe",
                        launch_cwd=r"E:\NormalGame\miHoYo Launcher\games\PetitPlanet Game",
                        window_exe_names=["PetitPlanet.exe"])
        install = gamefinder.ensure_launch_install(
            app, budget_seconds=1, roots=[str(self.root)], drives=[])
        self.assertEqual(install.exe, str(self.exe))
        self.assertEqual(app.launch_path, str(self.exe))
        self.assertEqual(app.launch_cwd, str(self.game_dir))

    def test_ensure_launch_install_fixes_bad_cwd(self):
        app = AppConfig(key="petitplanet", name="星布谷地",
                        launch_path=str(self.exe),
                        launch_cwd=r"E:\normalgame\miHoYo Launcher\games\PetitPlanet Game")
        install = gamefinder.ensure_launch_install(app)
        self.assertEqual(install.source, gamefinder.CONFIG_SOURCE)
        self.assertEqual(app.launch_cwd, str(self.game_dir))


class ScanTest(unittest.TestCase):
    def test_scan_finds_game_in_nested_launcher_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = make_exe(root / "NormalGame" / "miHoYo Launcher" / "games"
                           / "PetitPlanet Game" / "PetitPlanet.exe")
            found = gamefinder.find_by_drive_scan(
                ["PetitPlanet.exe"], ["miHoYo Launcher"], drives=[str(root)],
                budget_seconds=5)
            self.assertEqual([item.exe for item in found], [str(exe)])

    def test_scan_finds_custom_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = make_exe(root / "NormalGame" / "MyApp" / "YourApp.exe")
            found = gamefinder.find_by_drive_scan(
                ["YourApp.exe"], [], drives=[str(root)], budget_seconds=5)
            self.assertEqual([item.exe for item in found], [str(exe)])

    def test_not_found_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = AppConfig(key="custom", name="测试",
                            launch_path=r"C:\Path\To\Nope.exe",
                            window_exe_names=["Nope.exe"])
            with self.assertRaises(gamefinder.GameNotFoundError) as ctx:
                gamefinder.ensure_launch_install(app, budget_seconds=0.3)
            self.assertIn("Nope.exe", " ".join(ctx.exception.attempts))


class CommonRootTest(unittest.TestCase):
    def test_common_root_finds_launcher_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            drive = Path(tmp) / "D"
            launcher = make_exe(drive / "miHoYo Launcher" / "launcher.exe")
            found = gamefinder.find_from_common_roots(["launcher.exe"],
                                                      drives=[str(drive)])
            self.assertEqual([item.exe for item in found], [str(launcher)])

    def test_rank_prefers_configured_exe_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cn = make_exe(root / "miHoYo Launcher" / "games"
                          / "Genshin Impact Game" / "YuanShen.exe")
            gl = make_exe(root / "HoYo Play" / "HoYoPlay" / "games"
                          / "Genshin Impact game" / "GenshinImpact.exe")
            installs = [gamefinder.Install(str(gl), gamefinder.LAUNCHER_DATA_SOURCE),
                        gamefinder.Install(str(cn), gamefinder.LAUNCHER_DATA_SOURCE)]
            ranked = gamefinder._rank(
                installs, ["YuanShen.exe", "GenshinImpact.exe"],
                gamefinder.known_defs_for(AppConfig(key="genshin", name="原神")),
                gamefinder._folder_hints(AppConfig(key="genshin", name="原神")))
            self.assertEqual(ranked[0].exe, str(cn))

    def test_common_root_finds_game_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            drive = Path(tmp) / "E"
            exe = make_exe(drive / "HoYo Play" / "HoYoPlay" / "games"
                           / "Genshin Impact Game" / "YuanShen.exe")
            found = gamefinder.find_from_common_roots(["YuanShen.exe"],
                                                      drives=[str(drive)])
            self.assertEqual([item.exe for item in found], [str(exe)])


if __name__ == "__main__":
    unittest.main()
