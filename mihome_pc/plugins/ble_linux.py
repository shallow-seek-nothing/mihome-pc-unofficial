"""Read-only Linux BLE backend for the optional Bluetooth plugin.

Uses BlueZ's system tools only: ``bluetoothctl`` for the scan toggle and
``busctl`` for the parsed ``org.bluez`` object tree.  No pairing, no bonding and
no GATT reads/writes are performed.  GATT inspection on Linux only reports
service/characteristic objects BlueZ has already resolved; it never calls
Device1.Connect, because that could initiate pairing.
"""
import contextlib
import json
import shutil
import subprocess
import time

__all__ = ["BleLinuxError", "run_linux_backend"]


class BleLinuxError(Exception):
    def __init__(self, message, code="backend_failed"):
        Exception.__init__(self, message)
        self.code = code


def _which(name):
    return shutil.which(name) or ""


def _run(command, timeout):
    if not _which(command[0]):
        raise BleLinuxError("缺少系统命令：%s（需要 BlueZ 的 bluetoothctl 与 busctl）"
                            % command[0], "backend_missing")
    try:
        process = subprocess.run(command, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise BleLinuxError("BlueZ 命令超时：%s" % command[0], "timeout")
    except OSError as exc:
        raise BleLinuxError("BlueZ 命令启动失败（%s）" % type(exc).__name__,
                            "backend_failed")
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", "replace").strip()
        raise BleLinuxError(detail or ("%s 退出码 %s" %
                                       (command[0], process.returncode)))
    return process.stdout


def _managed_objects(timeout=8.0):
    raw = _run(["busctl", "--json=short", "--system", "call", "org.bluez", "/",
                "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
               timeout=timeout)
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
        data = payload.get("data")
        objects = data[0] if isinstance(data, list) and data else {}
    except (ValueError, AttributeError, TypeError):
        raise BleLinuxError("BlueZ GetManagedObjects 返回了无法解析的数据")
    if not isinstance(objects, dict):
        raise BleLinuxError("BlueZ GetManagedObjects 返回结构异常")
    return objects


def _prop_value(value):
    if isinstance(value, dict) and "data" in value:
        return value.get("data")
    return value


def _props(objects, path, interface):
    obj = objects.get(path)
    if not isinstance(obj, dict):
        return {}
    iface = obj.get(interface)
    return iface if isinstance(iface, dict) else {}


def _bytes_from(value):
    if isinstance(value, list):
        out = []
        for item in value:
            try:
                out.append(int(item) & 0xFF)
            except (TypeError, ValueError):
                return b""
        return bytes(out)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return b""
    return b""


def _device_info(address, props):
    name = _prop_value(props.get("Name")) or _prop_value(props.get("Alias")) or ""
    rssi = _prop_value(props.get("RSSI"))
    try:
        rssi = int(rssi) if rssi is not None else None
    except (TypeError, ValueError):
        rssi = None
    uuids = _prop_value(props.get("UUIDs")) or []
    if not isinstance(uuids, list):
        uuids = []
    manufacturer = []
    raw_mfg = _prop_value(props.get("ManufacturerData")) or {}
    if isinstance(raw_mfg, dict):
        for company, data in raw_mfg.items():
            payload = _prop_value(data)
            try:
                company_id = int(company)
            except (TypeError, ValueError):
                company_id = company
            manufacturer.append({
                "company_id": company_id,
                "data_hex": _bytes_from(payload).hex(),
            })
    service_data = []
    raw_sd = _prop_value(props.get("ServiceData")) or {}
    if isinstance(raw_sd, dict):
        for uuid, data in raw_sd.items():
            payload = _prop_value(data)
            service_data.append({
                "uuid": str(uuid).lower(),
                "data_hex": _bytes_from(payload).hex(),
            })
    return {
        "address": address,
        "address_type": str(_prop_value(props.get("AddressType")) or "unknown"),
        "name": name,
        "rssi": rssi,
        "service_uuids": [str(item).lower() for item in uuids],
        "manufacturer_data": manufacturer,
        "service_data": service_data,
    }


def _devices(objects):
    devices = {}
    for path, obj in objects.items():
        if not isinstance(path, str) or not isinstance(obj, dict):
            continue
        iface = obj.get("org.bluez.Device1")
        if not isinstance(iface, dict):
            continue
        address = _prop_value(iface.get("Address"))
        if isinstance(address, str) and address:
            devices[address.upper()] = _device_info(address.upper(), iface)
    return devices


def _status(objects):
    radios = []
    available = False
    for path, obj in objects.items():
        if not isinstance(obj, dict):
            continue
        adapter = obj.get("org.bluez.Adapter1")
        if not isinstance(adapter, dict):
            continue
        alias = (_prop_value(adapter.get("Alias"))
                 or _prop_value(adapter.get("Address")) or path)
        powered = bool(_prop_value(adapter.get("Powered")))
        radios.append({"name": str(alias), "state": "On" if powered else "Off",
                       "path": path})
        if powered:
            available = True
    return {
        "ok": True,
        "action": "status",
        "backend": "bluez",
        "bluetooth_radios": radios,
        "bluetooth_available": available,
    }


def _known(objects):
    devices = list(_devices(objects).values())
    for item in devices:
        item["seen_count"] = 1
    return {
        "ok": True,
        "action": "known",
        "backend": "bluez",
        "count": len(devices),
        "devices": devices,
    }


def _scan(seconds, timeout):
    bluetoothctl = _which("bluetoothctl")
    if not bluetoothctl:
        raise BleLinuxError("缺少系统命令：bluetoothctl（需要 BlueZ）",
                            "backend_missing")
    deadline = time.monotonic() + seconds
    proc = None
    try:
        try:
            proc = subprocess.Popen(
                [bluetoothctl, "--timeout", str(seconds), "scan", "on"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise BleLinuxError("bluetoothctl 启动失败（%s）"
                                % type(exc).__name__)
        seen = {}
        first = True
        while time.monotonic() < deadline:
            objects = _managed_objects(timeout=min(8.0, max(1.0, timeout)))
            for address, info in _devices(objects).items():
                previous = seen.get(address)
                if previous is None:
                    info["seen_count"] = 1
                    seen[address] = info
                else:
                    info["seen_count"] = int(previous.get("seen_count", 1)) + 1
                    seen[address] = info
            if first and proc.poll() is not None and proc.returncode not in (0, None):
                detail = "bluetoothctl 退出码 %s" % proc.returncode
                if not seen:
                    raise BleLinuxError(detail, "scan_failed")
            first = False
            time.sleep(0.8)
        return {
            "ok": True,
            "action": "scan",
            "backend": "bluez",
            "seconds": seconds,
            "count": len(seen),
            "devices": list(seen.values()),
        }
    finally:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.wait(timeout=2.0)
            except Exception:                   # noqa: BLE001
                with contextlib.suppress(Exception):
                    proc.terminate()


def _inspect(address, objects):
    address = address.upper()
    device = _devices(objects).get(address)
    if device is None:
        raise BleLinuxError("BlueZ 中没有该 BLE 设备：%s" % address,
                            "device_not_found")
    device_path = None
    for path, obj in objects.items():
        if not isinstance(obj, dict):
            continue
        iface = obj.get("org.bluez.Device1")
        if isinstance(iface, dict):
            addr = _prop_value(iface.get("Address"))
            if isinstance(addr, str) and addr.upper() == address:
                device_path = path
                break
    services = []
    by_uuid = {}
    if device_path:
        for path, obj in objects.items():
            if not isinstance(path, str) or not isinstance(obj, dict):
                continue
            if not path.startswith(device_path + "/"):
                continue
            svc = obj.get("org.bluez.GattService1")
            if isinstance(svc, dict):
                entry = {
                    "uuid": str(_prop_value(svc.get("UUID")) or "").lower(),
                    "characteristics": [],
                }
                services.append(entry)
                by_uuid[path] = entry
        for path, obj in objects.items():
            if not isinstance(path, str) or not isinstance(obj, dict):
                continue
            if not path.startswith(device_path + "/"):
                continue
            char = obj.get("org.bluez.GattCharacteristic1")
            if not isinstance(char, dict):
                continue
            parent = path.rsplit("/", 1)[0]
            entry = by_uuid.get(parent)
            if entry is None:
                continue
            flags = _prop_value(char.get("Flags")) or []
            if not isinstance(flags, list):
                flags = []
            entry["characteristics"].append({
                "uuid": str(_prop_value(char.get("UUID")) or "").lower(),
                "properties": ",".join(str(item) for item in flags),
                "user_description": "",
            })
    if not services:
        raise BleLinuxError(
            "Linux 的 GATT 枚举只读取 BlueZ 已解析的服务；设备尚未连接或未完成服务发现。"
            "本插件不会自动连接/配对设备。", "gatt_unavailable")
    return {
        "ok": True,
        "action": "inspect",
        "backend": "bluez",
        "address": address,
        "name": device.get("name", ""),
        "connection_status": "unknown",
        "services": services,
        "service_count": len(services),
    }


def run_linux_backend(action, params=None, timeout=20.0):
    params = params or {}
    if action == "status":
        return _status(_managed_objects(timeout=min(8.0, timeout)))
    if action == "known":
        return _known(_managed_objects(timeout=min(15.0, timeout)))
    if action == "scan":
        try:
            seconds = int(params.get("Seconds") or 8)
        except (TypeError, ValueError):
            raise BleLinuxError("Seconds must be an integer", "invalid_argument")
        return _scan(max(1, min(60, seconds)), timeout)
    if action == "inspect":
        address = str(params.get("Address") or "").strip().upper()
        return _inspect(address, _managed_objects(timeout=min(10.0, timeout)))
    raise BleLinuxError("未知的 BLE 操作：%s" % action, "invalid_argument")
