"""Tests for the optional read-only Bluetooth LE CLI plugin."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import cli, logs  # noqa: E402
from mihome_pc.plugins.bluetooth_cli import (  # noqa: E402
    BluetoothCliError, BluetoothCliPlugin,
)


class BluetoothCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ,
                                  {"MIHOME_PC_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(logs.shutdown)

    def _plugin(self, **kwargs):
        values = {"env": {}, "platform_name": "win32",
                  "windows_version": (10, 0)}
        values.update(kwargs)
        return BluetoothCliPlugin(**values)

    def _run(self, plugin, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("mihome_pc.plugins.optional_cli_plugins",
                        return_value=(plugin,)), \
             redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_platform_availability_and_metadata(self):
        plugin = self._plugin()
        self.assertEqual(plugin.available(), (True, ""))
        supported = BluetoothCliPlugin(platform_name="linux",
                                       linux_tools=True)
        self.assertEqual(supported.available(), (True, ""))
        no_tools = BluetoothCliPlugin(platform_name="linux",
                                      linux_tools=False)
        ok, reason = no_tools.available()
        self.assertFalse(ok)
        self.assertIn("BlueZ", reason)
        other = BluetoothCliPlugin(platform_name="darwin")
        ok, reason = other.available()
        self.assertFalse(ok)
        self.assertIn("Windows", reason)
        old = BluetoothCliPlugin(platform_name="win32",
                                 windows_version=(6, 1))
        ok, reason = old.available()
        self.assertFalse(ok)
        self.assertIn("Windows 7", reason)
        self.assertTrue(plugin.enabled())
        self.assertFalse(self._plugin(env={"MIHOME_PC_BLUETOOTH": "0"})
                         .enabled())
        self.assertIn("Windows 10/11", plugin.platforms)
        self.assertIn("Linux", plugin.platforms)
        self.assertIn("Windows 7", plugin.unsupported_platforms)
        self.assertTrue(any("PowerShell" in item
                            for item in plugin.dependencies))
        self.assertTrue(any("BlueZ" in item for item in plugin.dependencies))
        self.assertIn("不添加设备", plugin.description)
        disabled = BluetoothCliPlugin(env={"MIHOME_PC_BLUETOOTH": "0"},
                                      platform_name="linux", linux_tools=True)
        ok, reason = disabled.available()
        self.assertFalse(ok)
        self.assertIn("MIHOME_PC_BLUETOOTH", reason)

    def test_linux_backend_routing(self):
        plugin = self._plugin(platform_name="linux", linux_tools=True)
        payload = {"ok": True, "action": "status", "backend": "bluez",
                   "bluetooth_available": True, "bluetooth_radios": []}
        with mock.patch("mihome_pc.plugins.ble_linux.run_linux_backend",
                        return_value=payload) as run:
            code, out, err = self._run(plugin, [
                "bluetooth", "status", "--compact"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["backend"], "bluez")
        self.assertEqual(run.call_args[0][0], "status")

    def test_linux_scan_with_missing_rssi_keeps_backend_and_does_not_crash(self):
        plugin = self._plugin(platform_name="linux", linux_tools=True)
        raw = {
            "ok": True, "action": "scan", "backend": "bluez",
            "seconds": 2, "count": 2, "devices": [
                {"address": "AA:BB:CC:DD:EE:01", "name": "no-rssi",
                 "rssi": None, "service_uuids": [], "manufacturer_data": [],
                 "service_data": [], "seen_count": 1},
                {"address": "AA:BB:CC:DD:EE:02", "name": "near",
                 "rssi": -50, "service_uuids": [], "manufacturer_data": [],
                 "service_data": [], "seen_count": 1},
            ],
        }
        with mock.patch("mihome_pc.plugins.ble_linux.run_linux_backend",
                        return_value=raw):
            code, out, err = self._run(plugin, [
                "bluetooth", "scan", "--seconds", "2", "--compact"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["backend"], "bluez")
        self.assertEqual([item["name"] for item in payload["devices"]],
                         ["near", "no-rssi"])
        self.assertIsNone(payload["devices"][1]["rssi"])

        known_raw = {
            "ok": True, "action": "known", "backend": "bluez",
            "count": 1, "devices": [{
                "address": "AA:BB:CC:DD:EE:01", "name": "no-rssi",
                "rssi": None,
            }],
        }
        with mock.patch("mihome_pc.plugins.ble_linux.run_linux_backend",
                        return_value=known_raw):
            code, out, err = self._run(plugin, [
                "bluetooth", "known", "--compact"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["backend"], "bluez")

    def test_status_convenience_json_and_backend_error(self):
        plugin = self._plugin()
        calls = []

        def backend(action, params=None, timeout=20.0):
            calls.append((action, params, timeout))
            if action == "status":
                return {"ok": True, "action": "status",
                        "radio_access": "Allowed",
                        "bluetooth_available": True,
                        "bluetooth_radios": [{"name": "BT", "state": "On"}]}
            raise BluetoothCliError("device_not_found", 1,
                                    code="device_not_found")

        with mock.patch("mihome_pc.plugins.bluetooth_cli._run_backend",
                        side_effect=backend):
            code, out, err = self._run(plugin, [
                "bluetooth", "status", "--compact"])
            self.assertEqual(code, 0, err)
            self.assertEqual(out.count("\n"), 1)
            payload = json.loads(out)
            self.assertEqual(payload["action"], "status")
            self.assertTrue(payload["bluetooth_available"])

            code, out, err = self._run(plugin, [
                "bluetooth", "inspect", "AA:BB:CC:DD:EE:FF", "--compact"])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            payload = json.loads(err)
            self.assertEqual(payload["code"], "device_not_found")
        self.assertEqual(calls[0][0], "status")

    def test_scan_sorts_decodes_service_data_and_raw_flag(self):
        plugin = self._plugin()
        raw = {
            "ok": True,
            "action": "scan",
            "seconds": 3,
            "count": 2,
            "devices": [
                {"address": "AA:BB:CC:DD:EE:01", "name": "far",
                 "rssi": -90, "service_uuids": [],
                 "manufacturer_data": [], "data_sections": [
                     {"type": 22, "hex": "95fe010203"}]},
                {"address": "AA:BB:CC:DD:EE:02", "name": "near",
                 "rssi": -50, "service_uuids": ["0000fe95-0000-1000-8000-00805f9b34fb"],
                 "manufacturer_data": [{"company_id": 911, "data_hex": "0a10"}],
                 "data_sections": [
                     {"type": 255, "hex": "8f030a10"}]},
            ],
        }

        with mock.patch("mihome_pc.plugins.bluetooth_cli._run_backend",
                        return_value=raw):
            code, out, err = self._run(plugin, [
                "bluetooth", "scan", "--seconds", "3", "--compact"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual([item["name"] for item in payload["devices"]],
                             ["near", "far"])
            self.assertNotIn("data_sections", payload["devices"][1])
            self.assertEqual(
                payload["devices"][1]["service_data"][0]["uuid"],
                "0000fe95-0000-1000-8000-00805f9b34fb")
            self.assertEqual(
                payload["devices"][1]["service_data"][0]["data_hex"],
                "010203")

            code, out, err = self._run(plugin, [
                "bluetooth", "scan", "--seconds", "3", "--raw", "--compact"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertIn("data_sections", payload["devices"][1])

    def test_known_extracts_device_address(self):
        plugin = self._plugin()
        raw = {
            "ok": True, "action": "known", "count": 1,
            "devices": [{
                "id": "BluetoothLE#BluetoothLEcc:c5:30:90:df:d9-d0:62:2c:85:44:50",
                "name": "Demo BLE Band",
                "enabled": True,
            }],
        }
        with mock.patch("mihome_pc.plugins.bluetooth_cli._run_backend",
                        return_value=raw):
            code, out, err = self._run(plugin, [
                "bluetooth", "known", "--compact"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["devices"][0]["address"],
                         "D0:62:2C:85:44:50")
        self.assertEqual(payload["devices"][0]["name"],
                         "Demo BLE Band")

    def test_usage_validation_is_structured_and_does_not_call_backend(self):
        plugin = self._plugin()
        with mock.patch("mihome_pc.plugins.bluetooth_cli._run_backend") as call:
            code, out, err = self._run(plugin, [
                "bluetooth", "scan", "--seconds", "0", "--compact"])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertEqual(json.loads(err)["code"], "invalid_argument")
            code, out, err = self._run(plugin, [
                "bluetooth", "inspect", "not-a-mac", "--compact"])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(err)["code"], "invalid_argument")
            code, out, err = self._run(plugin, ["bluetooth"])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(err)["code"], "usage_error")
            self.assertFalse(call.called)

    def test_argparse_errors_in_bluetooth_tree_are_json(self):
        plugin = self._plugin()
        # Use the real parser factory but inject only this optional plugin.
        err = io.StringIO()
        with mock.patch("mihome_pc.plugins.optional_cli_plugins",
                        return_value=(plugin,)), redirect_stderr(err), \
                self.assertRaises(SystemExit) as caught:
            cli.build_parser().parse_args([
                "bluetooth", "scan", "--seconds", "not-a-number"])
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(json.loads(err.getvalue())["code"], "usage_error")


if __name__ == "__main__":
    unittest.main()
