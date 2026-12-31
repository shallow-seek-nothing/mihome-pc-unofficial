"""Optional AI-agent CLI plugin tests (JSON commands over the local API)."""
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import cli, logs  # noqa: E402
from mihome_pc.netutil import is_loopback_host  # noqa: E402
from mihome_pc.plugin_manager import PluginManager  # noqa: E402
from mihome_pc.plugins import (  # noqa: E402
    builtin_plugins, optional_cli_plugin_catalog, optional_cli_plugins,
)
from mihome_pc.plugins.agent_cli import (  # noqa: E402
    AgentCliPlugin, _check_loopback_url, _http_error_code, _sanitize_payload,
)
from mihome_pc.web import server as web_server  # noqa: E402
from test_web import ServerFixture  # noqa: E402


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {
            "MIHOME_PC_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        # logs.setup() keeps a RotatingFileHandler open on Windows; close it so
        # the temporary data directory can be removed.  Cleanups run LIFO, so
        # this runs before the TemporaryDirectory cleanup registered above.
        self.addCleanup(logs.shutdown)
        manager = PluginManager(data_dir=self.tmp.name)
        manager.install("agent_cli")
        manager.enable("agent_cli")

    def _fixture(self):
        old = web_server._data_dir
        web_server._data_dir = lambda: self.tmp.name

        def restore():
            web_server._data_dir = old

        self.addCleanup(restore)
        fixture = ServerFixture().start()
        self.addCleanup(fixture.stop)
        return fixture

    def test_optional_cli_plugin_not_in_http_manifest(self):
        ids = [plugin.id for plugin in builtin_plugins()]
        self.assertNotIn("agent_cli", ids)
        plugins = optional_cli_plugin_catalog()
        plugin_ids = [plugin.id for plugin in plugins]
        self.assertIn("agent_cli", plugin_ids)
        self.assertIn("bluetooth", plugin_ids)
        agent = [plugin for plugin in plugins
                 if plugin.id == "agent_cli"][0]
        self.assertTrue(agent.enabled())
        active_ids = [plugin.id for plugin in optional_cli_plugins()]
        self.assertIn("agent_cli", active_ids)
        self.assertFalse(AgentCliPlugin(
            env={"MIHOME_PC_AGENT_CLI": "0"}).enabled())

    def test_core_cli_survives_broken_optional_plugin(self):
        with mock.patch("mihome_pc.plugins.optional_cli_plugins",
                        side_effect=RuntimeError("broken plugin")):
            parser = cli.build_parser()
            args = parser.parse_args(["selftest"])
            self.assertEqual(args.command, "selftest")

        class BrokenPlugin:
            id = "broken"
            name = "broken"
            version = "1.0"
            description = ""
            usage = ""

            def enabled(self):
                return True

            def available(self):
                return True, ""

            def register(self, subparsers):
                raise RuntimeError("register failed")

        with mock.patch("mihome_pc.plugins.optional_cli_plugins",
                        return_value=(BrokenPlugin(),)):
            parser = cli.build_parser()
            args = parser.parse_args(["plugins"])
            self.assertEqual(args.command, "plugins")

    def test_status_devices_plugins_and_schema(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli(["agent", "status", "--url", base,
                                  "--compact"])
        self.assertEqual(code, 0, err)
        status = json.loads(out)
        self.assertTrue(status["demo"])
        self.assertTrue(status["version"])
        for secret in ("pass_token", "service_token", "ssecurity"):
            self.assertNotIn(secret, out)

        code, out, _err = run_cli(["agent", "devices", "--url", base,
                                   "--compact"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 1)
        payload = json.loads(out)
        self.assertEqual(len(payload["devices"]), 6)
        self.assertEqual(set(payload["devices"][0]),
                         {"did", "name", "online"})
        self.assertEqual(payload["count"], 6)

        code, out, _err = run_cli([
            "agent", "devices", "--url", base, "--compact",
            "--fields", "did,name"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(set(payload["devices"][0]), {"did", "name"})

        code, out, _err = run_cli(["agent", "devices", "--url", base])
        self.assertEqual(code, 0)
        full = json.loads(out)
        self.assertNotEqual(set(full["devices"][0]), {"did", "name", "online"})

        code, out, _err = run_cli(["agent", "device", "demo-tv", "--url",
                                   base, "--compact"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["did"], "demo-tv")

        code, out, _err = run_cli(["agent", "plugins", "--url", base,
                                   "--compact"])
        self.assertEqual(code, 0)
        plugins = json.loads(out)
        self.assertEqual(plugins["count"], 9)
        tool_ids = [item["id"] for item in plugins["optional_tool_plugins"]]
        self.assertIn("agent_cli", tool_ids)
        agent_tool = [item for item in plugins["optional_tool_plugins"]
                      if item["id"] == "agent_cli"][0]
        self.assertIn("Windows 10/11", agent_tool["platforms"])
        self.assertEqual(agent_tool["unsupported_platforms"], ["Windows 7"])
        self.assertEqual(agent_tool["dependencies"], [])
        self.assertIn("Windows 7", agent_tool["platform_note"])

        code, out, _err = run_cli(["agent", "schema", "--compact"])
        self.assertEqual(code, 0)
        schema = json.loads(out)
        names = [item["name"] for item in schema["commands"]]
        self.assertIn("devices", names)
        self.assertIn("api <GET|POST> <path> [--body JSON]", names)
        self.assertEqual(
            set(schema["side_effects_values"]),
            {"read", "write", "destructive"})
        for item in schema["commands"]:
            self.assertIn(item["side_effects"],
                          {"read", "write", "destructive"})
        api_command = [item for item in schema["commands"]
                       if item["name"].startswith("api ")][0]
        self.assertEqual(api_command["side_effects"], "write")
        self.assertIn("not_found", schema["error_codes"])
        self.assertIn("endpoint_not_allowed", schema["error_codes"])
        self.assertEqual(schema["exit_codes"],
                         {"success": 0, "runtime_error": 1, "usage_error": 2})
        self.assertIn("Windows 10/11", schema["platforms"])
        self.assertEqual(schema["unsupported_platforms"], ["Windows 7"])
        self.assertEqual(schema["dependencies"], [])
        self.assertIn("Windows 7", schema["platform_note"])
        self.assertEqual(schema["mcp"]["transport"], "stdio")
        self.assertTrue(schema["mcp"]["default_read_only"])
        mcp_tools = {item["name"]: item["read_only"]
                     for item in schema["mcp"]["tools"]}
        self.assertTrue(mcp_tools["mihome_status"])
        self.assertFalse(mcp_tools["mihome_set_property"])
        self.assertIn("/api/status", schema["api_allowlist"]["GET"])
        self.assertNotIn("/api/logout", schema["api_allowlist"]["POST"])
        self.assertEqual(schema["composition"]["mode"], "agent-composed")
        self.assertIn("自行探索", schema["composition"]["note"])
        self.assertTrue(schema["composition"]["examples"])

    def test_write_commands_go_through_local_api(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "set", "demo-tv", "2", "1", "1", "--url", base,
            "--compact"])
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertIn("ok", result)

        code, out, _err = run_cli([
            "agent", "action", "demo-tv", "1", "1", "--url", base,
            "--compact"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])

        code, out, _err = run_cli([
            "agent", "api", "POST", "/api/messages/read", "--body", "{}",
            "--url", base, "--compact"])
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(out), dict)

        code, out, _err = run_cli([
            "agent", "scenes", "--url", base, "--compact"])
        self.assertEqual(code, 0)
        scenes = json.loads(out)
        self.assertTrue(scenes["scenes"])
        self.assertEqual(set(scenes["scenes"][0]), {"id", "name", "enabled"})

        code, out, _err = run_cli([
            "agent", "scenes", "--url", base, "--compact", "--fields",
            "id,name"])
        self.assertEqual(code, 0)
        self.assertEqual(set(json.loads(out)["scenes"][0]), {"id", "name"})

        code, out, _err = run_cli([
            "agent", "homes", "--url", base, "--compact"])
        self.assertEqual(code, 0)
        self.assertIn("homes", json.loads(out))

        code, out, _err = run_cli([
            "agent", "messages", "--url", base, "--compact"])
        self.assertEqual(code, 0)
        self.assertIn("messages", json.loads(out))

    def test_api_allowlist_and_errors(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "api", "GET", "/api/nothing", "--url", base,
            "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        error = json.loads(err)
        self.assertEqual(error["code"], "endpoint_not_allowed")

        for method, path in (("POST", "/api/logout"),
                             ("POST", "/api/update/install"),
                             ("POST", "/api/home/delete"),
                             ("POST", "/api/room/delete"),
                             ("GET", "/api/qr/status")):
            code, out, err = run_cli([
                "agent", "api", method, path, "--body", "{}",
                "--url", base, "--compact"])
            self.assertEqual(code, 2, (method, path, err))
            self.assertEqual(json.loads(err)["code"], "endpoint_not_allowed")

        code, out, err = run_cli([
            "agent", "api", "GET", "/api/device?did=demo-nope", "--url",
            base, "--compact"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        error = json.loads(err)
        self.assertEqual(error["code"], "not_found")
        self.assertEqual(error["status"], 404)

        code, out, err = run_cli([
            "agent", "api", "GET", "/api/status", "--url", base,
            "--compact"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["demo"])

    def test_usage_and_loopback_validation(self):
        for bad_url in ("http://example.com", "http://127.0.0.1.evil.com",
                        "http://localhost.evil.com",
                        "http://10.0.0.1", "http://[::ffff:10.0.0.1]/"):
            code, out, err = run_cli([
                "agent", "status", "--url", bad_url, "--compact"])
            self.assertEqual(code, 2, bad_url)
            self.assertEqual(out, "")
            self.assertEqual(json.loads(err)["code"], "invalid_url")

        self.assertEqual(_check_loopback_url("http://127.0.0.1:1234"),
                         "http://127.0.0.1:1234")
        self.assertEqual(_check_loopback_url("http://[::1]:1234"),
                         "http://[::1]:1234")
        self.assertEqual(
            _check_loopback_url("http://[::ffff:127.0.0.1]:1234"),
            "http://[::ffff:127.0.0.1]:1234")

        code, out, err = run_cli([
            "agent", "api", "GET", "/etc/passwd", "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "invalid_argument")

        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "api", "POST", "/api/messages/read", "--body", "not-json",
            "--url", base, "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "invalid_json")
        code, out, err = run_cli([
            "agent", "action", "demo-tv", "1", "1", "--inputs", "[]",
            "--url", base, "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "invalid_argument")

    def test_loopback_helper_and_server_host_gate(self):
        for host in ("localhost", "127.0.0.1", "127.255.255.254", "::1",
                     "::ffff:127.0.0.1", "[::1]"):
            self.assertTrue(is_loopback_host(host), host)
        for host in ("127.0.0.1.evil.com", "localhost.evil.com", "10.0.0.1",
                     "::ffff:10.0.0.1", "0.0.0.0", "::", "2130706433",
                     "0177.0.0.1", "::1%lo", "", None):
            self.assertFalse(is_loopback_host(host), host)
        handler = web_server._Handler
        self.assertFalse(handler._is_loopback_name("127.0.0.1.evil.com"))
        self.assertTrue(handler._is_loopback_name("::ffff:127.0.0.1"))

    def test_error_code_mapping_network_service_and_runtime(self):
        self.assertEqual(_http_error_code(401, {}), "auth_error")
        self.assertEqual(_http_error_code(403, {}), "auth_error")
        self.assertEqual(_http_error_code(404, {}), "not_found")
        self.assertEqual(_http_error_code(504, {}), "timeout")
        self.assertEqual(_http_error_code(500, {}), "api_error")

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(0)
        port = sock.getsockname()[1]
        sock.close()
        code, out, err = run_cli([
            "agent", "status", "--url", "http://127.0.0.1:%d" % port,
            "--timeout", "0.5", "--compact"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(json.loads(err)["code"], ("network_error", "timeout"))

        with mock.patch("mihome_pc.web.server.create_server",
                        side_effect=OSError("bind failed")):
            code, out, err = run_cli(["agent", "status", "--compact"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["code"], "service_start_failed")

        code, out, err = run_cli(["agent", "status", "--timeout", "0",
                                  "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "usage_error")

    def test_select_home_protects_shared_running_instance(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "select-home", "demo-home", "--url", base,
            "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err)["code"], "shared_state_blocked")

        code, out, err = run_cli([
            "agent", "api", "POST", "/api/home/select", "--body",
            '{"home_id":"demo-home"}', "--url", base, "--compact"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "shared_state_blocked")

        code, out, err = run_cli([
            "agent", "select-home", "demo-home", "--url", base,
            "--session-home", "--compact"])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

        # With no running instance the ephemeral service is private: allowed.
        code, out, err = run_cli([
            "agent", "select-home", "demo-home", "--compact"])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

    def test_audit_header_logged_and_not_customizable(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "status", "--url", base, "--compact"])
        self.assertEqual(code, 0, err)
        fixture.get("/api/status")               # plain client -> web
        handler = logs._state.get("handler")
        if handler is not None:
            handler.flush()
        path = os.path.join(self.tmp.name, "logs", "mihome-pc.log")
        self.assertTrue(os.path.isfile(path))
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("client=agent-cli", text)
        self.assertIn("client=web", text)

    def test_response_sanitizer_redacts_token_fields(self):
        payload = _sanitize_payload({
            "pass_token": "p", "service_token": "s", "ssecurity": "ss",
            "credentials": {"user_id": "1"},
            "nested": [{"token": "t", "passToken": "pt", "name": "ok",
                        "credential_protection": {"mode": "dpapi-user"}}],
        })
        self.assertEqual(payload["pass_token"], "[redacted]")
        self.assertEqual(payload["service_token"], "[redacted]")
        self.assertEqual(payload["ssecurity"], "[redacted]")
        self.assertEqual(payload["credentials"], "[redacted]")
        self.assertEqual(payload["nested"][0]["token"], "[redacted]")
        self.assertEqual(payload["nested"][0]["passToken"], "[redacted]")
        self.assertEqual(payload["nested"][0]["name"], "ok")
        self.assertEqual(
            payload["nested"][0]["credential_protection"]["mode"],
            "dpapi-user")

    def test_embedded_mode_without_running_instance(self):
        code, out, err = run_cli(["agent", "status", "--compact"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["demo"])
        self.assertTrue(payload["version"])
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp.name, "app.lock")))

    def test_disabled_by_environment(self):
        with mock.patch.dict(os.environ, {"MIHOME_PC_AGENT_CLI": "0"}), \
                redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["agent", "status"])
        with mock.patch.dict(os.environ, {"MIHOME_PC_AGENT_CLI": "1"}):
            parser = cli.build_parser()
            args = parser.parse_args(["agent", "status", "--compact"])
            self.assertEqual(args.agent_command, "status")

    def test_usage_errors_are_structured_json(self):
        err = io.StringIO()
        with redirect_stderr(err), \
                self.assertRaises(SystemExit) as caught:
            cli.build_parser().parse_args(["agent", "devices", "--fields"])
        self.assertEqual(caught.exception.code, 2)
        payload = json.loads(err.getvalue())
        self.assertEqual(payload["code"], "usage_error")
        self.assertTrue(payload["error"])

        code, out, err = run_cli(["agent"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        payload = json.loads(err)
        self.assertEqual(payload["code"], "usage_error")
        self.assertIn("subcommand", payload["error"])

    def test_devices_list_filters_and_pagination(self):
        fixture = self._fixture()
        base = fixture.url("").rstrip("/")
        code, out, err = run_cli([
            "agent", "devices", "--url", base, "--compact",
            "--limit", "2", "--offset", "1"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["total"], 6)
        self.assertEqual(payload["offset"], 1)
        self.assertEqual(payload["limit"], 2)
        self.assertTrue(payload["has_more"])
        self.assertEqual(len(payload["devices"]), 2)
        self.assertEqual(set(payload["devices"][0]),
                         {"did", "name", "online"})

        code, out, err = run_cli([
            "agent", "devices", "--url", base, "--compact",
            "--query", "demo-tv"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["devices"][0]["did"], "demo-tv")

        code, out, err = run_cli([
            "agent", "devices", "--url", base, "--compact",
            "--online-only"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["total"], 5)
        self.assertTrue(all(item["online"] for item in payload["devices"]))

        code, out, err = run_cli([
            "agent", "devices", "--url", base, "--compact", "--limit", "0"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "invalid_argument")
        code, out, err = run_cli([
            "agent", "devices", "--url", base, "--compact", "--offset", "-1"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "invalid_argument")


if __name__ == "__main__":
    unittest.main()
