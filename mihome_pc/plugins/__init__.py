"""Built-in capability plugins shipped with the desktop client."""

from .account import AccountPlugin
from .core import CorePlugin
from .devices import DevicesPlugin
from .favorites import FavoritesPlugin
from .homes import HomesPlugin
from .messages import MessagesPlugin
from .scenes import ScenesPlugin
from .timers import TimersPlugin
from .updater import UpdatePlugin


def builtin_plugins():
    """Fresh plugin instances, registration order is also default order."""
    return (
        CorePlugin(),
        AccountPlugin(),
        DevicesPlugin(),
        FavoritesPlugin(),
        HomesPlugin(),
        ScenesPlugin(),
        TimersPlugin(),
        MessagesPlugin(),
        UpdatePlugin(),
    )


def optional_desktop_plugin_catalog():
    """All optional non-HTTP desktop plugins (installed state is separate).

    They are deliberately not part of the HTTP capability manifest, so the
    zero-dependency core and ``mihome-pc serve`` stay unchanged when the
    optional system libraries are missing.
    """
    from .tray_linux import LinuxTrayPlugin
    return (LinuxTrayPlugin(),)


def optional_desktop_plugins():
    """Only installed+enabled optional desktop plugins."""
    from ..plugin_manager import PluginManager
    return tuple(PluginManager().active_plugins("desktop"))


def optional_cli_plugin_catalog():
    """All optional CLI plugin candidates (active state is separate).

    Each plugin is loaded independently: a missing/broken optional plugin (or
    one whose optional dependency is unavailable) must not hide the others.
    """
    plugins = []
    import importlib
    for module_name, class_name in (
            ("agent_cli", "AgentCliPlugin"),
            ("bluetooth_cli", "BluetoothCliPlugin")):
        try:
            module = importlib.import_module("." + module_name, __name__)
            plugins.append(getattr(module, class_name)())
        except Exception:                   # noqa: BLE001 - optional boundary
            continue
    return tuple(plugins)


def optional_cli_plugins():
    """Only installed+enabled optional CLI plugins for parser registration."""
    from ..plugin_manager import PluginManager
    return tuple(PluginManager().active_plugins("tool"))


__all__ = ["builtin_plugins", "AccountPlugin", "CorePlugin", "DevicesPlugin",
           "FavoritesPlugin", "HomesPlugin", "MessagesPlugin", "ScenesPlugin",
           "TimersPlugin", "UpdatePlugin", "optional_desktop_plugins",
           "optional_cli_plugins", "optional_desktop_plugin_catalog",
           "optional_cli_plugin_catalog"]
