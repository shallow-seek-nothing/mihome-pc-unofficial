"""Optional Linux tray plugin tests (no real GTK / display needed)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc.plugins import tray_linux as tray_mod  # noqa: E402
from mihome_pc.plugins.tray_linux import (  # noqa: E402
    LinuxTrayPlugin, TrayUnavailable, ensure_icon_theme, tray_supported,
)


class FakeWidget:
    def __init__(self, label=None, kind="item"):
        self.label = label
        self.kind = kind
        self.handlers = {}
        self.children = []

    def connect(self, signal, handler):
        self.handlers[signal] = handler

    def append(self, item):
        self.children.append(item)

    def show_all(self):
        self.shown = True

    def activate(self):
        self.handlers["activate"](self)


class FakeMenu(FakeWidget):
    def __init__(self):
        FakeWidget.__init__(self, kind="menu")


class FakeGtk:
    @staticmethod
    def init(argv=None):
        return None

    @staticmethod
    def Menu():
        return FakeMenu()

    @staticmethod
    def MenuItem(label=None):
        return FakeWidget(label)

    @staticmethod
    def SeparatorMenuItem():
        return FakeWidget(kind="separator")


class FakeLoop:
    instances = []

    def __init__(self):
        self.ran = False
        self.quit_called = False
        FakeLoop.instances.append(self)

    def run(self):
        self.ran = True

    def quit(self):
        self.quit_called = True


class FakeGLib:
    MainLoop = FakeLoop


class FakeIndicatorCategory:
    APPLICATION_STATUS = "application-status"


class FakeIndicatorStatus:
    ACTIVE = "active"


class FakeIndicatorModule:

    instances = []

    @classmethod
    def new(cls, ident, icon_name, category):
        return FakeIndicator(ident, icon_name, category)


class FakeIndicator:
    def __init__(self, ident, icon_name, category):
        self.ident = ident
        self.icon_name = icon_name
        self.category = category
        self.status = None
        self.menu = None
        self.title = ""
        self.theme_path = ""
        self.icon_full = None
        FakeIndicatorModule.instances.append(self)

    def set_icon_theme_path(self, path):
        self.theme_path = path

    def set_icon_full(self, name, desc):
        self.icon_full = (name, desc)

    def set_icon(self, name):
        self.icon_name = name

    def set_status(self, status):
        self.status = status

    def set_title(self, title):
        self.title = title

    def set_menu(self, menu):
        self.menu = menu


def _reset_fakes():
    FakeIndicatorModule.instances = []
    FakeLoop.instances = []


def _loader():
    _reset_fakes()
    # Real PyGObject exposes both enums at module level, not on Indicator.
    return (FakeGtk, FakeGLib, None, FakeIndicatorModule,
            FakeIndicatorCategory, FakeIndicatorStatus)


class TrayPluginTests(unittest.TestCase):
    def tearDown(self):
        _reset_fakes()

    def test_enabled_respects_platform_and_env(self):
        self.assertFalse(LinuxTrayPlugin(platform_name="win32", env={}).enabled())
        self.assertTrue(LinuxTrayPlugin(platform_name="linux", env={}).enabled())
        self.assertFalse(LinuxTrayPlugin(
            platform_name="linux", env={"MIHOME_PC_TRAY": "0"}).enabled())
        self.assertFalse(LinuxTrayPlugin(
            platform_name="linux", env={"MIHOME_PC_TRAY": "false"}).enabled())

    def test_supported_reports_clear_reason_off_platform(self):
        ok, reason = tray_supported("win32")
        self.assertFalse(ok)
        self.assertIn("Linux", reason)

    def test_supported_without_graphical_session(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in ("DISPLAY", "WAYLAND_DISPLAY", "MIHOME_PC_TRAY_FORCE"):
                os.environ.pop(key, None)
            ok, reason = tray_supported("linux")
            self.assertFalse(ok)
            self.assertIn("图形会话", reason)

    def test_icon_theme_is_copied(self):
        with tempfile.TemporaryDirectory() as directory:
            theme_root = ensure_icon_theme(directory)
            self.assertTrue(theme_root)
            icon = os.path.join(directory, "tray-icons", "hicolor", "256x256",
                                "apps", "mihome-pc.png")
            self.assertTrue(os.path.isfile(icon))
            self.assertGreater(os.path.getsize(icon), 0)

    def test_run_forever_builds_indicator_and_menu(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = LinuxTrayPlugin(platform_name="linux", loader=_loader, env={})
            url = "http://127.0.0.1:1234/"
            with mock.patch.object(tray_mod, "ensure_icon_theme",
                                   wraps=tray_mod.ensure_icon_theme), \
                 mock.patch("mihome_pc.web.launcher.open_ui") as open_ui, \
                 mock.patch("mihome_pc.web.launcher.open_path") as open_path:
                plugin.run_forever(url, directory)
                indicator = FakeIndicatorModule.instances[-1]
                self.assertEqual(indicator.ident, "mihome-pc")
                self.assertEqual(indicator.icon_name, "mihome-pc")
                self.assertEqual(indicator.status, "active")
                self.assertEqual(indicator.title, "PC 控制端")
                self.assertIs(indicator.menu, plugin._menu)
                self.assertTrue(os.path.isdir(os.path.join(
                    directory, "tray-icons")))
                labels = [getattr(item, "label", None) or item.kind
                          for item in plugin._menu.children]
                self.assertEqual(
                    labels,
                    ["打开 PC 控制端", "打开数据目录", "separator", "退出"])
                plugin._menu.children[0].activate()
                open_ui.assert_called_once_with(url)
                plugin._menu.children[1].activate()
                open_path.assert_called_once_with(directory)
                self.assertTrue(plugin._loop.ran)
                plugin._menu.children[3].activate()
                self.assertTrue(plugin._loop.quit_called)

    def test_disabled_raises_tray_unavailable(self):
        plugin = LinuxTrayPlugin(platform_name="linux", loader=_loader,
                                 env={"MIHOME_PC_TRAY": "0"})
        with tempfile.TemporaryDirectory() as directory, \
                self.assertRaises(TrayUnavailable):
            plugin.run_forever("http://127.0.0.1:1/", directory)

    def test_loader_failure_becomes_tray_unavailable(self):
        def broken_loader():
            raise ImportError("no gi")

        plugin = LinuxTrayPlugin(platform_name="linux", loader=broken_loader,
                                 env={})
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TrayUnavailable) as caught:
                plugin.run_forever("http://127.0.0.1:1/", directory)
            self.assertIn("ImportError", str(caught.exception))

    def test_non_linux_never_enabled(self):
        plugin = LinuxTrayPlugin(platform_name="darwin", loader=_loader, env={})
        self.assertFalse(plugin.enabled())

    def test_optional_plugin_not_in_http_manifest(self):
        from mihome_pc.plugins import (builtin_plugins,
                                       optional_desktop_plugin_catalog)
        builtin_ids = [plugin.id for plugin in builtin_plugins()]
        self.assertNotIn("tray", builtin_ids)
        optional_ids = [plugin.id
                        for plugin in optional_desktop_plugin_catalog()]
        self.assertIn("tray", optional_ids)

    def test_real_typelib_enums_smoke_if_available(self):
        try:
            from mihome_pc.plugins import tray_linux
            loaded = tray_linux._load_gi()
        except TrayUnavailable as exc:
            self.skipTest("real tray typelib unavailable: %s" % exc)
        except ImportError as exc:
            self.skipTest("gi unavailable: %s" % exc)
        _Gtk, _GLib, _GdkPixbuf, _Indicator, category, status = loaded
        self.assertTrue(hasattr(category, "APPLICATION_STATUS"))
        self.assertTrue(hasattr(status, "ACTIVE"))


if __name__ == "__main__":
    unittest.main()
