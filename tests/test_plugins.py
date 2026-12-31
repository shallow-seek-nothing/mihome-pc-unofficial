"""Plugin kernel, built-in capability graph and route ownership tests."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc.kernel import (  # noqa: E402
    Plugin, PluginError, PluginRegistry,
)
from mihome_pc.plugins import builtin_plugins  # noqa: E402
from mihome_pc.web import server as web_server  # noqa: E402
from test_web import ServerFixture  # noqa: E402


class _Plugin(Plugin):
    def __init__(self, ident, requires=(), routes=()):
        self.id = ident
        self.name = ident.upper()
        self.requires = requires
        self._routes = list(routes)
        self.setup_called = 0
        self.teardown_called = 0

    def setup(self, api):
        self.setup_called += 1
        for method, path in self._routes:
            (api.get if method == "GET" else api.post)(path, lambda req: {})

    def teardown(self, api):
        self.teardown_called += 1


class KernelTests(unittest.TestCase):
    def test_dependencies_are_ordered(self):
        registry = PluginRegistry([_Plugin("a", ("b",)), _Plugin("b")]).start()
        self.assertEqual(registry.plugin_ids(), ["b", "a"])
        self.assertTrue(registry.started)

    def test_missing_dependency_rejected(self):
        with self.assertRaises(PluginError):
            PluginRegistry([_Plugin("a", ("missing",))]).start()

    def test_cycle_rejected(self):
        with self.assertRaises(PluginError):
            PluginRegistry([_Plugin("a", ("b",)), _Plugin("b", ("a",))]).start()

    def test_duplicate_route_rejected(self):
        registry = PluginRegistry([
            _Plugin("a", routes=[("GET", "/x")]),
            _Plugin("b", routes=[("GET", "/x")]),
        ])
        with self.assertRaises(PluginError):
            registry.start()
        self.assertFalse(registry.started)

    def test_duplicate_id_rejected(self):
        with self.assertRaises(PluginError):
            PluginRegistry([_Plugin("a"), _Plugin("a")])

    def test_dispatch_returns_none_for_unknown(self):
        registry = PluginRegistry([_Plugin("a", routes=[("GET", "/x")])]).start()
        self.assertIsNotNone(registry.route("GET", "/x"))
        self.assertIsNone(registry.route("POST", "/x"))
        self.assertIsNone(registry.route("GET", "/nope"))

    def test_teardown_reverse_order(self):
        first = _Plugin("a")
        second = _Plugin("b", ("a",))
        registry = PluginRegistry([first, second]).start()
        registry.shutdown()
        self.assertEqual(first.teardown_called, 1)
        self.assertEqual(second.teardown_called, 1)
        self.assertFalse(registry.started)


class BuiltinPluginTests(unittest.TestCase):
    GET = {
        "/api/status", "/api/homes", "/api/quick-actions", "/api/devices",
        "/api/states", "/api/device", "/api/availability", "/api/presence",
        "/api/home-status", "/api/device/info", "/api/favorites",
        "/api/scene/icons", "/api/members", "/api/messages/unread",
        "/api/messages/device", "/api/messages", "/api/meta",
        "/api/scenes", "/api/qr", "/api/qr/status", "/api/qr/image",
        "/api/plugins", "/api/update/status",
    }
    POST = {
        "/api/logout", "/api/set", "/api/wol", "/api/wake-tv", "/api/action",
        "/api/messages/read", "/api/messages/delete", "/api/favorites/toggle",
        "/api/scene/reorder", "/api/scene/icon", "/api/scene/move",
        "/api/device/rename", "/api/home/select", "/api/home/create",
        "/api/home/delete", "/api/home/rename", "/api/room/add",
        "/api/room/delete", "/api/room/move", "/api/room/rename",
        "/api/automation/clone", "/api/scene/update", "/api/scene/create",
        "/api/timer/create", "/api/timer/update", "/api/timer/delete",
        "/api/scene/status", "/api/scene/run", "/api/refresh",
        "/api/update/check", "/api/update/install", "/api/update/ack",
        "/api/plugins/manage",
    }

    def test_all_old_routes_are_owned(self):
        registry = PluginRegistry(builtin_plugins()).start()
        self.addCleanup(registry.shutdown)
        actual_get = {r.path for r in registry.routes() if r.method == "GET"}
        actual_post = {r.path for r in registry.routes() if r.method == "POST"}
        self.assertEqual(actual_get, self.GET)
        self.assertEqual(actual_post, self.POST)
        self.assertEqual(registry.plugin_ids(),
                         ["core", "account", "devices", "favorites", "homes",
                          "scenes", "timers", "messages", "update"])

    def test_manifest_is_json_ready(self):
        registry = PluginRegistry(builtin_plugins()).start()
        self.addCleanup(registry.shutdown)
        manifest = registry.manifest()
        self.assertEqual(len(manifest), 9)
        json.dumps(manifest, ensure_ascii=False)
        for item in manifest:
            self.assertTrue(item["id"])
            self.assertTrue(item["name"])
            self.assertTrue(item["version"])
            self.assertIn("enabled", item)
            self.assertIsInstance(item["routes"], list)


class PluginHttpTests(unittest.TestCase):
    def test_manifest_endpoint_and_bad_request(self):
        with tempfile.TemporaryDirectory() as td:
            old_data_dir = web_server._data_dir
            web_server._data_dir = lambda: td
            fixture = ServerFixture().start()
            try:
                payload = fixture.get("/api/plugins")
                self.assertEqual(payload["count"], 9)
                self.assertEqual([p["id"] for p in payload["plugins"]][0], "core")
                optional = payload.get("optional_desktop_plugins") or []
                tray_items = [item for item in optional if item.get("id") == "tray"]
                self.assertTrue(tray_items)
                self.assertIn("enabled", tray_items[0])
                self.assertIn("available", tray_items[0])
                self.assertIn("reason", tray_items[0])
                self.assertIn("dependencies", tray_items[0])
                self.assertIn("platforms", tray_items[0])
                self.assertIn("platform_note", tray_items[0])
                self.assertFalse(tray_items[0]["installed"])
                self.assertFalse(tray_items[0]["enabled"])
                self.assertFalse(tray_items[0]["active"])
                tools = payload.get("optional_tool_plugins") or []
                tool_ids = [item.get("id") for item in tools]
                self.assertIn("agent_cli", tool_ids)
                agent_tool = [item for item in tools
                              if item.get("id") == "agent_cli"][0]
                self.assertEqual(agent_tool["unsupported_platforms"],
                                 ["Windows 7"])
                self.assertIn("Windows 7", agent_tool["platform_note"])
                self.assertIn("dependencies", agent_tool)
                self.assertFalse(agent_tool["installed"])
                self.assertFalse(agent_tool["enabled"])
                bluetooth_tool = [item for item in tools
                                  if item.get("id") == "bluetooth"][0]
                self.assertIn("Windows 10/11", bluetooth_tool["platforms"])
                self.assertIn("Linux", bluetooth_tool["platforms"])
                self.assertIn("Windows 7",
                              bluetooth_tool["unsupported_platforms"])
                self.assertTrue(bluetooth_tool["dependencies"])
                page = fixture.get("/", raw=True).decode("utf-8")
                self.assertIn('data-nav="extensions"', page)
                self.assertIn('id="extensions-view"', page)
                self.assertIn('id="plugin-list"', page)
                bad = fixture.status_of("/api/set", "POST", {})
                self.assertEqual(bad, 400)
                # New install/upgrade default: not installed, not enabled.
                self.assertFalse(agent_tool["installed"])
                self.assertFalse(agent_tool["enabled"])
                # Install and enable are separate, hot-managed actions.
                installed = fixture.post("/api/plugins/manage", {
                    "id": "agent_cli", "action": "install"})
                self.assertTrue(installed["plugin"]["installed"])
                self.assertFalse(installed["plugin"]["enabled"])
                enabled = fixture.post("/api/plugins/manage", {
                    "id": "agent_cli", "action": "enable"})
                self.assertTrue(enabled["plugin"]["enabled"])
                self.assertTrue(enabled["plugin"]["active"])
                after = fixture.get("/api/plugins")
                current = [item for item in after["optional_tool_plugins"]
                           if item["id"] == "agent_cli"][0]
                self.assertTrue(current["installed"])
                self.assertTrue(current["enabled"])
                disabled = fixture.post("/api/plugins/manage", {
                    "id": "agent_cli", "action": "disable"})
                self.assertFalse(disabled["plugin"]["enabled"])
                uninstalled = fixture.post("/api/plugins/manage", {
                    "id": "agent_cli", "action": "uninstall"})
                self.assertFalse(uninstalled["plugin"]["installed"])
            finally:
                fixture.stop()
                web_server._data_dir = old_data_dir


if __name__ == "__main__":
    unittest.main()
