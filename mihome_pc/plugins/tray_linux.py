"""Optional Linux tray icon plugin (AppIndicator / StatusNotifierItem).

This is an optional *desktop* plugin, not an HTTP capability plugin: it
registers no routes and is not part of ``builtin_plugins()`` (the API manifest
is separate).  ``app.run`` starts it in a child process on Linux when the user
has installed and enabled it; enabling/disabling hot-starts/stops that child.

The core keeps its zero third-party Python dependency promise; this plugin
uses the system's PyGObject + Ayatana AppIndicator (or legacy AppIndicator)
libraries and silently falls back to the existing headless mode when they or
a graphical session are missing.  Set ``MIHOME_PC_TRAY=0`` to disable it on
purpose.

The tray thread is not used: GTK/GLib must run on the main thread, so the
blocking :meth:`LinuxTrayPlugin.run_forever` is called from ``app.run``.
"""
import contextlib
import argparse
import os
import signal
import shutil
import sys

__all__ = [
    "LinuxTrayPlugin", "TrayUnavailable", "tray_supported",
    "ensure_icon_theme", "ICON_NAME",
]

ICON_NAME = "mihome-pc"
APP_NAME = "PC 控制端"


class TrayUnavailable(RuntimeError):
    """The optional tray cannot start here; callers fall back to headless."""


def _is_linux(platform_name=None):
    return (platform_name or sys.platform).startswith("linux")


def _graphical_session():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                or os.environ.get("MIHOME_PC_TRAY_FORCE"))


def tray_supported(platform_name=None):
    """Return ``(available, reason)`` without raising."""
    if not _is_linux(platform_name):
        return False, "仅 Linux 桌面支持可选托盘插件"
    if not _graphical_session():
        return False, "未检测到图形会话（DISPLAY / WAYLAND_DISPLAY）"
    try:
        import gi  # noqa: F401
    except Exception:                           # noqa: BLE001
        return False, ("缺少 python3-gi（PyGObject）；Debian/Ubuntu 可安装 "
                       "python3-gi 与 gir1.2-ayatanaappindicator3-0.1")
    for namespace, version in (("Gtk", "3.0"), ("GdkPixbuf", "2.0")):
        try:
            gi.require_version(namespace, version)
        except Exception as exc:                # noqa: BLE001
            return False, "系统缺少 %s %s（%s）" % (
                namespace, version, type(exc).__name__)
    indicator_ok = False
    for namespace in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(namespace, "0.1")
            __import__("gi.repository." + namespace)
            indicator_ok = True
            break
        except Exception:                       # noqa: BLE001
            continue
    if not indicator_ok:
        return False, ("缺少 AyatanaAppIndicator / AppIndicator 托盘库；"
                       "Debian/Ubuntu 可安装 gir1.2-ayatanaappindicator3-0.1")
    return True, ""


def ensure_icon_theme(data_dir, asset_dir=None):
    """Copy the app icon into a tiny hicolor theme for AppIndicator.

    Returns the theme root directory, or ``""`` when no source icon exists.
    """
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    asset_dir = asset_dir or os.path.join(here, "assets", "icons")
    theme_root = os.path.join(data_dir, "tray-icons")
    target_dir = os.path.join(theme_root, "hicolor", "256x256", "apps")
    target = os.path.join(target_dir, ICON_NAME + ".png")
    for name in ("mihome-256.png", "mihome-128.png", "mihome-48.png"):
        source = os.path.join(asset_dir, name)
        if os.path.isfile(source):
            if not os.path.isdir(target_dir):
                os.makedirs(target_dir)
            shutil.copyfile(source, target)
            with contextlib.suppress(OSError):
                os.chmod(target, 0o644)
            return theme_root
    return ""


def _load_gi():
    """Import Gtk + AppIndicator; raises TrayUnavailable with the reason."""
    available, reason = tray_supported("linux")
    if not available:
        raise TrayUnavailable(reason)
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib, Gtk
    indicator_class = None
    indicator_category = None
    indicator_status = None
    last_error = ""
    for namespace in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(namespace, "0.1")
            module = __import__(
                "gi.repository." + namespace, fromlist=["Indicator"])
            indicator_class = module.Indicator
            # PyGObject exposes these enums at module level, not on the
            # Indicator class.  Keep both explicit so a fake/real mismatch
            # cannot hide on a Windows test machine.
            indicator_category = module.IndicatorCategory
            indicator_status = module.IndicatorStatus
            break
        except Exception as exc:                # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
    if indicator_class is None:
        raise TrayUnavailable(last_error or "缺少 AppIndicator 托盘库")
    return (Gtk, GLib, GdkPixbuf, indicator_class,
            indicator_category, indicator_status)


