"""在临时仓库中验证创建命令和市场索引自检。"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class NewPluginTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        shutil.copytree(ROOT / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        self.index = self.repo / "package.v3.json"
        self.index.write_text("{}\n", encoding="utf-8")

    def script(self, filename, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(self.repo / "scripts" / filename), *args],
            cwd=self.repo, capture_output=True, encoding="utf-8",
        )

    def create(self, plugin_id, name):
        return self.script("new_plugin.py", plugin_id, "--name", name, "--description", "测试市场登记")

    def test_two_plugins_keep_independent_entries(self):
        name = '媒体 "周报"'
        self.assertEqual(self.create("MediaReport", name).returncode, 0)
        first = json.loads(self.index.read_text(encoding="utf-8"))["MediaReport"]
        self.assertEqual(self.create("LibraryAudit", "媒体库核查").returncode, 0)
        catalog = json.loads(self.index.read_text(encoding="utf-8"))
        self.assertEqual(catalog["MediaReport"], first)
        self.assertEqual(first["name"], name)
        self.assertEqual(catalog["LibraryAudit"]["version"], "1.0.0")
        check = self.script("check_versions.py")
        self.assertEqual(check.returncode, 0, check.stdout)

    def test_conflicts_preserve_index_and_existing_source(self):
        self.assertEqual(self.create("MediaReport", "媒体周报").returncode, 0)
        index_before = self.index.read_bytes()
        source = self.repo / "plugins.v3/mediareport/__init__.py"
        source_before = source.read_bytes()
        for plugin_id in ("MediaReport", "MediaREPORT", "../other", "class"):
            with self.subTest(plugin_id=plugin_id):
                self.assertNotEqual(self.create(plugin_id, "重复插件").returncode, 0)
                self.assertEqual(self.index.read_bytes(), index_before)
                self.assertEqual(source.read_bytes(), source_before)

        # 模拟手动新增源码但漏登市场索引，创建命令也应保护已有源码。
        self.index.write_text("{}", encoding="utf-8")
        self.assertNotEqual(self.create("MediaReport", "已有目录").returncode, 0)
        self.assertEqual(source.read_bytes(), source_before)
        self.assertEqual(self.index.read_text(encoding="utf-8"), "{}")
        self.assertFalse((self.repo / "package.v3.json.tmp").exists())
        check = self.script("check_versions.py")
        self.assertNotEqual(check.returncode, 0)
        self.assertIn("未登记源码目录", check.stdout)
