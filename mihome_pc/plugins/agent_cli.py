"""Optional CLI plugin for AI agents (JSON-only, local HTTP API only).

The CLI never reads credentials or Xiaomi tokens itself.  Every command goes
through the core's local HTTP API (the same plugin routes the web UI uses), so
it automatically respects the ``ProviderView`` credential boundary and the
HTTP Host/Origin/JSON gates.  It first reuses a running app instance found via
``app.lock``; when none is running it starts a short-lived in-process loopback
server (ephemeral port on 127.0.0.1) for the command and shuts it down.

Invocation::

    mihome-pc agent status --compact
    mihome-pc agent devices --compact --fields did,name,online
    python -m mihome_pc agent schema

Disable with ``MIHOME_PC_AGENT_CLI=0``.  This plugin is not part of the HTTP
plugin manifest (``builtin_plugins()``); it is an optional tool plugin.
"""
import contextlib
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..netutil import is_loopback_host

__all__ = ["AgentCliPlugin", "AgentCliError"]

_OFF_WORDS = ("0", "off", "false", "no", "disabled")

EXIT_CODES = {"success": 0, "runtime_error": 1, "usage_error": 2}
ERROR_CODES = (
    "usage_error", "invalid_url", "invalid_argument", "invalid_json",
    "endpoint_not_allowed", "shared_state_blocked", "api_error",
    "auth_error", "not_found", "timeout", "network_error",
    "service_start_failed", "internal_error",
)
SIDE_EFFECTS_VALUES = ("read", "write", "destructive")

_ALLOWED_GET = frozenset({
    "/api/status", "/api/meta", "/api/plugins", "/api/devices",
    "/api/quick-actions", "/api/states", "/api/device", "/api/availability",
    "/api/presence", "/api/home-status", "/api/device/info", "/api/favorites",
    "/api/homes", "/api/members", "/api/scenes", "/api/scene/icons",
    "/api/messages", "/api/messages/unread", "/api/messages/device",
    "/api/update/status",
})
_ALLOWED_POST = frozenset({
    "/api/set", "/api/action", "/api/wol", "/api/wake-tv",
    "/api/device/rename", "/api/refresh", "/api/favorites/toggle",
    "/api/home/select", "/api/home/create", "/api/home/rename",
    "/api/room/add", "/api/room/move", "/api/room/rename",
    "/api/scene/run", "/api/scene/status", "/api/scene/create",
    "/api/scene/update", "/api/scene/reorder", "/api/scene/icon",
    "/api/scene/move", "/api/automation/clone", "/api/timer/create",
    "/api/timer/update", "/api/messages/read",
})

_SENSITIVE_KEYS = frozenset({
    "ssecurity", "sessionsecurity", "password", "passwd", "cookie", "cookies",
    "authorization", "secret", "secrets", "apikey", "credential", "credentials",
})


class AgentCliError(Exception):
    def __init__(self, message, exit_code=1, extra=None, code=None):
        Exception.__init__(self, message)
        self.exit_code = exit_code
        self.extra = extra or {}
        self.code = code or ("usage_error" if exit_code == 2 else "api_error")


def _write_json(payload, compact=False, stream=None):
    stream = stream if stream is not None else sys.stdout
    options = {"ensure_ascii": False, "sort_keys": False}
    if compact:
        options["separators"] = (",", ":")
    else:
        options["indent"] = 2
    text = json.dumps(payload, **options)
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        options["ensure_ascii"] = True
        stream.write(json.dumps(payload, **options) + "\n")


def _is_sensitive_key(key):
    normalized = str(key).replace("-", "").replace("_", "").lower()
    if normalized in _SENSITIVE_KEYS:
        return True
    return normalized.endswith("token") or normalized in ("token", "tokens")


