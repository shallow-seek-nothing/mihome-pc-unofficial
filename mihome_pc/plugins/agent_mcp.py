"""MCP (Model Context Protocol) stdio server for the optional Agent CLI.

The transport is newline-delimited JSON-RPC 2.0 on stdin/stdout.  It uses only
the standard library so the Windows build's embedded Python 3.8 can run it and
no extra install is required, while the project rule still allows optional
plugins to add dependencies when they buy something real.

Security posture mirrors the CLI: every tool call goes through the same local
HTTP API, allowlist, audit header, response sanitizer and shared-home guard.
The server exposes only read tools by default; ``--allow-write`` opts in to the
write tools.
"""
import argparse
import contextlib
import json
import sys

from .. import VERSION
from .agent_cli import AgentCliError, _api_client

MCP_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_LATEST_PROTOCOL = MCP_PROTOCOL_VERSIONS[0]

MCP_TOOL_NAMES = (
    ("mihome_status", True),
    ("mihome_meta", True),
    ("mihome_plugins", True),
    ("mihome_devices", True),
    ("mihome_device", True),
    ("mihome_states", True),
    ("mihome_scenes", True),
    ("mihome_homes", True),
    ("mihome_messages", True),
    ("mihome_update_status", True),
    ("mihome_set_property", False),
    ("mihome_action", False),
    ("mihome_run_scene", False),
    ("mihome_scene_status", False),
    ("mihome_select_home", False),
    ("mihome_messages_read", False),
)


def public_tools(allow_write=True):
    """Small, JSON-safe tool summary for ``agent schema``."""
    return [{"name": name, "read_only": read_only}
            for name, read_only in MCP_TOOL_NAMES
            if allow_write or read_only]


def _schema(properties=None, required=()):
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


def _fields_schema():
    return {
        "anyOf": [
            {"type": "string"},
            {"type": "array", "items": {"type": "string"}},
        ],
        "description": "逗号分隔或字符串数组形式的字段投影（例如 did,name,online）",
    }


def _require_str(arguments, key):
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AgentCliError("%s is required (string)" % key, 2,
                            code="invalid_argument")
    return value


def _require_int(arguments, key, minimum=None):
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise AgentCliError("%s is required (integer)" % key, 2,
                            code="invalid_argument")
    if minimum is not None and value < minimum:
        raise AgentCliError("%s must be >= %d" % (key, minimum), 2,
                            code="invalid_argument")
    return value


def _optional_int(arguments, key, default=None, minimum=None):
    value = arguments.get(key, default)
    if value is None:
        return default
    return _require_int({key: value}, key, minimum=minimum)


def _optional_bool(arguments, key, default=False):
    value = arguments.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise AgentCliError("%s must be a boolean" % key, 2,
                            code="invalid_argument")
    return value


