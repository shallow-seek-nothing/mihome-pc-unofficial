"""Install/enable state for optional plugins (default: neither installed nor enabled).

The optional plugins are shipped in the package for offline use, but they are
inert until the user explicitly installs and enables them in the extensions
page.  State lives in ``<data_dir>/optional-plugins.json``; a missing file means
"nothing installed" (fresh install and upgrades both start from this state).

CLI/tool plugins are activated on demand: after enabling, the next CLI/MCP
process reads the new state.  Desktop plugins can be hot-started/stopped via
an injectable runtime (the Linux tray uses a child process, so the web server
never needs a restart).
"""
import contextlib
import json
import os
import threading
import time

__all__ = ["PluginManager", "PluginManagerError"]

STATE_NAME = "optional-plugins.json"


class PluginManagerError(Exception):
    def __init__(self, message, code="plugin_error", status=400):
        Exception.__init__(self, message)
        self.code = code
        self.status = int(status)


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return list(value)
    except TypeError:
        return []


class PluginManager:
    def __init__(self, data_dir=None, catalog=None, runtime=None):
        self._data_dir_override = data_dir
        self._lock = threading.RLock()
        self._runtime = runtime
        self._runtime_errors = {}
        self._entries = self._build_entries(catalog)
        self._state = self._load()

    # -- state file ----------------------------------------------------
    def data_dir(self):
        if self._data_dir_override is not None:
            return self._data_dir_override
        from .cli import data_dir
        return data_dir()

    def state_path(self):
        return os.path.join(self.data_dir(), STATE_NAME)

    def _empty_state(self):
        return {"version": 1, "plugins": {}}

    def _load(self):
        path = self.state_path()
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return self._empty_state()
        if not isinstance(data, dict):
            return self._empty_state()
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            plugins = {}
        clean = {}
        for pid, item in plugins.items():
            if not isinstance(pid, str) or not isinstance(item, dict):
                continue
            if not item.get("installed"):
                continue
            clean[pid] = {
                "installed": True,
                "enabled": bool(item.get("enabled")),
                "version": str(item.get("version") or ""),
                "installed_at": item.get("installed_at") or 0,
            }
        return {"version": 1, "plugins": clean}

    def _save(self):
        path = self.state_path()
        folder = os.path.dirname(path)
        try:
            if folder and not os.path.isdir(folder):
                os.makedirs(folder)
            temp = path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(self._state, handle, ensure_ascii=False, indent=2)
                handle.flush()
                with contextlib.suppress(OSError):
                    os.fsync(handle.fileno())
            os.replace(temp, path)
        except OSError as exc:
            raise PluginManagerError(
                "无法写入可选插件状态：%s" % type(exc).__name__,
                "state_write_failed", 500)

    # -- catalog -------------------------------------------------------
    def _build_entries(self, catalog):
        entries = {}
        if catalog is None:
            from .plugins import (optional_cli_plugin_catalog,
                                  optional_desktop_plugin_catalog)
            catalog = []
            catalog.extend(("desktop", plugin)
                           for plugin in optional_desktop_plugin_catalog())
            catalog.extend(("tool", plugin)
                           for plugin in optional_cli_plugin_catalog())
        for kind, plugin in catalog:
            pid = getattr(plugin, "id", "") or ""
            if not pid or pid in entries:
                continue
            entries[pid] = {"id": pid, "kind": kind, "plugin": plugin}
        return entries

    def _get(self, pid):
        entry = self._entries.get(pid)
        if entry is None:
            raise PluginManagerError("未知的可选插件：%s" % pid,
                                     "unknown_plugin", 404)
        return entry

    def _entry_state(self, pid):
        return self._state["plugins"].get(pid) or {}

    def _plugin_flags(self, entry):
        plugin = entry["plugin"]
        try:
            env_enabled = bool(plugin.enabled())
        except Exception:                       # noqa: BLE001 - optional plugin
            env_enabled = False
        try:
            available, reason = plugin.available()
        except Exception as exc:                # noqa: BLE001
            available, reason = False, "状态检测失败：%s" % type(exc).__name__
        return env_enabled, bool(available), str(reason or "")

    def describe(self, pid):
        entry = self._get(pid)
        plugin = entry["plugin"]
        entry_state = self._entry_state(pid)
        installed = bool(entry_state.get("installed"))
        enabled = bool(entry_state.get("enabled"))
        env_enabled, available, available_reason = self._plugin_flags(entry)
        active = bool(installed and enabled and env_enabled and available)
        if available_reason:
            reason = available_reason
        elif not env_enabled:
            reason = "已通过环境变量禁用"
        elif not installed:
            reason = "未安装"
        elif not enabled:
            reason = "已安装，未启用"
        else:
            reason = ""
        info = {
            "id": pid,
            "kind": entry["kind"],
            "name": getattr(plugin, "name", ""),
            "version": getattr(plugin, "version", ""),
            "description": getattr(plugin, "description", ""),
            "installed": installed,
            "enabled": enabled,
            "available": available,
            "active": active,
            "reason": reason,
            "platforms": _as_list(getattr(plugin, "platforms", ())),
            "unsupported_platforms": _as_list(
                getattr(plugin, "unsupported_platforms", ())),
            "platform_note": getattr(plugin, "platform_note", "") or "",
            "dependencies": _as_list(getattr(plugin, "dependencies", ())),
        }
        if entry["kind"] == "tool":
            info["usage"] = getattr(plugin, "usage", "")
        if entry["kind"] == "desktop":
            runtime = self._runtime
            if runtime is not None:
                try:
                    running = bool(runtime.is_running(pid))
                except Exception:               # noqa: BLE001
                    running = False
            else:
                running = False
            info["running"] = running
            if pid in self._runtime_errors:
                info["runtime_error"] = self._runtime_errors[pid]
        return info

    def overview(self):
        desktop = []
        tools = []
        for pid, entry in self._entries.items():
            info = self.describe(pid)
            (desktop if entry["kind"] == "desktop" else tools).append(info)
        return {"desktop": desktop, "tools": tools}

    def active_plugins(self, kind):
        plugins = []
        with self._lock:
            for pid, entry in self._entries.items():
                if entry["kind"] != kind:
                    continue
                state = self._entry_state(pid)
                if state.get("installed") and state.get("enabled"):
                    plugins.append(entry["plugin"])
        return plugins

    # -- actions -------------------------------------------------------
    def set_runtime(self, runtime):
        with self._lock:
            self._runtime = runtime

    def start_active_desktop(self):
        errors = []
        with self._lock:
            if self._runtime is None:
                return errors
            for pid, entry in self._entries.items():
                if entry["kind"] != "desktop":
                    continue
                state = self._entry_state(pid)
                if not (state.get("installed") and state.get("enabled")):
                    continue
                env_enabled, available, reason = self._plugin_flags(entry)
                if not env_enabled or not available:
                    errors.append((pid, reason or "不可用"))
                    continue
                try:
                    self._runtime.start(entry["plugin"])
                    self._runtime_errors.pop(pid, None)
                except Exception as exc:        # noqa: BLE001
                    message = "%s: %s" % (type(exc).__name__, exc)
                    self._runtime_errors[pid] = message
                    errors.append((pid, message))
        return errors

    def install(self, pid):
        with self._lock:
            entry = self._get(pid)
            _env_enabled, available, reason = self._plugin_flags(entry)
            if not available:
                raise PluginManagerError(
                    reason or "插件在当前平台不可用", "unavailable", 409)
            state = self._state["plugins"].get(pid)
            if state is None:
                state = {
                    "installed": True,
                    "enabled": False,
                    "version": getattr(entry["plugin"], "version", ""),
                    "installed_at": int(time.time()),
                }
                self._state["plugins"][pid] = state
            else:
                state["installed"] = True
            self._save()
            return self.describe(pid)

    def enable(self, pid):
        with self._lock:
            entry = self._get(pid)
            state = self._state["plugins"].get(pid)
            if not state or not state.get("installed"):
                raise PluginManagerError("请先安装插件", "not_installed", 409)
            env_enabled, available, reason = self._plugin_flags(entry)
            if not env_enabled:
                raise PluginManagerError(
                    reason or "插件已被环境变量禁用", "disabled_by_env", 409)
            if not available:
                raise PluginManagerError(
                    reason or "插件在当前平台不可用", "unavailable", 409)
            was_enabled = bool(state.get("enabled"))
            state["enabled"] = True
            self._save()
            if entry["kind"] == "desktop" and self._runtime is not None:
                already_running = False
                with contextlib.suppress(Exception):
                    already_running = bool(self._runtime.is_running(pid))
                if not already_running:
                    try:
                        self._runtime.start(entry["plugin"])
                    except Exception as exc:    # noqa: BLE001
                        state["enabled"] = was_enabled
                        self._save()
                        message = "%s: %s" % (type(exc).__name__, exc)
                        self._runtime_errors[pid] = message
                        raise PluginManagerError(
                            "启动插件失败：%s" % message,
                            "runtime_start_failed", 409)
                    self._runtime_errors.pop(pid, None)
            return self.describe(pid)

    def disable(self, pid):
        with self._lock:
            entry = self._get(pid)
            state = self._state["plugins"].get(pid)
            if state and state.get("installed"):
                if entry["kind"] == "desktop" and self._runtime is not None:
                    with contextlib.suppress(Exception):
                        self._runtime.stop(pid)
                state["enabled"] = False
                self._runtime_errors.pop(pid, None)
                self._save()
            return self.describe(pid)

    def uninstall(self, pid):
        with self._lock:
            entry = self._get(pid)
            state = self._state["plugins"].get(pid)
            if state and state.get("installed"):
                if entry["kind"] == "desktop" and self._runtime is not None:
                    with contextlib.suppress(Exception):
                        self._runtime.stop(pid)
                self._runtime_errors.pop(pid, None)
                self._state["plugins"].pop(pid, None)
                self._save()
            return self.describe(pid)

    def shutdown(self):
        with self._lock:
            if self._runtime is None:
                return
            for pid, entry in self._entries.items():
                if entry["kind"] == "desktop":
                    with contextlib.suppress(Exception):
                        self._runtime.stop(pid)