def _sanitize_payload(value):
    """Defense in depth: never print token-like fields, even via generic api."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if _is_sensitive_key(key):
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = _sanitize_payload(item)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_payload(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_payload(item) for item in value]
    return value


def _check_loopback_url(value):
    try:
        parts = urllib.parse.urlsplit((value or "").strip())
    except ValueError:
        raise AgentCliError("invalid --url", 2, code="invalid_url")
    if parts.scheme != "http" or parts.username or parts.password:
        raise AgentCliError("--url must be a local http:// loopback URL", 2,
                            code="invalid_url")
    if not is_loopback_host(parts.hostname):
        raise AgentCliError(
            "--url host must be loopback (127.0.0.1 / localhost / ::1)", 2,
            code="invalid_url")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise AgentCliError("--url must not include a path/query/fragment", 2,
                            code="invalid_url")
    return value.strip().rstrip("/")


def _http_error_code(status, detail):
    if status in (401, 403):
        return "auth_error"
    if status == 404:
        return "not_found"
    if status in (408, 504):
        return "timeout"
    if isinstance(detail, dict) and detail.get("auth"):
        return "auth_error"
    return "api_error"


class _Client:
    def __init__(self, base_url, timeout=15.0):
        self.base_url = base_url
        self.timeout = timeout
        self.shared = False

    def _url(self, path):
        if not path.startswith("/api/"):
            raise AgentCliError("path must start with /api/", 2,
                                code="invalid_argument")
        return self.base_url + path

    def call(self, method, path, body=None):
        method = str(method or "GET").upper()
        data = None
        # X-Mihome-Client is fixed here; the `api` command has no header option,
        # so callers cannot override this audit identifier.
        headers = {"Accept": "application/json",
                   "User-Agent": "mihome-pc-agent-cli/1.0",
                   "X-Mihome-Client": "agent-cli"}
        if method == "POST":
            data = json.dumps(body if body is not None else {},
                              ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif method != "GET":
            raise AgentCliError("method must be GET or POST", 2,
                                code="invalid_argument")
        request = urllib.request.Request(self._url(path), data=data,
                                         headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = {}
            with contextlib.suppress(Exception):
                detail = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            if not isinstance(detail, dict):
                detail = {}
            message = detail.get("error") or ("HTTP %s" % exc.code)
            extra = {
                "status": exc.code,
                "path": path,
                "request_id": (detail.get("request_id")
                               or exc.headers.get("X-Request-Id") or ""),
            }
            if detail.get("code") is not None:
                extra["api_code"] = detail.get("code")
            raise AgentCliError(
                message, 1, extra,
                code=_http_error_code(exc.code, detail))
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            timed_out = (isinstance(reason, (socket.timeout, TimeoutError))
                         or "timed out" in str(reason).lower())
            raise AgentCliError(
                ("local API timeout" if timed_out
                 else "local API unreachable: %s" % type(reason).__name__),
                1, {"path": path},
                code="timeout" if timed_out else "network_error")
        except (socket.timeout, TimeoutError):
            raise AgentCliError("local API timeout", 1, {"path": path},
                                code="timeout")
        except OSError as exc:
            raise AgentCliError("local API error (%s)" % type(exc).__name__,
                                1, {"path": path}, code="network_error")
        try:
            payload = json.loads(raw.decode("utf-8", "replace") or "null")
        except ValueError:
            raise AgentCliError("local API returned non-JSON", 1,
                                {"path": path}, code="api_error")
        return _sanitize_payload(payload)


@contextlib.contextmanager
def _api_client(args):
    raw_timeout = getattr(args, "timeout", 15.0)
    timeout = 15.0 if raw_timeout is None else float(raw_timeout)
    if timeout <= 0:
        raise AgentCliError("--timeout must be positive", 2, code="usage_error")
    if getattr(args, "url", None):
        client = _Client(_check_loopback_url(args.url), timeout)
        client.shared = True
        yield client
        return
    from .. import app as app_mod
    existing = app_mod.running_instance()
    if existing:
        client = _Client(existing.rstrip("/"), timeout)
        client.shared = True
        yield client
        return
    # No running instance: start a short-lived in-process server on an
    # ephemeral loopback port; wait until it actually answers /api/status.
    from ..web import server as web_server
    try:
        server = web_server.create_server(provider=None, host="127.0.0.1",
                                          port=0)
    except Exception as exc:                    # noqa: BLE001
        raise AgentCliError(
            "could not start temporary local service (%s)"
            % type(exc).__name__, 1, code="service_start_failed")
    thread_error = []
    started = threading.Event()

    def serve():
        started.set()
        try:
            server.serve_forever()
        except BaseException as exc:            # noqa: BLE001
            thread_error.append(type(exc).__name__)

    thread = threading.Thread(target=serve, name="agent-cli-embedded",
                              daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    base = "http://%s:%d" % (host, port)
    try:
        probe = _Client(base, min(timeout, 2.0))
        deadline = time.monotonic() + min(max(timeout, 0.5), 5.0)
        ready = False
        last_error = ""
        while time.monotonic() < deadline:
            if thread_error:
                last_error = thread_error[0]
                break
            try:
                probe.call("GET", "/api/status")
                ready = True
                break
            except AgentCliError as exc:
                last_error = exc.code
                time.sleep(0.05)
        if not ready:
            raise AgentCliError(
                "temporary local service did not become ready", 1,
                {"reason": last_error or "not_ready"},
                code="service_start_failed")
        client = _Client(base, timeout)
        client.shared = False
        yield client
    finally:
        if thread.is_alive():
            with contextlib.suppress(Exception):
                server.shutdown()
        with contextlib.suppress(Exception):
            server.server_close()
        thread.join(timeout=5)


def _parse_value(text):
    """``true``/``1``/``{"a":1}`` become JSON values; other text stays string."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def _parse_bool(text):
    lowered = str(text).strip().lower()
    if lowered in ("1", "true", "on", "yes", "enable", "enabled"):
        return True
    if lowered in ("0", "false", "off", "no", "disable", "disabled"):
        return False
    raise AgentCliError("expected true/false", 2, code="invalid_argument")


