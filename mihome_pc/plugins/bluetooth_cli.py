"""Optional read-only Bluetooth LE CLI plugin (Windows 10/11 or Linux/BlueZ).

This plugin is deliberately diagnostic/inspection-only:
  * status  - Bluetooth radio state;
  * scan    - passive BLE advertisement scan;
  * known   - devices Windows already knows about;
  * inspect - list GATT services/characteristics of one address (no writes).

It never pairs, bonds, provisions, or writes characteristics, and it does not
implement "add a new device".  Those are explicit non-goals for the project.
Windows uses PowerShell 5.1 + WinRT (embedded Python 3.8 needs no third-party
Python packages); Linux uses the BlueZ ``bluetoothctl`` + ``busctl`` tools.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys

__all__ = ["BluetoothCliPlugin", "BluetoothCliError"]

_OFF_WORDS = ("0", "off", "false", "no", "disabled")
_ADDRESS_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_SERVICE_DATA_TYPE = 0x16


class BluetoothCliError(Exception):
    def __init__(self, message, exit_code=1, extra=None, code=None):
        Exception.__init__(self, message)
        self.exit_code = exit_code
        self.extra = extra or {}
        self.code = code or ("usage_error" if exit_code == 2 else "ble_failed")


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


def _powershell():
    return (shutil.which("powershell.exe") or shutil.which("powershell")
            or "powershell.exe")


def _script_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "ble_winrt.ps1")


def _run_backend(action, params=None, timeout=20.0):
    """Invoke the PowerShell/WinRT helper and decode its base64 JSON line."""
    command = [_powershell(), "-NoProfile", "-NonInteractive",
               "-ExecutionPolicy", "Bypass", "-File", _script_path(),
               "-Action", action]
    for key, value in (params or {}).items():
        command.extend(["-" + key, str(value)])
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        process = subprocess.run(
            command, capture_output=True, timeout=timeout, creationflags=flags)
    except FileNotFoundError:
        raise BluetoothCliError(
            "Windows PowerShell was not found; this plugin needs the built-in "
            "PowerShell 5.1 + WinRT BLE APIs", 1, code="backend_missing")
    except subprocess.TimeoutExpired:
        raise BluetoothCliError(
            "BLE helper timed out after %.1fs" % timeout, 1,
            {"action": action}, code="timeout")
    except OSError as exc:
        raise BluetoothCliError(
            "BLE helper failed to start (%s)" % type(exc).__name__, 1,
            {"action": action}, code="backend_failed")
    lines = [line.strip() for line in
             process.stdout.decode("utf-8", "replace").splitlines()
             if line.strip()]
    if not lines:
        detail = process.stderr.decode("utf-8", "replace").strip()
        raise BluetoothCliError(
            "BLE helper returned no result%s"
            % (": " + detail.splitlines()[-1][:200] if detail else ""),
            1, {"action": action}, code="backend_failed")
    try:
        raw = base64.b64decode(lines[-1].encode("ascii"), validate=False)
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        raise BluetoothCliError(
            "BLE helper returned an invalid result", 1,
            {"action": action}, code="backend_failed")
    if not isinstance(payload, dict):
        raise BluetoothCliError(
            "BLE helper returned an invalid result", 1,
            {"action": action}, code="backend_failed")
    if payload.get("ok") is False:
        error = payload.get("error") or {}
        if not isinstance(error, dict):
            error = {}
        raise BluetoothCliError(
            str(error.get("message") or "BLE operation failed"), 1,
            {"action": action},
            code=str(error.get("code") or "ble_failed"))
    return payload


def _address_from_id(device_id):
    if not isinstance(device_id, str):
        return ""
    match = re.search(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})$",
                      device_id.strip())
    return match.group(1).upper() if match else ""


def _decode_service_data(sections):
    """Decode 16-bit Service Data AD structures (type 0x16)."""
    result = []
    for section in sections or []:
        if not isinstance(section, dict):
            continue
        try:
            ad_type = int(section.get("type"))
        except (TypeError, ValueError):
            continue
        if ad_type != _SERVICE_DATA_TYPE:
            continue
        hex_data = str(section.get("hex") or "")
        if len(hex_data) < 4:
            continue
        try:
            raw = bytes.fromhex(hex_data)
        except ValueError:
            continue
        uuid16 = raw[0] | (raw[1] << 8)
        result.append({
            "uuid": "0000%04x-0000-1000-8000-00805f9b34fb" % uuid16,
            "data_hex": raw[2:].hex(),
        })
    return result


def _rssi_key(item):
    """BlueZ may legitimately report RSSI=None; never compare None with int."""
    rssi = item.get("rssi") if isinstance(item, dict) else None
    if isinstance(rssi, bool) or not isinstance(rssi, (int, float)):
        return -999
    return rssi


class BluetoothCliPlugin:
    """Optional BLE diagnostic CLI; platform width is Windows 10/11 only."""

    id = "bluetooth"
    name = "蓝牙 BLE 工具（可选）"
    version = "1.0.0"
    description = ("通过 Windows WinRT 或 Linux BlueZ 查看适配器、被动扫描广播、"
                   "列出已知 BLE 设备与只读检查 GATT 服务；不配对、不写入、"
                   "不添加设备。")
    usage = "mihome-pc bluetooth --help"
    platforms = ("Windows 10/11", "Linux")
    unsupported_platforms = ("Windows 7", "Windows 8/8.1", "macOS")
    dependencies = ("Windows: PowerShell 5.1 + WinRT BLE APIs",
                    "Linux: BlueZ bluetoothctl + busctl")
    platform_note = ("系统要求：Windows 10/11 或 Linux（BlueZ bluetoothctl + "
                     "busctl）；不支持 Windows 7。")

    def __init__(self, env=None, platform_name=None, windows_version=None,
                 linux_tools=None):
        self._env = env
        self._platform_name = platform_name
        self._windows_version = windows_version
        self._linux_tools = linux_tools
        self._parser = None

    def _env_value(self, key):
        source = self._env if self._env is not None else os.environ
        return source.get(key)

    def enabled(self):
        flag = str(self._env_value("MIHOME_PC_BLUETOOTH") or "").strip().lower()
        return flag not in _OFF_WORDS

    def _platform(self):
        platform_name = self._platform_name or sys.platform
        version = self._windows_version
        if platform_name == "win32":
            if version is None:
                try:
                    info = sys.getwindowsversion()
                    version = (info.major, info.minor)
                except Exception:               # pragma: no cover - non-Windows
                    version = None
            if version is not None and tuple(version[:2]) < (10, 0):
                return False, "仅支持 Windows 10/11；不支持 Windows 7/8/8.1"
            return True, ""
        if platform_name.startswith("linux"):
            tools = self._linux_tools
            if tools is None:
                tools = bool(shutil.which("bluetoothctl")
                             and shutil.which("busctl"))
            if not tools:
                return False, "缺少 BlueZ 工具（需要 bluetoothctl 与 busctl）"
            return True, ""
        return False, ("仅支持 Windows 10/11 或 Linux（当前平台：%s）"
                       % platform_name)

    def available(self):
        if not self.enabled():
            return False, "已通过 MIHOME_PC_BLUETOOTH 禁用"
        return self._platform()

    def register(self, subparsers):
        parser = subparsers.add_parser(
            "bluetooth", help="蓝牙 BLE 只读工具（可选，Windows / Linux）",
            description=("Windows WinRT / Linux BlueZ BLE 只读诊断：适配器状态、"
                         "被动扫描、已知设备、GATT 服务检查；"
                         "不配对、不写入、不添加设备。"))
        parser.set_defaults(func=self.run)
        self._parser = parser
        commands = parser.add_subparsers(dest="bluetooth_command")

        def add(name, handler, help_text):
            cmd = commands.add_parser(name, help=help_text,
                                      description=help_text)
            cmd.add_argument("--compact", action="store_true",
                             help="单行 JSON 输出")
            cmd.set_defaults(func=self.run, bluetooth_handler=handler)
            return cmd

        add("status", self._cmd_status, "蓝牙适配器与无线电状态")
        scan = add("scan", self._cmd_scan,
                   "被动扫描 BLE 广播（默认 8 秒；只监听，不连接）")
        scan.add_argument("--seconds", type=int, default=8,
                          help="扫描秒数（1–60，默认 8）")
        scan.add_argument("--raw", action="store_true",
                          help="包含原始 AD data_sections（用于协议研究）")
        scan.add_argument("--timeout", type=float, default=None,
                          help="子进程超时秒数（默认扫描秒数 + 10）")
        known = add("known", self._cmd_known,
                    "列出 Windows 已知的 BLE 设备（可能较慢）")
        known.add_argument("--timeout", type=float, default=45.0,
                           help="子进程超时秒数（默认 45）")
        inspect = add("inspect", self._cmd_inspect,
                      "只读检查指定地址的 GATT 服务与特征（不读取/不写入值）")
        inspect.add_argument("address",
                             help="BLE 地址，如 AA:BB:CC:DD:EE:FF")
        inspect.add_argument("--timeout", type=float, default=20.0,
                             help="子进程超时秒数（默认 20）")
        return parser

    @staticmethod
    def _timeout(value, default):
        value = default if value is None else value
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise BluetoothCliError("--timeout must be a number", 2,
                                    code="invalid_argument")
        if value <= 0:
            raise BluetoothCliError("--timeout must be positive", 2,
                                    code="invalid_argument")
        return value

    def _backend(self, action, params=None, timeout=20.0):
        platform_name = self._platform_name or sys.platform
        if platform_name.startswith("linux"):
            from . import ble_linux
            try:
                return ble_linux.run_linux_backend(action, params, timeout)
            except ble_linux.BleLinuxError as exc:
                raise BluetoothCliError(
                    str(exc), 1, {"action": action}, code=exc.code)
        return _run_backend(action, params, timeout)

    def _cmd_status(self, args):
        return self._backend("status", {}, timeout=20.0)

    def _cmd_scan(self, args):
        seconds = getattr(args, "seconds", 8)
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise BluetoothCliError("--seconds must be an integer", 2,
                                    code="invalid_argument")
        if seconds < 1 or seconds > 60:
            raise BluetoothCliError("--seconds must be between 1 and 60", 2,
                                    code="invalid_argument")
        timeout = self._timeout(getattr(args, "timeout", None), seconds + 10.0)
        payload = self._backend("scan", {"Seconds": seconds}, timeout=timeout)
        devices = payload.get("devices")
        if not isinstance(devices, list):
            devices = []
        cleaned = []
        for item in devices:
            if not isinstance(item, dict):
                continue
            item = dict(item)
            sections = item.pop("data_sections", None)
            if sections is not None:
                if "service_data" not in item:
                    item["service_data"] = _decode_service_data(sections)
                if getattr(args, "raw", False):
                    item["data_sections"] = sections
            elif "service_data" not in item:
                item["service_data"] = []
            cleaned.append(item)
        cleaned.sort(key=_rssi_key, reverse=True)
        result = {
            "ok": True,
            "action": "scan",
            "seconds": seconds,
            "count": len(cleaned),
            "devices": cleaned,
        }
        if payload.get("backend"):
            result["backend"] = payload["backend"]
        if isinstance(payload.get("warning"), str) and payload["warning"]:
            result["warning"] = payload["warning"]
        return result

    def _cmd_known(self, args):
        timeout = self._timeout(getattr(args, "timeout", None), 45.0)
        payload = self._backend("known", {}, timeout=timeout)
        devices = payload.get("devices")
        if not isinstance(devices, list):
            devices = []
        cleaned = []
        for item in devices:
            if not isinstance(item, dict):
                continue
            item = dict(item)
            address = _address_from_id(item.get("id"))
            if address:
                item["address"] = address
            cleaned.append(item)
        result = {
            "ok": True,
            "action": "known",
            "count": len(cleaned),
            "devices": cleaned,
        }
        if payload.get("backend"):
            result["backend"] = payload["backend"]
        return result

    def _cmd_inspect(self, args):
        address = str(getattr(args, "address", "") or "").strip()
        if not _ADDRESS_RE.match(address):
            raise BluetoothCliError(
                "address must be 6 colon-separated hex octets", 2,
                code="invalid_argument")
        timeout = self._timeout(getattr(args, "timeout", None), 20.0)
        payload = self._backend(
            "inspect", {"Address": address.upper()}, timeout=timeout)
        payload["address"] = address.upper()
        return payload

    def run(self, args):
        command = getattr(args, "bluetooth_command", None)
        handler = getattr(args, "bluetooth_handler", None)
        if not command or handler is None:
            _write_json({
                "ok": False, "code": "usage_error",
                "error": "bluetooth subcommand required",
                "hint": "run 'mihome-pc bluetooth --help' for the command list",
            }, bool(getattr(args, "compact", False)), stream=sys.stderr)
            return 2
        try:
            payload = handler(args)
        except BluetoothCliError as exc:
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
        _write_json(payload, bool(getattr(args, "compact", False)))
        return 0
