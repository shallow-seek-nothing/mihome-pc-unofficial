"""Install/enable state and hot-start runtime tests for optional plugins."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc.plugin_manager import (  # noqa: E402
    PluginManager, PluginManagerError,
)


class FakePlugin:
    def __init__(self, pid="tray", available=True, enabled=True):
        self.id = pid
        self.name = pid
        self.version = "1.0.0"
        self.description = "fake"
        self.usage = "fake --help"
        self.platforms = ("Test",)
        self.unsupported_platforms = ("Windows 7",)
        self.platform_note = "fake platform"
        self.dependencies = ()
        self._available = available
        self._enabled = enabled

    def enabled(self):
        return self._enabled

    def available(self):
        return self._available, ("" if self._available else "not available")


class FakeRuntime:
    def __init__(self):
        self.running = set()
        self.started = []
        self.stopped = []
        self.fail = set()

    def start(self, plugin):
        if plugin.id in self.fail:
            raise RuntimeError("start failed")
        self.running.add(plugin.id)
        self.started.append(plugin.id)

    def stop(self, plugin_id):
        self.running.discard(plugin_id)
        self.stopped.append(plugin_id)

    def is_running(self, plugin_id):
        return plugin_id in self.running


class PluginManagerTests(unittest.TestCase):
    def _manager(self, directory, runtime=None):
        return PluginManager(data_dir=directory, catalog=[
            ("desktop", FakePlugin("tray")),
            ("tool", FakePlugin("tool1")),
        ], runtime=runtime)

    def test_fresh_state_is_not_installed_and_not_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self._manager(directory)
            overview = manager.overview()
            self.assertEqual([item["id"] for item in overview["desktop"]],
                             ["tray"])
            self.assertEqual([item["id"] for item in overview["tools"]],
                             ["tool1"])
            for item in overview["desktop"] + overview["tools"]:
                self.assertFalse(item["installed"])
                self.assertFalse(item["enabled"])
                self.assertFalse(item["active"])
            self.assertEqual(manager.active_plugins("desktop"), [])
            self.assertEqual(manager.active_plugins("tool"), [])
            self.assertFalse(os.path.exists(manager.state_path()))

    def test_install_enable_disable_uninstall_persist(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self._manager(directory)
            installed = manager.install("tool1")
            self.assertTrue(installed["installed"])
            self.assertFalse(installed["enabled"])
            self.assertEqual(manager.active_plugins("tool"), [])
            enabled = manager.enable("tool1")
            self.assertTrue(enabled["enabled"])
            self.assertTrue(enabled["active"])
            self.assertEqual([p.id for p in manager.active_plugins("tool")],
                             ["tool1"])

            reloaded = self._manager(directory)
            info = reloaded.describe("tool1")
            self.assertTrue(info["installed"])
            self.assertTrue(info["enabled"])
            self.assertEqual([p.id for p in reloaded.active_plugins("tool")],
                             ["tool1"])

            disabled = reloaded.disable("tool1")
            self.assertTrue(disabled["installed"])
            self.assertFalse(disabled["enabled"])
            self.assertEqual(reloaded.active_plugins("tool"), [])
            uninstalled = reloaded.uninstall("tool1")
            self.assertFalse(uninstalled["installed"])
            self.assertFalse(uninstalled["enabled"])
            self.assertEqual(self._manager(directory).active_plugins("tool"),
                             [])

    def test_errors_for_unknown_unavailable_not_installed_and_env_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = PluginManager(data_dir=directory, catalog=[
                ("tool", FakePlugin("ok")),
                ("tool", FakePlugin("missing", available=False)),
                ("tool", FakePlugin("env_off", enabled=False)),
            ])
            with self.assertRaises(PluginManagerError) as unknown:
                manager.install("nope")
            self.assertEqual(unknown.exception.code, "unknown_plugin")
            with self.assertRaises(PluginManagerError) as unavailable:
                manager.install("missing")
            self.assertEqual(unavailable.exception.code, "unavailable")
            with self.assertRaises(PluginManagerError) as missing:
                manager.enable("ok")
            self.assertEqual(missing.exception.code, "not_installed")
            manager.install("env_off")
            with self.assertRaises(PluginManagerError) as env_off:
                manager.enable("env_off")
            self.assertEqual(env_off.exception.code, "disabled_by_env")
            with self.assertRaises(PluginManagerError):
                manager.disable("nope")

    def test_desktop_runtime_hot_start_stop_and_failure_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime()
            manager = self._manager(directory, runtime=runtime)
            manager.install("tray")
            self.assertEqual(runtime.started, [])
            info = manager.enable("tray")
            self.assertTrue(info["enabled"])
            self.assertTrue(info["running"])
            self.assertEqual(runtime.started, ["tray"])
            info = manager.disable("tray")
            self.assertFalse(info["running"])
            self.assertEqual(runtime.stopped, ["tray"])

            runtime.fail.add("tray")
            with self.assertRaises(PluginManagerError) as failed:
                manager.enable("tray")
            self.assertEqual(failed.exception.code, "runtime_start_failed")
            self.assertFalse(manager.describe("tray")["enabled"])
            self.assertFalse(manager.describe("tray")["running"])
            self.assertIn("start failed", manager.describe("tray")["runtime_error"])

            runtime.fail.clear()
            manager.enable("tray")
            self.assertTrue(manager.describe("tray")["running"])
            info = manager.uninstall("tray")
            self.assertFalse(info["installed"])
            self.assertEqual(runtime.stopped[-1], "tray")

    def test_start_active_desktop_records_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime()
            manager = self._manager(directory, runtime=runtime)
            manager.install("tray")
            manager.enable("tray")
            runtime.running.clear()
            runtime.fail.add("tray")
            errors = manager.start_active_desktop()
            self.assertEqual(errors[0][0], "tray")
            self.assertTrue(manager.describe("tray")["runtime_error"])

    def test_real_optional_plugins_default_off_and_active_after_enable(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict(os.environ,
                                {"MIHOME_PC_HOME": directory}):
            from mihome_pc.plugins import optional_cli_plugins
            self.assertEqual(list(optional_cli_plugins()), [])
            manager = PluginManager(data_dir=directory)
            ids = {item["id"] for item in manager.overview()["tools"]}
            self.assertIn("agent_cli", ids)
            self.assertIn("bluetooth", ids)
            manager.install("agent_cli")
            manager.enable("agent_cli")
            self.assertEqual([p.id for p in optional_cli_plugins()],
                             ["agent_cli"])


if __name__ == "__main__":
    unittest.main()