def _parse_fields(value):
    if value is None:
        return None
    fields = [part.strip() for part in str(value).split(",") if part.strip()]
    if not fields:
        raise AgentCliError("--fields must list at least one field", 2,
                            code="invalid_argument")
    return fields


def _project(item, fields):
    if not isinstance(item, dict):
        return item
    return {field: item.get(field) for field in fields}


def _api_path_allowed(method, path):
    base = path.split("?", 1)[0]
    table = _ALLOWED_GET if method == "GET" else _ALLOWED_POST
    return base in table, base


_COMMAND_SCHEMA = [
    {"name": "status", "method": "GET", "path": "/api/status",
     "side_effects": "read"},
    {"name": "meta", "method": "GET", "path": "/api/meta",
     "side_effects": "read"},
    {"name": "plugins", "method": "GET", "path": "/api/plugins",
     "side_effects": "read"},
    {"name": "devices", "method": "GET", "path": "/api/devices",
     "side_effects": "read",
     "compact_fields": ["did", "name", "online"],
     "list_options": ["--limit", "--offset", "--query", "--online-only"]},
    {"name": "states", "method": "GET", "path": "/api/states",
     "side_effects": "read"},
    {"name": "device <did>", "method": "GET", "path": "/api/device?did=…",
     "side_effects": "read"},
    {"name": "set <did> <siid> <piid> <value>", "method": "POST",
     "path": "/api/set", "side_effects": "write"},
    {"name": "action <did> <siid> <aiid> [--inputs JSON]", "method": "POST",
     "path": "/api/action", "side_effects": "write"},
    {"name": "scenes", "method": "GET", "path": "/api/scenes",
     "side_effects": "read",
     "compact_fields": ["id", "name", "enabled"]},
    {"name": "run-scene <scene_id>", "method": "POST", "path": "/api/scene/run",
     "side_effects": "write"},
    {"name": "scene-status <scene_id> <on|off>", "method": "POST",
     "path": "/api/scene/status", "side_effects": "write"},
    {"name": "homes", "method": "GET", "path": "/api/homes",
     "side_effects": "read"},
    {"name": "select-home <home_id>", "method": "POST", "path": "/api/home/select",
     "side_effects": "write",
     "note": "shared instance requires --session-home"},
    {"name": "messages", "method": "GET", "path": "/api/messages",
     "side_effects": "read"},
    {"name": "api <GET|POST> <path> [--body JSON]", "method": "GET/POST",
     "path": "/api/…", "side_effects": "write",
     "note": "endpoint allowlist; conservative write unless statically read-only"},
    {"name": "schema", "method": "none", "path": "-",
     "side_effects": "read"},
    {"name": "mcp [--allow-write]", "method": "stdio", "path": "-",
     "side_effects": "write",
     "note": "MCP JSON-RPC over stdio; read-only tools by default; "
             "--allow-write exposes write tools"},
]


