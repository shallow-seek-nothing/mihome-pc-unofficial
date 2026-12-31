"""Desktop entry point: local server + tray icon + single instance.

``python -m mihome_pc app`` is what the packaged launchers call.  It differs
from ``serve`` in three ways that only matter on a desktop:

* the window/tray icon owns the process lifetime (right-click -> \u9000\u51fa),
* a second launch re-uses the running instance instead of binding a new port
  (two servers on one port silently split requests -- that happened during
  development and cost an hour),
* the data directory gets ``app.lock`` with the URL so both of the above work.
"""
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from . import lockfile, logs

__all__ = ["run", "read_lock", "running_instance", "stop"]

LOCK_NAME = lockfile.LOCK_NAME


def _say(text):
    """print() that survives ``pythonw`` (where ``sys.stdout`` is None)."""
    with contextlib.suppress(Exception):
        print(text)


def _data_dir():
    from .cli import data_dir
    return data_dir()


def _lock_path():
    return lockfile.lock_path(_data_dir())


def read_lock():
    """``{"pid": int, "url": str}`` from a previous run, or ``{}``."""
    return lockfile.read(_data_dir())


def _write_lock(url):
    return lockfile.write(url, _data_dir())


def _drop_lock(force=False):
    return lockfile.drop(_data_dir(), own=not force)


def responds(url, timeout=0.6):
    """True when ``url`` hosts a live instance of this app."""
    if not url:
        return False
    try:
        probe = url.rstrip("/") + "/api/status"
        with urllib.request.urlopen(probe, timeout=timeout) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def running_instance():
    """URL of an already-running instance, or ``""``."""
    info = read_lock()
    url = info.get("url") or ""
    return url if responds(url) else ""


def stop(wait_seconds=5.0):
    """Stop the running instance recorded in ``app.lock``.

    Exists because Linux has no tray (see README): without it the only way out
    of ``serve``/``app`` was Ctrl+C in the owning terminal, and a detached
    process had no exit at all.  Returns a process exit code.
    """
    info = read_lock()
    pid = info.get("pid")
    url = info.get("url") or ""
    log = logs.get("app")
    if not pid:
        log.info("stop: no app.lock")
        _say("\u6ca1\u6709\u53d1\u73b0\u8fd0\u884c\u4e2d\u7684\u5b9e\u4f8b"
             "\uff08%s \u4e0d\u5b58\u5728\uff09" % _lock_path())
        _say("\u63d0\u793a\uff1a\u542f\u52a8\u65f6\u4f1a\u5199\u5165 app.lock\uff1b"
             "\u82e5\u662f\u624b\u52a8 kill \u6389\u7684\uff0c\u5148\u628a\u5b83\u5220\u6389")
        return 1
    if not responds(url):
        _drop_lock(force=True)
        log.info("stop: stale lock pid=%s url=%s, cleaned", pid, url)
        _say("app.lock \u5df2\u8fc7\u671f\uff08PID %s \u4e0d\u5728\u54cd\u5e94\uff09"
             "\uff0c\u5df2\u6e05\u7406" % pid)
        return 0
    try:
        os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError) as exc:
        log.error("stop: cannot signal pid=%s: %s", pid, exc)
        _say("\u7ed3\u675f\u8fdb\u7a0b %s \u5931\u8d25\uff1a%s" % (pid, exc))
        return 1
    log.info("stop: signalled pid=%s url=%s", pid, url)
    deadline = time.time() + max(0.5, wait_seconds)
    while time.time() < deadline and responds(url):
        time.sleep(0.2)
    still_up = responds(url)
    _drop_lock(force=True)
    if still_up:
        _say("\u8fdb\u7a0b %s \u4ecd\u5728\u54cd\u5e94\uff1a"
             "\u5b83\u53ef\u80fd\u4e0d\u662f\u672c\u7a0b\u5e8f"
             "\uff0c\u8bf7\u624b\u52a8\u5904\u7406" % pid)
        return 1
    _say("\u5df2\u505c\u6b62\uff08PID %s\uff0c%s\uff09" % (pid, url))
    return 0


def _tray_ready_file():
    """Marker the tray shim writes once the icon is registered (diagnostics)."""
    return os.path.join(_data_dir(), "logs", "tray.ready")


