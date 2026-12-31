"""Tests for the Linux BlueZ read-only BLE backend (fakes, no real BlueZ)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc.plugins import ble_linux  # noqa: E402


def _objects():
    return {
        "/org/bluez/hci0": {
            "org.bluez.Adapter1": {
                "Address": {"type": "s", "data": "02:00:00:00:00:01"},
                "Alias": {"type": "s", "data": "laptop"},
                "Powered": {"type": "b", "data": True},
            }
        },
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
            "org.bluez.Device1": {
                "Address": {"type": "s", "data": "AA:BB:CC:DD:EE:FF"},
                "AddressType": {"type": "s", "data": "public"},
                "Name": {"type": "s", "data": "电视"},
                "RSSI": {"type": "n", "data": -71},
                "UUIDs": {"type": "as",
                          "data": ["0000fe95-0000-1000-8000-00805f9b34fb"]},
                "ManufacturerData": {"type": "a{qv}", "data": {
                    "911": {"type": "ay", "data": [1, 2, 3, 4]},
                }},
                "ServiceData": {"type": "a{sv}", "data": {
                    "0000fe95-0000-1000-8000-00805f9b34fb":
                        {"type": "ay", "data": [7, 8, 9]},
                }},
            }
        },
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/service0010": {
            "org.bluez.GattService1": {
                "UUID": {"type": "s", "data": "0000180a-0000-1000-8000-00805f9b34fb"},
            }
        },
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/service0010/char0011": {
            "org.bluez.GattCharacteristic1": {
                "UUID": {"type": "s", "data": "00002a29-0000-1000-8000-00805f9b34fb"},
                "Flags": {"type": "as", "data": ["read"]},
            }
        },
    }


class FakeProc:
    def __init__(self, command, **kwargs):
        self.command = command
        self.returncode = None
        self.waited = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.waited = True
        self.returncode = 0
        return 0

    def terminate(self):
        self.returncode = -15


class BleLinuxTests(unittest.TestCase):
    def test_status_known_and_device_fields(self):
        with mock.patch.object(ble_linux, "_managed_objects",
                               return_value=_objects()):
            status = ble_linux.run_linux_backend("status")
            known = ble_linux.run_linux_backend("known")
        self.assertEqual(status["backend"], "bluez")
        self.assertTrue(status["bluetooth_available"])
        self.assertEqual(status["bluetooth_radios"][0]["state"], "On")
        self.assertEqual(known["count"], 1)
        device = known["devices"][0]
        self.assertEqual(device["address"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(device["name"], "电视")
        self.assertEqual(device["rssi"], -71)
        self.assertEqual(device["manufacturer_data"],
                         [{"company_id": 911, "data_hex": "01020304"}])
        self.assertEqual(device["service_data"][0]["data_hex"], "070809")
        self.assertEqual(device["service_uuids"][0],
                         "0000fe95-0000-1000-8000-00805f9b34fb")

    def test_scan_uses_bluetoothctl_and_polls_bluez(self):
        created = []

        def fake_popen(command, **kwargs):
            proc = FakeProc(command, **kwargs)
            created.append(proc)
            return proc

        with mock.patch.object(ble_linux, "_which",
                               return_value="/usr/bin/bluetoothctl"), \
             mock.patch.object(ble_linux, "_managed_objects",
                               return_value=_objects()), \
             mock.patch.object(ble_linux.subprocess, "Popen",
                               side_effect=fake_popen), \
             mock.patch.object(ble_linux.time, "sleep", return_value=None):
            result = ble_linux.run_linux_backend("scan", {"Seconds": 1})
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 1)
        self.assertGreaterEqual(result["devices"][0]["seen_count"], 1)
        self.assertIn("--timeout", created[0].command)
        self.assertIn("scan", created[0].command)
        self.assertTrue(created[0].waited)

    def test_inspect_lists_services_and_refuses_unresolved_gatt(self):
        with mock.patch.object(ble_linux, "_managed_objects",
                               return_value=_objects()):
            result = ble_linux.run_linux_backend(
                "inspect", {"Address": "aa:bb:cc:dd:ee:ff"})
        self.assertEqual(result["address"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(result["service_count"], 1)
        self.assertEqual(result["services"][0]["uuid"],
                         "0000180a-0000-1000-8000-00805f9b34fb")
        self.assertEqual(
            result["services"][0]["characteristics"][0]["properties"], "read")

        objects = _objects()
        for path in list(objects):
            if "/service" in path:
                del objects[path]
        with mock.patch.object(ble_linux, "_managed_objects",
                               return_value=objects), \
                self.assertRaises(ble_linux.BleLinuxError) as caught:
            ble_linux.run_linux_backend(
                "inspect", {"Address": "AA:BB:CC:DD:EE:FF"})
        self.assertEqual(caught.exception.code, "gatt_unavailable")

    def test_inspect_missing_device(self):
        with mock.patch.object(ble_linux, "_managed_objects",
                               return_value=_objects()), \
                self.assertRaises(ble_linux.BleLinuxError) as caught:
            ble_linux.run_linux_backend(
                "inspect", {"Address": "00:00:00:00:00:00"})
        self.assertEqual(caught.exception.code, "device_not_found")


if __name__ == "__main__":
    unittest.main()
