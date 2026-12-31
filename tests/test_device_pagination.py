"""Device list pagination (>200 devices) tests."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc.providers import support  # noqa: E402
from mihome_pc.web import server as web_server  # noqa: E402
from mihome_pc.xiaomi import cloud  # noqa: E402


class PagingClient:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    def devices(self, home_id=None, start_did=None, limit=200):
        self.calls.append({"home_id": home_id, "start_did": start_did,
                           "limit": limit})
        if not self.pages:
            raise AssertionError("unexpected extra devices page request")
        return self.pages.pop(0)


def _records(start, count):
    return [{"did": "did-%04d" % index, "model": "test.model",
             "name": "设备 %d" % index, "isOnline": True}
            for index in range(start, start + count)]


class DeviceListPaginationTests(unittest.TestCase):
    def test_cloud_client_request_body_and_cursor(self):
        session = cloud.Session(user_id="1", service_token="t",
                                ssecurity="s")
        client = cloud.CloudClient(session, base_url="https://api.mijia.tech/app")
        with mock.patch.object(client, "post", return_value={"list": []}) as post:
            client.devices(start_did="did-0199", limit=50)
        path = post.call_args[0][0]
        body = post.call_args[0][1]
        self.assertEqual(path, "/v2/home/device_list_page")
        self.assertEqual(body["start_did"], "did-0199")
        self.assertEqual(body["limit"], 50)
        for key in ("getVirtualModel", "getHuamiDevices", "get_split_device",
                    "support_smart_home", "get_cariot_device",
                    "get_third_device", "get_phone_device",
                    "get_miwear_device"):
            self.assertIn(key, body)
        self.assertEqual(body["getHuamiDevices"], 1)
        self.assertNotIn("ssid", body)
        self.assertNotIn("bssid", body)

    def test_loads_all_pages_over_200(self):
        first = _records(0, 200)
        second = _records(200, 50)
        third = _records(250, 10)
        client = PagingClient([
            {"list": first, "has_more": True, "next_start_did": "did-0199"},
            {"list": second, "has_more": True, "next_start_did": "did-0249"},
            {"list": third, "has_more": False,
             "next_start_did": "must-not-be-requested"},
        ])
        provider = web_server.CloudProvider(None, client=client)
        devices = provider._load_devices(force=True)
        self.assertEqual(len(devices), 260)
        self.assertEqual(devices[0]["did"], "did-0000")
        self.assertEqual(devices[-1]["did"], "did-0259")
        self.assertEqual([call["start_did"] for call in client.calls],
                         [None, "did-0199", "did-0249"])
        self.assertEqual(client.calls[1]["limit"], 200)
        # Cache is still used when not forced.
        before = len(client.calls)
        self.assertEqual(len(provider._load_devices()), 260)
        self.assertEqual(len(client.calls), before)

    def test_provider_devices_endpoint_returns_more_than_200(self):
        pages = [
            {"list": _records(0, 200), "has_more": True,
             "next_start_did": "did-0199"},
            {"list": _records(200, 60), "has_more": False},
        ]

        class Client(PagingClient):
            def homes(self):
                return {"homelist": [{
                    "id": "h1", "name": "测试家庭", "uid": "1",
                    "shareflag": 0, "permit_level": 10,
                    "dids": ["did-%04d" % i for i in range(260)],
                    "roomlist": [],
                }]}

        client = Client(pages)
        provider = web_server.CloudProvider(None, client=client)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(support, "_data_dir",
                                   return_value=directory), \
                mock.patch.object(provider, "view",
                                   side_effect=lambda did, refresh=False: {
                                       "did": did, "state": {}, "state_seen": {}}):
            result = provider.devices()
        self.assertEqual(len(result), 260)
        self.assertEqual(result[0]["did"], "did-0000")
        self.assertEqual(result[-1]["did"], "did-0259")

    def test_legacy_response_without_has_more_is_single_page(self):
        client = PagingClient([{"list": _records(0, 5)}])
        provider = web_server.CloudProvider(None, client=client)
        devices = provider._load_devices(force=True)
        self.assertEqual(len(devices), 5)
        self.assertEqual(len(client.calls), 1)

    def test_dedupes_dids_and_stops_on_repeated_cursor(self):
        client = PagingClient([
            {"list": _records(0, 3), "has_more": True,
             "next_start_did": "cursor-1"},
            {"list": _records(0, 3), "has_more": True,
             "next_start_did": "cursor-1"},
        ])
        provider = web_server.CloudProvider(None, client=client)
        devices = provider._load_devices(force=True)
        self.assertEqual([item["did"] for item in devices],
                         ["did-0000", "did-0001", "did-0002"])
        self.assertEqual(len(client.calls), 2)

    def test_stops_on_missing_cursor_or_empty_page(self):
        client = PagingClient([
            {"list": [], "has_more": True, "next_start_did": "cursor-1"},
            {"list": _records(0, 2), "has_more": True},
        ])
        provider = web_server.CloudProvider(None, client=client)
        devices = provider._load_devices(force=True)
        self.assertEqual(devices, [])
        self.assertEqual(len(client.calls), 1)

    def test_page_cap_prevents_unbounded_loop(self):
        pages = [{"list": _records(i, 1), "has_more": True,
                  "next_start_did": "cursor-%d" % (i + 1)}
                 for i in range(10)]
        client = PagingClient(pages)
        provider = web_server.CloudProvider(None, client=client)
        provider.MAX_DEVICE_PAGES = 3
        devices = provider._load_devices(force=True)
        self.assertEqual(len(devices), 3)
        self.assertEqual(len(client.calls), 3)
        self.assertIn("上限", provider.devices_warning())
        from mihome_pc.providers.view import ProviderView
        view = ProviderView(provider)
        self.assertIn("devices_warning", dir(view))
        self.assertIn("上限", view.devices_warning())

    def test_warning_when_cursor_points_to_missing_or_repeated_page(self):
        client = PagingClient([
            {"list": _records(0, 200), "has_more": True,
             "next_start_did": "did-deleted"},
            {"list": [], "has_more": True,
             "next_start_did": "did-deleted-2"},
        ])
        provider = web_server.CloudProvider(None, client=client)
        devices = provider._load_devices(force=True)
        self.assertEqual(len(devices), 200)
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(provider.devices_warning())

        client2 = PagingClient([
            {"list": _records(0, 1), "has_more": True},
        ])
        provider2 = web_server.CloudProvider(None, client=client2)
        self.assertEqual(len(provider2._load_devices(force=True)), 1)
        self.assertIn("游标", provider2.devices_warning())

    def test_has_more_string_is_understood(self):
        client = PagingClient([
            {"list": _records(0, 1), "has_more": "true",
             "next_start_did": "c1"},
            {"list": _records(1, 1), "has_more": "false"},
        ])
        provider = web_server.CloudProvider(None, client=client)
        self.assertEqual(len(provider._load_devices(force=True)), 2)
        self.assertEqual(len(client.calls), 2)


if __name__ == "__main__":
    unittest.main()