def _icon_path():
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("mihome.ico", "favicon.ico"):
        path = os.path.join(here, "assets", name)
        if os.path.isfile(path):
            return path
    static = os.path.join(here, "static", "favicon.png")
    return static if os.path.isfile(static) else ""


def run(port=0, open_browser=True, use_tray=None):
    """Start the desktop app; returns a process exit code."""
    from .web import server as web_server
    from .web import launcher
    from . import tray as tray_mod
    from . import logs

    logs.setup()
    logs.install_excepthook()
    log = logs.get("app")
    existing = running_instance()
    if existing:
        _say("\u5df2\u7ecf\u5728\u8fd0\u884c: %s" % existing)
        log.info("second instance reuses %s", existing)
        if open_browser:
            launcher.open_ui(existing)
        return 0

    server = web_server.create_server(provider=None, port=port)
    # create_server(provider=None) follows credentials.json, so a QR login
    # takes effect without restarting the process.
    provider = server.RequestHandlerClass.provider_state["provider"]
    if not provider.demo:
        web_server.sync_plugins_in_background(provider)
    host, bound = server.server_address[0], server.server_address[1]
    url = "http://%s:%d/" % (host, bound)
    _write_lock(url)
    log.info("started %s provider=%s pid=%d log=%s", url,
             "demo" if provider.demo else "cloud", os.getpid(), logs.log_path())

    thread = threading.Thread(target=server.serve_forever, name="http-server")
    thread.daemon = True
    thread.start()

    _say("mihome-pc \u5df2\u542f\u52a8: %s" % url)
    if sys.platform.startswith("win"):
        _say("\u6258\u76d8\u56fe\u6807\uff1a\u5de6\u952e\u6253\u5f00\u754c\u9762\uff0c"
             "\u53f3\u952e\u9000\u51fa")
    if open_browser:
        launcher.open_ui(url)

    if use_tray is None:
        use_tray = tray_mod.available()
    if not use_tray:
        stop_event = threading.Event()
        tray_runtime = None
        if sys.platform.startswith("linux"):
            with contextlib.suppress(ValueError, OSError):
                _install_stop_handlers(stop_event, log)
            tray_runtime = _TrayRuntime(url, _data_dir(), log)
            server.plugin_manager.set_runtime(tray_runtime)
            for pid, message in server.plugin_manager.start_active_desktop():
                log.warning("optional desktop plugin %s not started: %s",
                            pid, message)
            desktop = server.plugin_manager.overview()["desktop"]
            running = any(item.get("running") for item in desktop)
            enabled_desktop = [item for item in desktop
                               if item.get("installed") and item.get("enabled")]
            if running:
                log.info("tray=optional plugin=tray")
            elif enabled_desktop:
                reasons = "; ".join(
                    "%s: %s" % (item.get("id"),
                                item.get("runtime_error")
                                or item.get("reason") or "未运行")
                    for item in enabled_desktop)
                log.info("tray=no (optional plugin enabled but not running: %s)",
                         reasons)
            elif any(item.get("installed") for item in desktop):
                log.info("tray=no (optional plugin installed but disabled)")
            else:
                log.info("tray=no (optional plugin not installed/enabled)")
        else:
            log.info("tray=no (headless)")
        _say("没有可用的内置托盘；界面仍在 %s" % url)
        if tray_runtime is not None:
            desktop = server.plugin_manager.overview()["desktop"]
            if any(item.get("running") for item in desktop):
                _say("可选托盘插件运行中（可在「扩展与更新」停用）")
            elif any(item.get("installed") and item.get("enabled")
                     for item in desktop):
                _say("可选托盘插件已启用但当前无法运行（见日志）")
            elif any(item.get("installed") for item in desktop):
                _say("可选托盘插件已安装但未启用；可在「扩展与更新」启用")
            else:
                _say("可在「扩展与更新」安装并启用可选托盘插件（支持热启动）")
        _run_headless(url, stop_event=stop_event)
        if tray_runtime is not None:
            tray_runtime.shutdown()
        server.shutdown()
        server.server_close()
        _drop_lock()
        log.info("stopped (headless/optional desktop plugin)")
        return 0
    log.info("tray=yes")

    from . import VERSION, tray_ps
    try:
        # PowerShell 那条先试：本机实测 ctypes 的 Shell_NotifyIcon 会间歇性
        # 返回 ERROR_ACCESS_DENIED（同一台机器，换个启动方式就正常），而
        # .NET 的 NotifyIcon 稳定可用。ctypes 版本保留给没有 PowerShell 的环境。
        if tray_ps.available():
            _run_powershell_tray(url, VERSION)
        elif tray_mod.probe(_icon_path()):
            tray_mod.Tray(
                title="PC \u63a7\u5236\u7aef", icon_path=_icon_path(), url=url,
                version=VERSION, open_url=launcher.open_ui,
                open_folder=lambda: launcher.open_path(_data_dir())).run()
        else:
            _run_headless(url)
    finally:
        server.shutdown()
        server.server_close()
        _drop_lock()
        logs.get("app").info("stopped")
    return 0


