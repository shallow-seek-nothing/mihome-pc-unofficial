"""Provider-layer split tests: compatibility aliases and capability mixins."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import providers  # noqa: E402
from mihome_pc.providers import (  # noqa: E402
    cloud_base, cloud_devices, cloud_homes, cloud_messages, cloud_scenes,
)
from mihome_pc.web import server as web_server  # noqa: E402


class ProviderSplitTests(unittest.TestCase):
    def test_server_reexports_compatibility_aliases(self):
        self.assertIs(web_server.Provider, providers.Provider)
        self.assertIs(web_server.DemoProvider, providers.DemoProvider)
        self.assertIs(web_server.CloudProvider, providers.CloudProvider)
        self.assertEqual(providers.Provider.__module__, "mihome_pc.providers.base")
        self.assertEqual(providers.DemoProvider.__module__,
                         "mihome_pc.providers.demo")
        self.assertEqual(providers.CloudProvider.__module__,
                         "mihome_pc.providers.cloud")

    def test_cloud_provider_is_composed_from_capability_mixins(self):
        self.assertTrue(issubclass(providers.CloudProvider, providers.Provider))
        for mixin in (cloud_base.CloudBaseMixin,
                      cloud_devices.CloudDevicesMixin,
                      cloud_homes.CloudHomesMixin,
                      cloud_scenes.CloudScenesMixin,
                      cloud_messages.CloudMessagesMixin):
            self.assertTrue(issubclass(providers.CloudProvider, mixin))

    def test_capability_methods_resolve_from_expected_modules(self):
        cls = providers.CloudProvider
        cases = {
            "devices": "mihome_pc.providers.cloud_devices",
            "refresh_states": "mihome_pc.providers.cloud_devices",
            "homes": "mihome_pc.providers.cloud_homes",
            "create_home": "mihome_pc.providers.cloud_homes",
            "scenes": "mihome_pc.providers.cloud_scenes",
            "create_timer": "mihome_pc.providers.cloud_scenes",
            "messages": "mihome_pc.providers.cloud_messages",
            "mark_messages_read": "mihome_pc.providers.cloud_messages",
            "_refresh_service_token": "mihome_pc.providers.cloud_base",
            "_home_records": "mihome_pc.providers.cloud_base",
        }
        for name, module in cases.items():
            method = getattr(cls, name)
            self.assertEqual(method.__module__, module, name)

    def test_static_helper_keeps_staticmethod_contract(self):
        self.assertIsInstance(
            cloud_base.CloudBaseMixin.__dict__.get("_home_dids"), staticmethod)
        self.assertEqual(
            cloud_base.CloudBaseMixin._home_dids(
                {"id": "h", "dids": ["a"], "roomlist": [{"dids": ["b"]}]}),
            {"a", "b"})

    def test_server_module_no_longer_defines_provider_classes(self):
        source_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "mihome_pc", "web", "server.py")
        with open(source_path, encoding="utf-8") as handle:
            source = handle.read()
        for marker in ("class Provider:", "class DemoProvider:",
                       "class CloudProvider:"):
            self.assertNotIn(marker, source)

    def test_cloud_provider_meta_reports_account_facts(self):
        class Credentials:
            user_id = "user-1"

        class Client:
            base_url = "https://example.invalid"

            def devices(self):
                return {"list": []}

        provider = providers.CloudProvider(Credentials(), client=Client())
        with mock.patch("mihome_pc.providers.base._data_dir",
                        return_value=""):
            payload = provider.meta()
        self.assertEqual(payload["user_id"], "user-1")
        self.assertEqual(payload["base_url"], "https://example.invalid")
        self.assertEqual(payload["models"], 0)
        self.assertFalse(payload["demo"])

    def test_cloud_presence_uses_socket(self):
        provider = providers.CloudProvider(None, client=object())
        records = [{"did": "d1", "localip": "192.0.2.1"}]
        with mock.patch.object(provider, "_home_device_records",
                               return_value=records), \
                mock.patch.object(cloud_homes.socket, "create_connection",
                                  side_effect=ConnectionRefusedError):
            result = provider.presence("d1")
        self.assertEqual(result, {"reachable": True, "ip": "192.0.2.1",
                                  "checked": True})

    def test_cloud_wake_lan_uses_socket(self):
        provider = providers.CloudProvider(None, client=object())
        records = [{"did": "d1", "mac": "AA:BB:CC:DD:EE:FF",
                    "localip": "192.0.2.1"}]
        sent = []

        class FakeSocket:
            def __init__(self, *args):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def setsockopt(self, *args):
                pass

            def sendto(self, packet, address):
                sent.append((packet, address))

        with mock.patch.object(provider, "_home_device_records",
                               return_value=records), \
                mock.patch.object(cloud_homes.socket, "socket", FakeSocket):
            result = provider.wake_lan("d1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["sent"], 3)
        self.assertEqual(sent[0][1], ("255.255.255.255", 9))
        self.assertEqual(len(sent[0][0]), 6 + 6 * 16)


if __name__ == "__main__":
    unittest.main()
