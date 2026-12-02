"""配置加载测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from autolaunch.config import ConfigError, load_config, validate_config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "templates").mkdir()
        (self.root / "templates" / "start.png").write_bytes(b"fake")
        self.base = {
            "target": "game",
            "schedule": {"time": "2030-01-01 10:00:00"},
            "apps": {
                "game": {
                    "name": "测试",
                    "launch": {"path": "C:/game/game.exe"},
                    "window": {"title_contains": ["Game"]},
                    "template_dir": "templates",
                    "templates": {"start_button": ["start.png"]},
                }
            },
            "flow": {"click_interval": 2.5, "max_attempts": 3},
            "vision": {"threshold": 0.75, "scales": [0.9, 1.0]},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        path = self.root / "config.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_load_defaults(self):
        cfg = load_config(self.write(self.base))
        self.assertEqual(cfg.target, "game")
        self.assertAlmostEqual(cfg.flow.click_interval, 2.5)
        self.assertEqual(cfg.flow.max_attempts, 3)
        self.assertEqual(cfg.vision.scales, [0.9, 1.0])
        self.assertEqual(cfg.app.template_dir, self.root / "templates")
        self.assertTrue(cfg.app.launch_path.endswith("game.exe"))

    def test_missing_target(self):
        data = dict(self.base)
        data.pop("target")
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_unknown_target(self):
        data = dict(self.base)
        data["target"] = "nope"
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_bad_time(self):
        data = json.loads(json.dumps(self.base))
        data["schedule"]["time"] = "not a time"
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_bad_json(self):
        path = self.root / "config.json"
        path.write_text("{oops", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)

    def test_empty_back_keys_preserved(self):
        data = json.loads(json.dumps(self.base))
        data["flow"]["back_keys"] = []
        cfg = load_config(self.write(data))
        self.assertEqual(cfg.flow.back_keys, [])

    def test_default_back_keys(self):
        cfg = load_config(self.write(self.base))
        self.assertEqual(cfg.flow.back_keys, ["esc"])

    def test_invalid_threshold(self):
        data = json.loads(json.dumps(self.base))
        data["vision"]["threshold"] = 1.5
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_invalid_interval(self):
        data = json.loads(json.dumps(self.base))
        data["flow"]["click_interval"] = -1
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_invalid_scale(self):
        data = json.loads(json.dumps(self.base))
        data["vision"]["scales"] = [0.01]
        with self.assertRaises(ConfigError):
            load_config(self.write(data))

    def test_validate_after_mutation(self):
        cfg = load_config(self.write(self.base))
        cfg.vision.threshold = 5
        with self.assertRaises(ConfigError):
            validate_config(cfg)
        cfg.vision.threshold = 0.8
        cfg.mouse.settle = -1
        with self.assertRaises(ConfigError):
            validate_config(cfg)

    def test_missing_template_warning(self):
        data = json.loads(json.dumps(self.base))
        data["apps"]["game"]["templates"]["start_button"] = ["missing.png"]
        cfg = load_config(self.write(data))
        self.assertEqual(cfg.app.template_objects, [])
        self.assertTrue(any("missing.png" in w for w in cfg.warnings))


if __name__ == "__main__":
    unittest.main()