def _optional_str(arguments, key, default=None):
    value = arguments.get(key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise AgentCliError("%s must be a string" % key, 2,
                            code="invalid_argument")
    return value


def _fields_text(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ",".join(value)
    raise AgentCliError("fields must be a string or an array of strings", 2,
                        code="invalid_argument")


def _error(message_id, code, message):
    return {"jsonrpc": "2.0", "id": message_id,
            "error": {"code": code, "message": message}}


def _result(message_id, payload):
    return {"jsonrpc": "2.0", "id": message_id, "result": payload}


class McpServer:
    """Minimal MCP tools server.  One instance owns one request loop."""

    def __init__(self, plugin, base_args, allow_write=False, client=None):
        self.plugin = plugin
        self.base_args = base_args
        self.allow_write = bool(allow_write)
        self.client = client
        self.initialized = False
        self._tools = self._build_tools()

    # -- tool catalog --------------------------------------------------
    def _ns(self, **values):
        data = {
            "url": getattr(self.base_args, "url", None),
            "timeout": getattr(self.base_args, "timeout", 15.0),
            "compact": False,
            "fields": None,
            "session_home": False,
        }
        data.update(values)
        return argparse.Namespace(**data)

    def _build_tools(self):
        tools = []

        def add(name, description, properties, required, handler,
                read_only):
            tools.append({
                "name": name,
                "description": description,
                "inputSchema": _schema(properties, required),
                "annotations": {
                    "readOnlyHint": bool(read_only),
                    "destructiveHint": False,
                    "idempotentHint": bool(read_only),
                    "openWorldHint": True,
                },
                "handler": handler,
                "_read_only": read_only,
            })

        def read(handler):
            def call(arguments):
                return handler(arguments)
            return call

        add("mihome_status",
            "读取米家 PC 控制端的账号/服务状态（版本、演示模式、凭据保护等）。",
            {}, [], read(lambda a: self.plugin._cmd_status(self._ns())), True)

        add("mihome_meta",
            "读取应用版本、数据目录与插件文案覆盖情况。",
            {}, [], read(lambda a: self.plugin._cmd_meta(self._ns())), True)

        add("mihome_plugins",
            "读取内置 HTTP 插件清单、可选桌面/工具插件及其平台和依赖声明。",
            {}, [], read(lambda a: self.plugin._cmd_plugins(self._ns())), True)

        def devices(arguments):
            fields = _fields_text(arguments.get("fields"))
            ns = self._ns(
                compact=fields is None,
                fields=fields,
                limit=_optional_int(arguments, "limit", minimum=1),
                offset=_optional_int(arguments, "offset", default=0, minimum=0),
                query=_optional_str(arguments, "query"),
                online_only=_optional_bool(arguments, "online_only", False),
            )
            return self.plugin._cmd_devices(ns)

        add("mihome_devices",
            "读取当前家庭设备列表。默认只返回 did/name/online；支持字段投影、"
            "limit/offset 分页、query 搜索与 online_only 过滤。",
            {
                "fields": _fields_schema(),
                "limit": {"type": "integer", "minimum": 1,
                          "description": "最多返回多少条（先过滤再截取）"},
                "offset": {"type": "integer", "minimum": 0,
                           "description": "跳过的条数，默认 0"},
                "query": {"type": "string",
                          "description": "按 did/name/model/home_name/room 匹配，不区分大小写"},
                "online_only": {"type": "boolean",
                                "description": "只返回在线设备"},
            },
            [], devices, True)

        def device(arguments):
            did = _require_str(arguments, "did")
            return self.plugin._cmd_device(self._ns(did=did))

        add("mihome_device",
            "读取单台设备视图（spec 生成的控件与当前状态）。",
            {"did": {"type": "string", "description": "设备 did"}},
            ["did"], device, True)

        add("mihome_states",
            "批量刷新并返回当前家庭设备状态（会向云端/设备发起读取）。",
            {}, [], read(lambda a: self.plugin._cmd_states(self._ns())), True)

        def scenes(arguments):
            fields = _fields_text(arguments.get("fields"))
            ns = self._ns(compact=fields is None, fields=fields)
            return self.plugin._cmd_scenes(ns)

        add("mihome_scenes",
            "读取场景与自动化列表；默认只返回 id/name/enabled，可用 fields 覆盖。",
            {"fields": _fields_schema()}, [], scenes, True)

        add("mihome_homes",
            "读取家庭列表与当前选择。",
            {}, [], read(lambda a: self.plugin._cmd_homes(self._ns())), True)

        add("mihome_messages",
            "读取消息中心最新消息。",
            {}, [], read(lambda a: self.plugin._cmd_messages(self._ns())), True)

        def update_status(arguments):
            return self.plugin._cmd_api(self._ns(
                method="GET", path="/api/update/status", body=None))

        add("mihome_update_status",
            "读取客户端更新状态（不执行下载、安装或确认更新）。",
            {}, [], update_status, True)

        def set_property(arguments):
            did = _require_str(arguments, "did")
            siid = _require_int(arguments, "siid", minimum=0)
            piid = _require_int(arguments, "piid", minimum=0)
            if "value" not in arguments:
                raise AgentCliError("value is required", 2,
                                    code="invalid_argument")
            value = arguments.get("value")
            return self.plugin._cmd_set(self._ns(
                did=did, siid=siid, piid=piid,
                value=json.dumps(value, ensure_ascii=False)))

        add("mihome_set_property",
            "写设备属性（会改变真实设备状态）。需要启动时 --allow-write。",
            {
                "did": {"type": "string", "description": "设备 did"},
                "siid": {"type": "integer", "minimum": 0},
                "piid": {"type": "integer", "minimum": 0},
                "value": {"description": "属性值（JSON 标量或对象）"},
            },
            ["did", "siid", "piid", "value"], set_property, False)

        def action(arguments):
            did = _require_str(arguments, "did")
            siid = _require_int(arguments, "siid", minimum=0)
            aiid = _require_int(arguments, "aiid", minimum=0)
            inputs = arguments.get("inputs")
            if inputs is not None and not isinstance(inputs, dict):
                raise AgentCliError("inputs must be an object", 2,
                                    code="invalid_argument")
            return self.plugin._cmd_action(self._ns(
                did=did, siid=siid, aiid=aiid,
                inputs=(json.dumps(inputs, ensure_ascii=False)
                        if inputs is not None else None)))

        add("mihome_action",
            "执行设备动作（会改变真实设备状态）。需要启动时 --allow-write。",
            {
                "did": {"type": "string", "description": "设备 did"},
                "siid": {"type": "integer", "minimum": 0},
                "aiid": {"type": "integer", "minimum": 0},
                "inputs": {"type": "object",
                           "description": "inline 动作参数对象（可选）",
                           "additionalProperties": True},
            },
            ["did", "siid", "aiid"], action, False)

        def run_scene(arguments):
            scene_id = _require_str(arguments, "scene_id")
            return self.plugin._cmd_run_scene(self._ns(scene_id=scene_id))

        add("mihome_run_scene",
            "执行手动场景（会改变设备状态）。需要启动时 --allow-write。",
            {"scene_id": {"type": "string", "description": "场景 id"}},
            ["scene_id"], run_scene, False)

        def scene_status(arguments):
            scene_id = _require_str(arguments, "scene_id")
            enable = _optional_bool(arguments, "enable", None)
            if enable is None:
                raise AgentCliError("enable is required (boolean)", 2,
                                    code="invalid_argument")
            return self.plugin._cmd_scene_status(self._ns(
                scene_id=scene_id, enable="true" if enable else "false"))

        add("mihome_scene_status",
            "启用或停用自动化。需要启动时 --allow-write。",
            {
                "scene_id": {"type": "string", "description": "场景/自动化 id"},
                "enable": {"type": "boolean", "description": "true 启用，false 停用"},
            },
            ["scene_id", "enable"], scene_status, False)

        def select_home(arguments):
            home_id = _require_str(arguments, "home_id")
            confirm = _optional_bool(arguments, "confirm_shared_state", False)
            return self.plugin._cmd_select_home(self._ns(
                home_id=home_id, session_home=confirm))

        add("mihome_select_home",
            "切换当前家庭。复用共享运行实例时必须传 confirm_shared_state=true；"
            "一次性服务可直接执行。需要启动时 --allow-write。",
            {
                "home_id": {"type": "string", "description": "目标家庭 id"},
                "confirm_shared_state": {
                    "type": "boolean",
                    "description": "确认允许修改共享运行实例的全局当前家庭",
                },
            },
            ["home_id"], select_home, False)

        def messages_read(arguments):
            return self.plugin._cmd_api(self._ns(
                method="POST", path="/api/messages/read", body="{}"))

        add("mihome_messages_read",
            "把当前家庭的消息标记为已读。需要启动时 --allow-write。",
            {}, [], messages_read, False)

        return tools

    def visible_tools(self):
        return [tool for tool in self._tools
                if self.allow_write or tool["_read_only"]]

    def _tool_public(self, tool):
        return {
            "name": tool["name"],
            "description": tool["description"],
            "inputSchema": tool["inputSchema"],
            "annotations": tool["annotations"],
        }

    # -- JSON-RPC ------------------------------------------------------
    def handle_message(self, message):
        if not isinstance(message, dict):
            return _error(None, -32600, "Invalid Request")
        message_id = message.get("id")
        notification = "id" not in message
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            if notification:
                return None
            return _error(message_id, -32600, "Invalid Request")
        if notification:
            return None

        if method == "initialize":
            params = message.get("params")
            if params is None:
                params = {}
            if not isinstance(params, dict):
                return _error(message_id, -32602, "Invalid params")
            requested = params.get("protocolVersion")
            protocol = (requested if requested in MCP_PROTOCOL_VERSIONS
                        else _LATEST_PROTOCOL)
            self.initialized = True
            return _result(message_id, {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mihome-pc", "version": VERSION},
                "instructions": (
                    "米家 PC 控制端本地工具。默认只读；写入工具需启动时加 "
                    "--allow-write。所有操作经本机回环 API，响应已脱敏；"
                    "共享运行实例下切换家庭需 confirm_shared_state=true。"
                    "CLI/MCP 只提供基础读写与控制原语，不内置所有场景玩法；"
                    "用户或 AI Agent 应自行探索组合（如用亮度/色温/开关合成呼吸灯或"
                    "任务状态灯），写入前先读设备控件与当前状态，并在结束后恢复原状态。"
                ),
            })

        if not self.initialized:
            return _error(message_id, -32002, "Server not initialized")

        if method == "ping":
            return _result(message_id, {})

        if method == "tools/list":
            return _result(message_id, {
                "tools": [self._tool_public(tool)
                          for tool in self.visible_tools()],
            })

        if method == "tools/call":
            return self._call_tool(message_id, message.get("params"))

        return _error(message_id, -32601, "Method not found")

    def _call_tool(self, message_id, params):
        if not isinstance(params, dict):
            return _error(message_id, -32602, "Invalid params")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _error(message_id, -32602, "Invalid params")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error(message_id, -32602, "Invalid params")
        tool = None
        for candidate in self.visible_tools():
            if candidate["name"] == name:
                tool = candidate
                break
        if tool is None:
            return _error(message_id, -32602, "Unknown tool: %s" % name)
        try:
            payload = tool["handler"](arguments)
        except AgentCliError as exc:
            error = {"ok": False, "code": exc.code, "error": str(exc)}
            for key, value in exc.extra.items():
                if key not in ("code", "error"):
                    error[key] = value
            return _result(message_id, self._content_result(
                error, is_error=True))
        except Exception as exc:                # noqa: BLE001 - tool boundary
            error = {
                "ok": False,
                "code": "internal_error",
                "error": "internal error (%s)" % type(exc).__name__,
            }
            return _result(message_id, self._content_result(
                error, is_error=True))
        return _result(message_id, self._content_result(
            payload, is_error=False))

    @staticmethod
    def _content_result(payload, is_error):
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        result = {
            "content": [{"type": "text", "text": text}],
            "isError": bool(is_error),
        }
        if isinstance(payload, dict):
            result["structuredContent"] = payload
        return result

    # -- transport -----------------------------------------------------
    def _serve(self, stdin, stdout):
        source = getattr(stdin, "buffer", stdin)
        for raw in source:
            if isinstance(raw, bytes):
                line = raw.decode("utf-8", "replace")
            else:
                line = raw
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self._send(stdout, _error(None, -32700, "Parse error"))
                continue
            response = self.handle_message(message)
            if response is not None:
                self._send(stdout, response)

    @staticmethod
    def _send(stream, payload):
        text = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":"))
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            buffer.write((text + "\n").encode("utf-8"))
            buffer.flush()
            return
        try:
            stream.write(text + "\n")
        except UnicodeEncodeError:
            stream.write(json.dumps(payload, ensure_ascii=True,
                                    separators=(",", ":")) + "\n")
        stream.flush()

    def run(self, stdin=None, stdout=None):
        stdin = sys.stdin if stdin is None else stdin
        stdout = sys.stdout if stdout is None else stdout
        context = None
        previous = getattr(self.plugin, "_bound_client", None)
        try:
            if self.client is None:
                context = _api_client(self.base_args)
                self.client = context.__enter__()
            self.plugin._bound_client = self.client
            with contextlib.suppress(KeyboardInterrupt):
                self._serve(stdin, stdout)
            return 0
        finally:
            self.plugin._bound_client = previous
            if context is not None:
                with contextlib.suppress(Exception):
                    context.__exit__(None, None, None)


def run_mcp_server(plugin, base_args, allow_write=False):
    """Run the MCP stdio server until stdin closes; returns 0."""
    return McpServer(plugin, base_args, allow_write=allow_write).run()