class AgentCliPlugin:
    """Optional CLI plugin; registered by ``cli.build_parser`` when enabled."""

    id = "agent_cli"
    name = "AI Agent CLI（可选）"
    version = "1.0.0"
    description = ("供 AI Agent 调用的 JSON 命令行插件；只走本机 HTTP API，"
                   "不接触米家 token，支持 JSON 输出与机器可读错误；"
                   "提供基础控制原语，具体玩法由用户/Agent 自行探索组合。")
    usage = "mihome-pc agent --help"
    # Optional plugins have their own platform/dependency policy: the core
    # still supports Win7 SP1 and stays stdlib-only, but this plugin does not.
    platforms = ("Windows 10/11", "Linux")
    unsupported_platforms = ("Windows 7",)
    dependencies = ()
    platform_note = "系统要求：Windows 10/11 或 Linux；不支持 Windows 7。"

    def __init__(self, env=None):
        self._env = env
        self._parser = None
        # Set only while an MCP stdio session owns one long-lived local API
        # client; ordinary CLI commands always open their own short-lived one.
        self._bound_client = None

    def _env_value(self, key):
        source = self._env if self._env is not None else os.environ
        return source.get(key)

    def enabled(self):
        flag = str(self._env_value("MIHOME_PC_AGENT_CLI") or "").strip().lower()
        return flag not in _OFF_WORDS

    def available(self):
        if not self.enabled():
            return False, "已通过 MIHOME_PC_AGENT_CLI 禁用"
        return True, ""

    def _add_common(self, parser):
        parser.add_argument("--url", default=None,
                            help="本机运行中实例地址（仅 127.0.0.1/localhost/::1）")
        parser.add_argument("--timeout", type=float, default=15.0,
                            help="HTTP 超时秒数（默认 15）")
        parser.add_argument("--compact", action="store_true",
                            help="单行 JSON 输出；devices/scenes 默认精简字段")
        parser.add_argument("--fields", default=None,
                            help="逗号分隔字段投影（devices/scenes，如 did,name,online）")
        parser.add_argument("--session-home", action="store_true",
                            help="确认允许修改共享运行实例的当前家庭（select-home/api）")

    def register(self, subparsers):
        parser = subparsers.add_parser(
            "agent", help="AI Agent 用 JSON CLI（可选插件）",
            description="供 AI Agent 调用的 JSON 命令行；通过本机 HTTP API 操作。")
        parser.set_defaults(func=self.run)
        self._parser = parser
        commands = parser.add_subparsers(dest="agent_command")

        def add(name, handler, help_text):
            cmd = commands.add_parser(name, help=help_text,
                                      description=help_text)
            self._add_common(cmd)
            cmd.set_defaults(func=self.run, agent_handler=handler)
            return cmd

        add("status", self._cmd_status, "账号/服务状态")
        add("meta", self._cmd_meta, "版本/数据目录/插件文案覆盖")
        add("plugins", self._cmd_plugins, "插件清单与可选插件状态")
        devices = add("devices", self._cmd_devices,
                      "设备列表（精简字段需 --compact/--fields）")
        devices.add_argument("--limit", type=int, default=None,
                             help="最多返回多少条（本地分页，先过滤再截取）")
        devices.add_argument("--offset", type=int, default=0,
                             help="跳过的条数（默认 0）")
        devices.add_argument("--query", default=None,
                             help="按 did/name/model/home_name/room 过滤（不区分大小写）")
        devices.add_argument("--online-only", action="store_true",
                             help="只返回在线设备")
        add("states", self._cmd_states, "批刷新并返回设备状态")

        device = add("device", self._cmd_device, "读取单台设备视图（spec 生成）")
        device.add_argument("did")

        set_cmd = add("set", self._cmd_set, "写设备属性（会改变设备状态）")
        set_cmd.add_argument("did")
        set_cmd.add_argument("siid", type=int)
        set_cmd.add_argument("piid", type=int)
        set_cmd.add_argument("value", help="JSON 标量（true/1/文本）")

        action = add("action", self._cmd_action, "执行设备动作（会改变设备状态）")
        action.add_argument("did")
        action.add_argument("siid", type=int)
        action.add_argument("aiid", type=int)
        action.add_argument("--inputs", default=None,
                            help="inline 动作参数 JSON 对象")

        add("scenes", self._cmd_scenes, "场景/自动化列表（--compact 精简）")

        run_scene = add("run-scene", self._cmd_run_scene, "执行手动场景")
        run_scene.add_argument("scene_id")

        scene_status = add("scene-status", self._cmd_scene_status,
                          "启用/停用自动化（on|off）")
        scene_status.add_argument("scene_id")
        scene_status.add_argument("enable")

        add("homes", self._cmd_homes, "家庭列表与当前选择")

        select_home = add("select-home", self._cmd_select_home,
                          "切换当前家庭（共享实例需 --session-home）")
        select_home.add_argument("home_id")

        add("messages", self._cmd_messages, "消息中心最新消息")
        add("schema", self._cmd_schema, "输出机器可读的命令清单")

        api = add("api", self._cmd_api, "调用白名单内 /api/ 路由（通用入口）")
        api.add_argument("method")
        api.add_argument("path")
        api.add_argument("--body", default=None, help="POST JSON body")

        mcp = add("mcp", self._cmd_mcp,
                  "启动 MCP stdio 服务（默认只读；--allow-write 开放写入）")
        mcp.add_argument("--allow-write", action="store_true",
                         help="向 MCP 客户端开放写入类工具（set/action/scene/select-home）")
        return parser

    # -- command implementations --------------------------------------
    @contextlib.contextmanager
    def _client_scope(self, args):
        if self._bound_client is not None:
            yield self._bound_client
            return
        with _api_client(args) as client:
            yield client

    def _call(self, args, method, path, body=None):
        with self._client_scope(args) as client:
            return client.call(method, path, body)

    def _cmd_status(self, args):
        return self._call(args, "GET", "/api/status")

    def _cmd_meta(self, args):
        return self._call(args, "GET", "/api/meta")

    def _cmd_plugins(self, args):
        return self._call(args, "GET", "/api/plugins")

    def _cmd_devices(self, args):
        limit = getattr(args, "limit", None)
        if limit is not None:
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                raise AgentCliError("--limit must be an integer", 2,
                                    code="invalid_argument")
            if limit <= 0:
                raise AgentCliError("--limit must be positive", 2,
                                    code="invalid_argument")
        offset = getattr(args, "offset", 0) or 0
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            raise AgentCliError("--offset must be an integer", 2,
                                code="invalid_argument")
        if offset < 0:
            raise AgentCliError("--offset must be >= 0", 2,
                                code="invalid_argument")
        query = getattr(args, "query", None)
        if query is not None and not isinstance(query, str):
            raise AgentCliError("--query must be a string", 2,
                                code="invalid_argument")
        query = (query or "").strip().lower()
        online_only = bool(getattr(args, "online_only", False))
        payload = self._call(args, "GET", "/api/devices")
        if not isinstance(payload, dict):
            return payload
        items = payload.get("devices")
        if not isinstance(items, list):
            return payload
        fields = _parse_fields(getattr(args, "fields", None))
        if fields is None and getattr(args, "compact", False):
            fields = ["did", "name", "online"]
        paged = (limit is not None or offset > 0 or bool(query)
                 or online_only)
        if not fields and not paged:
            return payload
        filtered = []
        for item in items:
            if query or online_only:
                if not isinstance(item, dict):
                    continue
                if online_only and not bool(item.get("online")):
                    continue
                if query:
                    haystack = " ".join(
                        str(item.get(key) or "")
                        for key in ("did", "name", "model",
                                    "home_name", "room")).lower()
                    if query not in haystack:
                        continue
            filtered.append(item)
        total = len(filtered)
        selected = filtered[offset:]
        if limit is not None:
            selected = selected[:limit]
        devices = ([_project(item, fields) for item in selected]
                   if fields else selected)
        if paged:
            result = {
                "count": len(devices),
                "total": total,
                "offset": offset,
                "limit": limit,
                "has_more": offset + len(devices) < total,
                "devices": devices,
            }
        else:
            result = {"count": len(devices), "devices": devices}
        if payload.get("devices_warning"):
            result["warning"] = payload.get("devices_warning")
        return result

    def _cmd_states(self, args):
        return self._call(args, "GET", "/api/states")

    def _cmd_device(self, args):
        return self._call(args, "GET",
                          "/api/device?did=" + urllib.parse.quote(args.did))

    def _cmd_set(self, args):
        return self._call(args, "POST", "/api/set", {
            "did": args.did, "siid": int(args.siid), "piid": int(args.piid),
            "value": _parse_value(args.value)})

    def _cmd_action(self, args):
        inputs = None
        if args.inputs is not None:
            try:
                inputs = json.loads(args.inputs)
            except ValueError:
                raise AgentCliError("--inputs must be valid JSON", 2,
                                    code="invalid_json")
            if inputs is not None and not isinstance(inputs, dict):
                raise AgentCliError("--inputs must be a JSON object", 2,
                                    code="invalid_argument")
        body = {"did": args.did, "siid": int(args.siid), "aiid": int(args.aiid)}
        if inputs is not None:
            body["inputs"] = inputs
        return self._call(args, "POST", "/api/action", body)

    def _cmd_scenes(self, args):
        payload = self._call(args, "GET", "/api/scenes")
        fields = _parse_fields(getattr(args, "fields", None))
        if fields is None and getattr(args, "compact", False):
            fields = ["id", "name", "enabled"]
        if not fields or not isinstance(payload, dict):
            return payload
        result = {}
        for key, value in payload.items():
            if key in ("scenes", "automations") and isinstance(value, list):
                result[key] = [_project(item, fields) for item in value]
            elif not isinstance(value, (list, dict)):
                result[key] = value
        return result

    def _cmd_run_scene(self, args):
        return self._call(args, "POST", "/api/scene/run",
                          {"scene_id": args.scene_id})

    def _cmd_scene_status(self, args):
        return self._call(args, "POST", "/api/scene/status",
                          {"scene_id": args.scene_id,
                           "enable": _parse_bool(args.enable)})

    def _cmd_homes(self, args):
        return self._call(args, "GET", "/api/homes")

    def _cmd_select_home(self, args):
        with self._client_scope(args) as client:
            if client.shared and not getattr(args, "session_home", False):
                raise AgentCliError(
                    "select-home changes the shared running app's current home; "
                    "pass --session-home (CLI) or confirm_shared_state=true "
                    "(MCP) to confirm", 2,
                    {"hint": "explicit confirmation is required for shared-state change"},
                    code="shared_state_blocked")
            return client.call("POST", "/api/home/select",
                               {"home_id": args.home_id})

    def _cmd_messages(self, args):
        return self._call(args, "GET", "/api/messages")

    def _cmd_schema(self, args):
        schema = {
            "plugin": self.id,
            "version": self.version,
            "platforms": list(self.platforms),
            "unsupported_platforms": list(self.unsupported_platforms),
            "dependencies": list(self.dependencies),
            "platform_note": self.platform_note,
            "commands": _COMMAND_SCHEMA,
            "usage": "mihome-pc agent <command> [--url URL] "
                     "[--timeout N] [--compact] [--fields a,b] "
                     "[--session-home]",
            "side_effects_values": list(SIDE_EFFECTS_VALUES),
            "error_codes": list(ERROR_CODES),
            "exit_codes": dict(EXIT_CODES),
            "api_allowlist": {
                "GET": sorted(_ALLOWED_GET),
                "POST": sorted(_ALLOWED_POST),
            },
            "compact_default_fields": {
                "devices": ["did", "name", "online"],
                "scenes": ["id", "name", "enabled"],
            },
            "composition": {
                "mode": "agent-composed",
                "note": ("CLI 提供设备/场景的基础读写与控制原语，不内置所有场景玩法；"
                         "用户或自己的 AI Agent 可根据设备能力自行探索组合。"
                         "写入前先读设备控件与当前状态，结束后恢复原状态。"),
                "examples": [
                    "呼吸灯：保持色温，按时间序列改变亮度，再恢复原亮度",
                    "任务状态灯：用亮度/色温/开关组合表达完成、等待或异常，结束后恢复",
                ],
            },
        }
        try:
            from .agent_mcp import MCP_PROTOCOL_VERSIONS, public_tools
            schema["mcp"] = {
                "transport": "stdio",
                "protocol_versions": list(MCP_PROTOCOL_VERSIONS),
                "default_read_only": True,
                "write_flag": "--allow-write",
                "tools": public_tools(allow_write=True),
            }
        except Exception:                       # noqa: BLE001 - optional detail
            schema["mcp"] = {"transport": "stdio",
                             "default_read_only": True}
        return schema

    def _cmd_api(self, args):
        method = str(args.method or "").upper()
        if method not in ("GET", "POST"):
            raise AgentCliError("method must be GET or POST", 2,
                                code="invalid_argument")
        path = args.path
        if not isinstance(path, str) or not path.startswith("/api/"):
            raise AgentCliError("path must start with /api/", 2,
                                code="invalid_argument")
        if "://" in path or ".." in path:
            raise AgentCliError("invalid path", 2, code="invalid_argument")
        allowed, base = _api_path_allowed(method, path)
        if not allowed:
            raise AgentCliError(
                "endpoint is not allowed for the agent CLI", 2,
                {"path": path, "method": method},
                code="endpoint_not_allowed")
        body = None
        if method == "POST":
            if "?" in path:
                raise AgentCliError("POST path must not include a query", 2,
                                    code="invalid_argument")
            if args.body is None:
                body = {}
            else:
                try:
                    body = json.loads(args.body)
                except ValueError:
                    raise AgentCliError("--body must be valid JSON", 2,
                                        code="invalid_json")
                if not isinstance(body, dict):
                    raise AgentCliError("--body must be a JSON object", 2,
                                        code="invalid_argument")
        with self._client_scope(args) as client:
            if (method == "POST" and base == "/api/home/select"
                    and client.shared
                    and not getattr(args, "session_home", False)):
                raise AgentCliError(
                    "/api/home/select changes the shared running app's current "
                    "home; pass --session-home (CLI) or confirm_shared_state=true "
                    "(MCP) to confirm", 2,
                    {"hint": "explicit confirmation is required for shared-state change"},
                    code="shared_state_blocked")
            return client.call(method, path, body)

    def _cmd_mcp(self, args):
        from .agent_mcp import run_mcp_server
        return run_mcp_server(self, args,
                              allow_write=bool(getattr(args, "allow_write", False)))

    # -- entry point ---------------------------------------------------
    def run(self, args):
        command = getattr(args, "agent_command", None)
        handler = getattr(args, "agent_handler", None)
        if not command or handler is None:
            _write_json({
                "ok": False, "code": "usage_error",
                "error": "agent subcommand required",
                "hint": "run 'mihome-pc agent --help' for the command list",
            }, bool(getattr(args, "compact", False)), stream=sys.stderr)
            return 2
        try:
            payload = handler(args)
        except AgentCliError as exc:
            error = {"ok": False, "code": exc.code, "error": str(exc)}
            for key, value in exc.extra.items():
                if key not in ("code", "error"):
                    error[key] = value
            _write_json(error, bool(getattr(args, "compact", False)),
                        stream=sys.stderr)
            return exc.exit_code
        except Exception as exc:                # noqa: BLE001 - CLI boundary
            _write_json({"ok": False, "code": "internal_error",
                         "error": "internal error (%s)" % type(exc).__name__},
                        bool(getattr(args, "compact", False)),
                        stream=sys.stderr)
            return 1
        if command == "mcp":
            return int(payload or 0)
        _write_json(payload, bool(getattr(args, "compact", False)))
        return 0
