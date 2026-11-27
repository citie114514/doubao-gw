# -*- coding: utf-8 -*-
"""config 模块 + 推理档位单测（离线，不碰网络）。"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from doubao_gw.config import CFG, Config, clamp_effort
from doubao_gw.protocol import clamp_effort_str


class TestClampEffort(unittest.TestCase):
    def test_int_range(self):
        self.assertEqual(clamp_effort(0), 0)
        self.assertEqual(clamp_effort(5), 5)
        self.assertEqual(clamp_effort(9), 5)      # 超上界收敛
        self.assertEqual(clamp_effort(-3), 0)     # 超下界收敛

    def test_text_levels(self):
        self.assertEqual(clamp_effort("minimal"), 0)
        self.assertEqual(clamp_effort("low"), 2)
        self.assertEqual(clamp_effort("medium"), 3)
        self.assertEqual(clamp_effort("high"), 5)
        self.assertEqual(clamp_effort("HIGH"), 5)  # 大小写

    def test_garbage_falls_to_default(self):
        self.assertEqual(clamp_effort(None), 0)
        self.assertEqual(clamp_effort(""), 0)
        self.assertEqual(clamp_effort("not-a-number"), 0)

    def test_clamp_effort_str(self):
        self.assertEqual(clamp_effort_str(5), "5")
        self.assertEqual(clamp_effort_str("high"), "5")
        self.assertEqual(clamp_effort_str(99), "5")
        self.assertEqual(clamp_effort_str(None, "3"), "3")


class TestConfigSaveLoad(unittest.TestCase):
    def setUp(self):
        # 用临时目录，避免污染真实 data/config.json
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = Config()
        self.cfg._values = dict(self.cfg._values)  # copy
        # 打桩 CONFIG_FILE
        self._orig = None
        import doubao_gw.config as cm
        self._orig = cm.CONFIG_FILE
        self._cm = cm
        cm.CONFIG_FILE = Path(self._tmp.name) / "config.json"

    def tearDown(self):
        self._cm.CONFIG_FILE = self._orig
        self._tmp.cleanup()

    def test_save_and_reload_roundtrip(self):
        self.cfg.save({"default_reasoning_effort": 4, "min_interval": 2.5,
                       "checkin_hours": [9, 21], "ephemeral": False})
        disk = json.loads((self._cm.CONFIG_FILE).read_text(encoding="utf-8"))
        self.assertEqual(disk["default_reasoning_effort"], 4)
        self.assertEqual(disk["min_interval"], 2.5)
        self.assertEqual(disk["checkin_hours"], [9, 21])
        self.assertFalse(disk["ephemeral"])
        # 重读
        c2 = Config().load()
        # load 会从模块 CONFIG_FILE 读 —— 已被我们打桩，直接验证磁盘即可

    def test_bool_coercion(self):
        v, _ = self.cfg.save({"ephemeral": "0"})
        self.assertFalse(v["ephemeral"])
        v, _ = self.cfg.save({"checkin_enabled": "yes"})
        self.assertTrue(v["checkin_enabled"])

    def test_hours_filter_invalid(self):
        v, _ = self.cfg.save({"checkin_hours": [9, 99, -1, 21]})
        self.assertEqual(v["checkin_hours"], [9, 21])   # 非法时点被剔除

    def test_unknown_keys_not_written(self):
        v, _ = self.cfg.save({"not_a_key": 1, "min_interval": 2})
        self.assertNotIn("not_a_key", v)
        self.assertEqual(v["min_interval"], 2)

    def test_host_port_marked_restart(self):
        v, need = self.cfg.save({"port": 9999, "min_interval": 3})
        self.assertIn("port", need)
        self.assertNotIn("min_interval", need)
        self.assertEqual(v["port"], 9999)   # 落盘但不热生效

    def test_api_key_persist(self):
        # __keep__ 哨兵在 server._settings_post 层处理（防面板误清空）；
        # config 层只负责忠实地存。
        v, _ = self.cfg.save({"api_key": "sk-abc"})
        self.assertEqual(v["api_key"], "sk-abc")


if __name__ == "__main__":
    unittest.main(verbosity=2)
