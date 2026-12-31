"""Plugin security-boundary tests: ProviderView, Request seams, secret store."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import credstore, plugin_secrets  # noqa: E402
from mihome_pc.kernel import Request  # noqa: E402
from mihome_pc.plugin_secrets import PluginSecretError, PluginSecretStore  # noqa: E402
from mihome_pc.providers.view import PROVIDER_METHODS, ProviderView  # noqa: E402
from mihome_pc.web import server as web_server  # noqa: E402
from test_web import ServerFixture  # noqa: E402


class DummyLoginFlow:
    def __init__(self):
        self.qr_png = b"png"
        self.credentials = object()
        self.started = 0

    def start(self):
        self.started += 1
        return "waiting"

    def status(self):
        return {"state": "idle"}


class DummyRegistry:
    def manifest(self):
        return [{"id": "demo", "name": "Demo"}]


class DummyServer:
    def __init__(self):
        self.plugins = DummyRegistry()
        self.update_manager = object()


class DummyHandler:
    def __init__(self):
        self.provider = web_server.DemoProvider()
        self.credentials_path = os.path.join("C:\\secret", "credentials.json")
        self.login_flow = DummyLoginFlow()
        self.server = DummyServer()
        self.logout_calls = 0

    def _logout(self):
        self.logout_calls += 1
        return {"ok": True}

    def _credentials_status(self):
        return {"credentials": False, "credentials_error": ""}


class ProviderViewTests(unittest.TestCase):
    def test_public_service_methods_forwarded(self):
        view = ProviderView(web_server.DemoProvider())
        self.assertTrue(set(PROVIDER_METHODS))
        self.assertEqual(len(view.devices()), 6)
        self.assertIn("demo", view.homes())

    def test_credentials_client_and_internals_blocked(self):
        view = ProviderView(web_server.DemoProvider())
        for forbidden in ("credentials", "client", "session", "pass_token",
                          "service_token", "ssecurity", "_refresher",
                          "_refresh_lock", "_ProviderView__target", "__dict__",
                          "_data_dir", "logger", "handler"):
            with self.assertRaises(AttributeError, msg=forbidden):
                getattr(view, forbidden)
        with self.assertRaises(AttributeError):
            view.credentials = object()
        self.assertNotIn("credentials", dir(view))
        self.assertNotIn("client", dir(view))

    def test_cloud_provider_view_hides_real_credentials(self):
        credentials = type("C", (), {
            "user_id": "1", "c_user_id": "c", "service_token": "SERVICE",
            "ssecurity": "SSEC", "pass_token": "PASS", "device_id": "d",
            "sid": "mijia",
        })()

        class StubClient:
            base_url = "https://example.test"

            def devices(self):
                return {"list": []}

        provider = web_server.CloudProvider(credentials, client=StubClient())
        view = ProviderView(provider)
        self.assertNotIn("PASS", repr(view))
        for forbidden in ("credentials", "client", "pass_token",
                          "service_token", "ssecurity", "_refresher"):
            with self.assertRaises(AttributeError):
                getattr(view, forbidden)


class RequestBoundaryTests(unittest.TestCase):
    def test_request_provider_is_a_restricted_view(self):
        handler = DummyHandler()
        request = Request(handler, "GET", "/api/x", route_plugin="demo_plugin")
        self.assertIsInstance(request.provider, ProviderView)
        self.assertEqual(request.provider_name, "DemoProvider")
        self.assertEqual(len(request.provider.devices()), 6)
        for forbidden in ("handler", "credentials_path", "provider_state"):
            self.assertFalse(hasattr(request, forbidden), forbidden)

    def test_login_flow_facade_hides_credentials(self):
        handler = DummyHandler()
        request = Request(handler, "GET", "/api/qr", route_plugin="account")
        flow = request.login_flow
        self.assertEqual(flow.qr_png, b"png")
        self.assertEqual(flow.start(), "waiting")
        self.assertEqual(handler.login_flow.started, 1)
        self.assertEqual(flow.status(), {"state": "idle"})
        with self.assertRaises(AttributeError):
            _ = flow.credentials
        with self.assertRaises(AttributeError):
            _ = flow._flow

    def test_explicit_host_seams(self):
        handler = DummyHandler()
        request = Request(handler, "POST", "/api/logout", route_plugin="account")
        self.assertEqual(request.logout(), {"ok": True})
        self.assertEqual(handler.logout_calls, 1)
        self.assertEqual(request.plugin_manifest(), [{"id": "demo", "name": "Demo"}])
        self.assertIs(request.update_manager, handler.server.update_manager)
        self.assertEqual(request.credentials_status(),
                         {"credentials": False, "credentials_error": ""})
        protection = request.credential_protection()
        self.assertEqual(protection["mode"], credstore.protection_mode())
        self.assertIn("label", protection)

    def test_request_secrets_are_plugin_namespaced(self):
        handler = DummyHandler()
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch("mihome_pc.providers.support._data_dir",
                            return_value=directory):
            first = Request(handler, "GET", "/api/a",
                            route_plugin="plugin_a")
            second = Request(handler, "GET", "/api/b",
                             route_plugin="plugin_b")
            first.secrets.set("token", "alpha-secret")
            second.secrets.set("token", "beta-secret")
            self.assertEqual(first.secrets.get("token"), "alpha-secret")
            self.assertEqual(second.secrets.get("token"), "beta-secret")
            self.assertEqual(first.secrets.names(), ["token"])
            self.assertNotEqual(first.secrets.path, second.secrets.path)
            anonymous = Request(handler, "GET", "/api/c")
            with self.assertRaises(RuntimeError):
                _ = anonymous.secrets


class PluginSecretStoreTests(unittest.TestCase):
    def test_roundtrip_namespace_delete_and_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            base = os.path.join(directory, "secret-store")
            store = PluginSecretStore("plugin_a", base_dir=base)
            self.assertEqual(store.names(), [])
            store.set("third_party_key", "SECRET-VALUE-123")
            self.assertEqual(store.get("third_party_key"), "SECRET-VALUE-123")
            self.assertEqual(store.names(), ["third_party_key"])
            self.assertEqual(store.protection["mode"],
                             credstore.protection_mode())
            other = PluginSecretStore("plugin_b", base_dir=base)
            self.assertIsNone(other.get("third_party_key"))
            with open(store.path, encoding="utf-8") as handle:
                raw = handle.read()
            if sys.platform.startswith("win"):
                self.assertNotIn("SECRET-VALUE-123", raw)
                self.assertIn("dpapi-user", raw)
            else:
                self.assertEqual(os.stat(store.path).st_mode & 0o777, 0o600)
                self.assertEqual(os.stat(base).st_mode & 0o777, 0o700)
            self.assertTrue(store.delete("third_party_key"))
            self.assertFalse(store.delete("third_party_key"))
            self.assertIsNone(store.get("third_party_key"))
            store.set("a", "1")
            self.assertTrue(store.clear())
            self.assertFalse(store.clear())
            self.assertEqual(store.names(), [])

    def test_invalid_ids_and_names_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for bad in ("", "../evil", "Bad Space", "..", "a/b", "x" * 100):
                with self.assertRaises(PluginSecretError, msg=bad):
                    PluginSecretStore(bad, base_dir=directory)
            store = PluginSecretStore("ok_plugin", base_dir=directory)
            for bad in ("", "a/b", "..", "bad space", "x" * 200):
                with self.assertRaises(PluginSecretError, msg=bad):
                    store.set(bad, "value")
            with self.assertRaises(PluginSecretError):
                store.set("ok", object())
            with self.assertRaises(PluginSecretError):
                store.set("ok", "x" * (plugin_secrets.MAX_SECRET_CHARS + 1))

    def test_file_permission_fallback_is_explicitly_weaker(self):
        with tempfile.TemporaryDirectory() as directory:
            base = os.path.join(directory, "fallback")
            with mock.patch.object(credstore, "dpapi_available",
                                   return_value=False):
                info = credstore.protection_info()
                self.assertEqual(info["mode"], "file-0600")
                self.assertFalse(info["encrypted"])
                self.assertIn("低于 Windows DPAPI", info["label"])
                store = PluginSecretStore("offline_plugin", base_dir=base)
                store.set("k", "plain-value")
                self.assertEqual(store.get("k"), "plain-value")
                self.assertEqual(store.protection["mode"], "file-0600")
                with open(store.path, encoding="utf-8") as handle:
                    raw = handle.read()
                # The fallback is documented as plaintext guarded by modes.
                self.assertIn("plain-value", raw)
                if os.name != "nt":
                    self.assertEqual(os.stat(store.path).st_mode & 0o777,
                                     0o600)


class StatusProtectionTests(unittest.TestCase):
    def test_status_reports_protection_level(self):
        with tempfile.TemporaryDirectory() as directory:
            old_data_dir = web_server._data_dir
            web_server._data_dir = lambda: directory
            fixture = ServerFixture().start()
            try:
                status = fixture.get("/api/status")
                protection = status["credential_protection"]
                self.assertEqual(protection["mode"], credstore.protection_mode())
                self.assertIn("label", protection)
                self.assertEqual(status["provider"], "DemoProvider")
            finally:
                fixture.stop()
                web_server._data_dir = old_data_dir


if __name__ == "__main__":
    unittest.main()