def _install_stop_handlers(stop_event, log):
    def handler(signum, _frame):
        log.info("signal %s -> stop", signum)
        stop_event.set()
    for signum in (getattr(signal, "SIGINT", None),
                   getattr(signal, "SIGTERM", None),
                   getattr(signal, "SIGHUP", None)):
        if signum is not None:
            signal.signal(signum, handler)


class _TrayRuntime:
    """Hot-start/stop the optional Linux tray in a child process.

    GTK/GLib should own its main loop, so running the tray as a child means the
    web server never blocks and enabling/disabling the plugin needs no restart.
    """

    def __init__(self, url, data_dir, log=None, popen=None):
        self._url = url
        self._data_dir = data_dir
        self._log = log
        self._popen = popen
        self._process = None
        self._lock = threading.Lock()

    def start(self, plugin):
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            env = os.environ.copy()
            env["MIHOME_PC_HOME"] = self._data_dir
            package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            parts = [part for part in (env.get("PYTHONPATH") or "").split(os.pathsep)
                     if part]
            if package_root not in parts:
                parts.insert(0, package_root)
            env["PYTHONPATH"] = os.pathsep.join(parts)
            cmd = [sys.executable, "-m", "mihome_pc.plugins.tray_linux",
                   "--url", self._url, "--data-dir", self._data_dir]
            try:
                proc = (self._popen or subprocess.Popen)(
                    cmd, env=env, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=(os.name != "nt"))
            except OSError as exc:
                raise RuntimeError("无法启动托盘子进程：%s" % exc)
            try:
                code = proc.wait(timeout=0.8)
            except subprocess.TimeoutExpired:
                self._process = proc
                if self._log is not None:
                    self._log.info("optional tray hot-started pid=%s",
                                   getattr(proc, "pid", "?"))
                return
            self._process = proc
            raise RuntimeError("托盘子进程提前退出（退出码 %s）" % code)

    def stop(self, plugin_id=None):
        with self._lock:
            proc = self._process
            self._process = None
            if proc is None or proc.poll() is not None:
                return
            with contextlib.suppress(Exception):
                proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(Exception):
                    proc.kill()
                with contextlib.suppress(Exception):
                    proc.wait(timeout=2.0)
            if self._log is not None:
                self._log.info("optional tray stopped")

    def is_running(self, plugin_id=None):
        proc = self._process
        return bool(proc is not None and proc.poll() is None)

    def shutdown(self):
        self.stop()


def _run_headless(url, stop_event=None):
    """No tray available (Linux, or a locked-down Windows session)."""
    _say("\u6ca1\u6709\u6258\u76d8\u65b9\u6848\uff0c\u754c\u9762\u4ecd\u5728 %s" % url)
    _say("\u5173\u95ed\u7a97\u53e3\u6216 Ctrl+C \u9000\u51fa")
    if stop_event is not None:
        while not stop_event.wait(0.5):
            pass
        return
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def _run_powershell_tray(url, version):
    """Fallback used when ctypes cannot register a tray icon (see tray_ps)."""
    from . import tray_ps
    ready = _tray_ready_file()
    with contextlib.suppress(OSError):
        os.remove(ready)               # 上一次被强杀时留下的旧标记
    folder = os.path.dirname(ready)
    if folder and not os.path.isdir(folder):
        with contextlib.suppress(OSError):
            os.makedirs(folder)
    if not tray_ps.available():
        _run_headless(url)
        return
    tray_ps.run(url=url, app_pid=os.getpid(), icon=_icon_path(),
                title="\u7c73\u5bb6 PC", folder=_data_dir(),
                ready_file=ready)
