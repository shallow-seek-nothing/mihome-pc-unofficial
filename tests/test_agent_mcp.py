"""MCP stdio server tests for the optional AI-agent CLI plugin."""
import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import cli, logs  # noqa: E402
from mihome_pc.plugin_manager import PluginManager  # noqa: E402
from mihome_pc.plugins.agent_cli import _Client  # noqa: E402
from mihome_pc.plugins.agent_cli import AgentCliPlugin  # noqa: E402
from mihome_pc.plugins.agent_mcp import McpServer, public_tools  # noqa: E402
from test_web import ServerFixture  # noqa: E402


WRITE_TOOLS = (
    "mihome_set_property", "mihome_action", "mihome_run_scene",
    "mihome_scene_status", "mihome_select_home", "mihome_messages_read",
)


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {
            "MIHOME_PC_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(logs.shutdown)
        manager = PluginManager(data_dir=self.tmp.name)
        manager.install("agent_cli")
        manager.enable("agent_cli")

    def _fixture(self):
        fixture = ServerFixture().start()
        self.addCleanup(fixture.stop)
        return fixture

    def _client(self, fixture, shared=True):
        client = _Client(fixture.url("").rstrip("/"), 5.0)
        client.shared = shared
        return client

    def _run(self, server, messages):
        raw = "\n".join(json.dumps(item, ensure_ascii=False)
                        for item in messages) + "\n"
        out = io.StringIO()
        code = server.run(stdin=io.StringIO(raw), stdout=out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()
                   if line.strip()]
        return code, replies

    def _init(self, request_id=1):
        return {"jsonrpc": "2.0", "id": request_id, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26",
                           "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}}}

    def test_handshake_tools_and_read_only_gating(self):
        fixture = self._fixture()
        plugin = AgentCliPlugin()
        server = McpServer(
            plugin, argparse.Namespace(url=None, timeout=5.0),
            client=self._client(fixture))
        code, replies = self._run(server, [
            self._init(1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "mihome_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "mihome_devices",
                        "arguments": {"limit": 2, "offset": 1}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "mihome_set_property",
                        "arguments": {"did": "demo-tv", "siid": 2,
                                      "piid": 1, "value": 1}}},
            {"jsonrpc": "2.0", "id": 6, "method": "ping"},
        ])
        self.assertEqual(code, 0)
        self.assertEqual(len(replies), 6)       # notification has no reply
        init = replies[0]["result"]
        self.assertEqual(init["protocolVersion"], "2025-03-26")
        self.assertIn("tools", init["capabilities"])
        self.assertEqual(init["serverInfo"]["name"], "mihome-pc")
        self.assertIn("自行探索", init["instructions"])

        tools = replies[1]["result"]["tools"]
        names = [tool["name"] for tool in tools]
        self.assertIn("mihome_status", names)
        self.assertIn("mihome_devices", names)
        for write_name in WRITE_TOOLS:
            self.assertNotIn(write_name, names)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["annotations"]["readOnlyHint"])

        status = json.loads(replies[2]["result"]["content"][0]["text"])
        self.assertTrue(status["demo"])
        self.assertEqual(
            replies[2]["result"]["structuredContent"]["version"],
            status["version"])

        devices = json.loads(replies[3]["result"]["content"][0]["text"])
        self.assertEqual(devices["count"], 2)
        self.assertEqual(devices["total"], 6)
        self.assertTrue(devices["has_more"])
        self.assertEqual(set(devices["devices"][0]),
                         {"did", "name", "online"})

        self.assertEqual(replies[4]["error"]["code"], -32602)
        self.assertEqual(replies[5]["result"], {})
        self.assertIsNone(plugin._bound_client)

    def test_write_tools_require_opt_in_and_shared_home_confirmation(self):
        fixture = self._fixture()
        plugin = AgentCliPlugin()
        server = McpServer(
            plugin, argparse.Namespace(url=None, timeout=5.0),
            allow_write=True, client=self._client(fixture, shared=True))
        code, replies = self._run(server, [
            self._init(1),
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "mihome_select_home",
                        "arguments": {"home_id": "demo-home"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "mihome_select_home",
                        "arguments": {"home_id": "demo-home",
                                      "confirm_shared_state": True}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "mihome_devices",
                        "arguments": {"fields": ["did", "name"]}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "mihome_set_property",
                        "arguments": {"did": "demo-tv", "siid": 2,
                                      "piid": 1, "value": 1}}},
        ])
        self.assertEqual(code, 0)
        names = [tool["name"] for tool in replies[1]["result"]["tools"]]
        for write_name in WRITE_TOOLS:
            self.assertIn(write_name, names)
        for tool in replies[1]["result"]["tools"]:
            if tool["name"] in WRITE_TOOLS:
                self.assertFalse(tool["annotations"]["readOnlyHint"])

        blocked = json.loads(replies[2]["result"]["content"][0]["text"])
        self.assertTrue(replies[2]["result"]["isError"])
        self.assertEqual(blocked["code"], "shared_state_blocked")

        allowed = json.loads(replies[3]["result"]["content"][0]["text"])
        self.assertFalse(replies[3]["result"]["isError"])
        self.assertTrue(allowed["ok"])

        devices = json.loads(replies[4]["result"]["content"][0]["text"])
        self.assertEqual(set(devices["devices"][0]), {"did", "name"})

        written = json.loads(replies[5]["result"]["content"][0]["text"])
        self.assertFalse(replies[5]["result"]["isError"])
        self.assertIn("ok", written)

    def test_protocol_errors_and_tool_validation(self):
        fixture = self._fixture()
        plugin = AgentCliPlugin()
        server = McpServer(
            plugin, argparse.Namespace(url=None, timeout=5.0),
            client=self._client(fixture))
        out = io.StringIO()
        raw = "{bad json\n" + json.dumps(self._init(1)) + "\n"
        server._serve(io.StringIO(raw), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["id"], 1)

        # tools/call before initialize -> -32002; invalid arguments -> -32602;
        # unknown method -> -32601.
        server.initialized = False
        raw = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps(self._init(3)),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "mihome_devices",
                                   "arguments": []}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "mihome_device",
                                   "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 6,
                        "method": "resources/list"}),
        ]) + "\n"
        out = io.StringIO()
        server._serve(io.StringIO(raw), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32002)
        self.assertEqual(replies[1]["id"], 3)
        self.assertEqual(replies[2]["error"]["code"], -32602)
        missing = json.loads(replies[3]["result"]["content"][0]["text"])
        self.assertEqual(missing["code"], "invalid_argument")
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32601)

    def test_mcp_command_does_not_write_json_to_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch(
                "mihome_pc.plugins.agent_mcp.run_mcp_server",
                return_value=0) as run, \
             mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cli.main(["agent", "mcp", "--allow-write", "--compact"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")
        self.assertTrue(run.call_args[1]["allow_write"])

    def test_public_tool_summary_matches_protocol_catalog(self):
        fixture = self._fixture()
        server = McpServer(
            AgentCliPlugin(), argparse.Namespace(url=None, timeout=5.0),
            client=self._client(fixture))
        protocol = {tool["name"] for tool in server.visible_tools()}
        summary = {tool["name"] for tool in public_tools(allow_write=True)
                   if tool["read_only"]}
        self.assertEqual(protocol, summary)


if __name__ == "__main__":
    unittest.main()