class LinuxTrayPlugin:
    """Optional Linux desktop tray; all GTK work runs on the main thread."""

    id = "tray"
    name = "系统托盘（Linux，可选）"
    version = "1.0.0"
    description = ("通过 AppIndicator / StatusNotifierItem 提供托盘菜单；"
                   "依赖系统 PyGObject 与 Ayatana AppIndicator，缺失时自动回退。")
    platforms = ("Linux desktop (X11/Wayland)",)
    unsupported_platforms = ("Windows", "macOS")
    dependencies = ("PyGObject (Gtk 3)",
                    "AyatanaAppIndicator3 or AppIndicator3")
    platform_note = ("系统要求：Linux 桌面（X11/Wayland）；依赖 PyGObject 与 "
                     "AppIndicator，缺失时回退无界面。")

    def __init__(self, platform_name=None, loader=None, env=None):
        self.platform_name = platform_name
        self._loader = loader
        self._env = os.environ if env is None else env
        self._indicator = None
        self._menu = None
        self._loop = None

    def enabled(self):
        if not _is_linux(self.platform_name):
            return False
        flag = str(self._env.get("MIHOME_PC_TRAY", "")).strip().lower()
        return flag not in ("0", "off", "false", "no", "disabled")

    def available(self):
        if not self.enabled():
            if _is_linux(self.platform_name):
                return False, "已通过 MIHOME_PC_TRAY 禁用"
            return False, "仅 Linux 桌面支持可选托盘插件"
        ok, reason = tray_supported(self.platform_name)
        return ok, ("" if ok else reason)

    def _build_menu(self, Gtk, url, data_dir):
        from ..web import launcher

        menu = Gtk.Menu()
        open_item = Gtk.MenuItem(label="打开 PC 控制端")
        open_item.connect("activate", lambda *_args: launcher.open_ui(url))
        menu.append(open_item)
        folder_item = Gtk.MenuItem(label="打开数据目录")
        folder_item.connect("activate",
                            lambda *_args: launcher.open_path(data_dir))
        menu.append(folder_item)
        if hasattr(Gtk, "SeparatorMenuItem"):
            menu.append(Gtk.SeparatorMenuItem())
        quit_item = Gtk.MenuItem(label="退出")
        quit_item.connect("activate", self._quit)
        menu.append(quit_item)
        return menu

    def _quit(self, *_args):
        loop = self._loop
        quit_method = getattr(loop, "quit", None)
        if quit_method is not None:
            quit_method()

    def run_forever(self, url, data_dir):
        """Show the tray and block until the user picks exit.

        Raises :class:`TrayUnavailable` before entering the loop when the
        optional dependencies or graphical session are missing, so the caller
        can fall back to headless mode.
        """
        if not self.enabled():
            raise TrayUnavailable("可选托盘插件已禁用（MIHOME_PC_TRAY=0）"
                                  if _is_linux(self.platform_name)
                                  else "仅 Linux 桌面支持可选托盘插件")
        loader = self._loader
        if loader is None:
            loader = _load_gi
        try:
            (Gtk, GLib, GdkPixbuf, Indicator,
             IndicatorCategory, IndicatorStatus) = loader()
        except TrayUnavailable:
            raise
        except Exception as exc:                # noqa: BLE001
            raise TrayUnavailable("加载托盘库失败（%s）"
                                  % type(exc).__name__)
        init_method = getattr(Gtk, "init", None)
        if init_method is not None:
            with contextlib.suppress(Exception):
                init_method([])
        try:
            theme_path = ensure_icon_theme(data_dir)
            indicator = Indicator.new(
                ICON_NAME, ICON_NAME,
                IndicatorCategory.APPLICATION_STATUS)
            if theme_path and hasattr(indicator, "set_icon_theme_path"):
                indicator.set_icon_theme_path(theme_path)
            if hasattr(indicator, "set_icon_full"):
                indicator.set_icon_full(ICON_NAME, APP_NAME)
            elif hasattr(indicator, "set_icon"):
                indicator.set_icon(ICON_NAME)
            indicator.set_status(IndicatorStatus.ACTIVE)
            with contextlib.suppress(Exception):
                indicator.set_title(APP_NAME)
            menu = self._build_menu(Gtk, url, data_dir)
            indicator.set_menu(menu)
            if hasattr(menu, "show_all"):
                menu.show_all()
            self._indicator = indicator
            self._menu = menu
            loop = GLib.MainLoop()
            self._loop = loop
            loop.run()
        except TrayUnavailable:
            raise
        except Exception as exc:                # noqa: BLE001
            raise TrayUnavailable("托盘初始化失败（%s: %s）"
                                  % (type(exc).__name__, exc))


def main(argv=None):
    """Child-process entry used by the optional-plugin hot-start runtime."""
    parser = argparse.ArgumentParser(prog="mihome_pc.plugins.tray_linux")
    parser.add_argument("--url", required=True)
    parser.add_argument("--data-dir", required=True)
    args = parser.parse_args(argv)
    plugin = LinuxTrayPlugin()
    try:
        plugin.run_forever(url=args.url, data_dir=args.data_dir)
    except TrayUnavailable as exc:
        sys.stderr.write("optional tray unavailable: %s\n" % exc)
        return 1
    except KeyboardInterrupt:
        return 0
    # The tray loop only ends when the user picks "退出" (or the parent
    # terminates this child on hot-disable).  In the normal quit case, stop
    # the parent app as well so its lock/server are released cleanly.
    try:
        from .. import lockfile
        info = lockfile.read(args.data_dir)
        pid = int(info.get("pid") or 0)
        if pid and pid != os.getpid():
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError, TypeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
