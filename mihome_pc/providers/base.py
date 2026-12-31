"""Data-provider base interface (split out of web/server.py)."""
import json
import os
from ..domain import favorites as favorites_mod, plugin_text
from .support import _app_version, _data_dir, log_line, plugin_coverage

class Provider:
    """Interface the HTTP layer talks to."""

    demo = False

    def status(self):
        return {"logged_in": False, "demo": self.demo}

    def favorites(self):
        """Pinned device ids (persisted next to credentials)."""
        path = os.path.join(_data_dir(), "favorites.json")
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return {"dids": []}
        dids = data.get("dids") if isinstance(data, dict) else data
        return {"dids": [str(item) for item in (dids or [])]}

    def toggle_favorite(self, did):
        dids, pinned = favorites_mod.toggle(self.favorites()["dids"], did)
        path = os.path.join(_data_dir(), "favorites.json")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"dids": dids}, handle, ensure_ascii=False)
        except OSError as exc:
            log_line("save favorites failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        return {"ok": True, "pinned": pinned, "dids": dids}

    def _with_favorites(self, devices):
        """Mark which devices belong to the local common-device list."""
        pinned = self.favorites()["dids"]
        rank = {str(did): index for index, did in enumerate(pinned)}
        marked = []
        for device in devices:
            item = dict(device)
            did = str(item.get("did") or "")
            item["pinned"] = did in rank
            item["favorite_order"] = rank.get(did)
            marked.append(item)
        return marked

    def favorite_devices(self):
        """All pinned devices across every home, with their home label."""
        return []

    def quick_actions(self):
        """Per-device quick operation references; empty when unavailable."""
        return {"actions": {}}

    def devices(self):
        return []

    def refresh_states(self):
        """Batch-refresh all devices' property values; cloud-only optimisation."""
        return {}

    def devices_warning(self):
        """Warning when the device list may be incomplete (e.g. page cap)."""
        return ""

    def homes(self):
        """Homes of the account plus which one is selected locally."""
        return {"homes": [], "current": ""}

    def select_home(self, home_id):
        """Make ``home_id`` the locally selected home (no cloud switch call)."""
        return {"ok": False, "message": "\u4e0d\u652f\u6301\u5207\u6362\u5bb6\u5ead"}

    def create_home(self, name):
        return {"ok": False, "message": "\u4e0d\u652f\u6301\u65b0\u5efa\u5bb6\u5ead"}

    def delete_home(self, home_id):
        return {"ok": False, "message": "\u4e0d\u652f\u6301\u5220\u9664\u5bb6\u5ead"}

    def models(self):
        """Distinct device models in this account (empty for demo)."""
        return []

    def scenes(self):
        """Manual scenes of the current home (demo ships two fake ones)."""
        return {"home": {}, "scenes": [], "automations": [], "voice_count": 0}

    def refresh_scenes(self):
        """Scenes with the cache dropped (UI calls this after an edit)."""
        return self.scenes()

    def create_scene(self, name, did=None, kind="prop", siid=None, piid=None,
                     aiid=None, value=None, inputs=None, actions=None,
                     icon_url=None):
        """Create a manual scene (one or more actions)."""
        raise NotImplementedError

    def update_scene(self, scene_id, name=None, actions=None, icon_url=None):
        """Rename/re-arm an existing scene; ``{ok, message}``."""
        raise NotImplementedError

    def clone_automation(self, scene_id, name, actions=None):
        """Copy an automation (keeping its trigger) under a new name."""
        raise NotImplementedError

    def run_scene(self, scene_id):
        """Execute a manual scene; returns ``{ok, code, message}``."""
        raise NotImplementedError

    def set_scene_status(self, scene_id, enable):
        """Enable/disable an automation (timers live here)."""
        raise NotImplementedError

    def rename_device(self, did, name):
        """Rename a device; ``{ok, message}``."""
        raise NotImplementedError

    def move_scene(self, scene_id, direction):
        """Reorder a manual scene by one slot; ``{ok, message}``."""
        raise NotImplementedError

    def reorder_scenes(self, scene_ids):
        """Save a whole new scene order (drag & drop)."""
        raise NotImplementedError

    def scene_icons(self):
        """``[{id, url}]`` the scene editor offers."""
        return {"icons": []}

    def set_scene_icon(self, scene_id, icon_url):
        """Give a scene one of the catalogue icons."""
        raise NotImplementedError

    def rename_home(self, name, home_id=None):
        """Rename the current home; ``{ok, message}``."""
        raise NotImplementedError

    def add_room(self, name):
        """Create a room; returns ``{ok, room_id, message}``."""
        raise NotImplementedError

    def delete_room(self, room_id):
        """Delete a room (devices stay, they just lose the room)."""
        raise NotImplementedError

    def move_device(self, did, room_id):
        """Move one device into a room."""
        raise NotImplementedError

    def rename_room(self, room_id, name):
        """Rename one room; returns ``{ok, message}``."""
        raise NotImplementedError

    def device_info(self, did):
        """Facts about one device: ids, firmware, plugin text, last report."""
        raise NotImplementedError

    def messages(self):
        """Newest message per type; ``{"messages": [...], "unread": n}``."""
        return {"messages": [], "types": [], "unread": 0}

    def refresh_messages(self):
        return self.messages()

    def device_messages(self, did, limit=20):
        """Message history of one device; ``{messages, unread}``."""
        return {"messages": [], "types": [], "unread": 0}

    def members(self):
        """Home sharing members (read-only); ``{members, count}``."""
        return {"members": [], "count": 0}

    def unread_count(self):
        """Just the unread badge number (cheap enough to poll)."""
        return self.messages().get("unread", 0)

    def mark_messages_read(self):
        """Mark what is currently listed as read."""
        raise NotImplementedError

    def delete_message(self, msg_id):
        """Delete one message by id."""
        raise NotImplementedError

    def create_timer(self, did, hour, minute, name="", kind="prop",
                     siid=None, piid=None, aiid=None, value=None, inputs=None,
                     repeat="daily", days=None):
        """Create a new timer that runs one action on one device.

        ``repeat`` is ``daily`` / ``workday`` / ``holiday`` / ``weekly``; with
        ``weekly`` the ``days`` list (0 = Sunday) decides the cadence.
        """
        raise NotImplementedError

    def update_timer(self, scene_id, name=None, hour=None, minute=None):
        """Retime/rename a timer automation; returns ``{ok, scene_id, message}``."""
        raise NotImplementedError

    def delete_timer(self, scene_id):
        """Delete a timer automation."""
        raise NotImplementedError

    def meta(self):
        """Account / build facts for the UI's \u8d26\u53f7\u4e0e\u540c\u6b65 panel."""
        return {"demo": self.demo, "data_dir": _data_dir(),
                "plugins": plugin_coverage(),
                "provider": type(self).__name__,
                "credentials": os.path.isfile(
                    os.path.join(_data_dir(), "credentials.json")),
                "version": _app_version()}

    def rooms(self):
        """``{"home": name, "rooms": [{id, name, count}]}``."""
        return {"home": "", "rooms": []}

    def home_status(self):
        """Status popup payload; empty when unknown."""
        return {"total": 0, "groups": []}

    def wake_helper(self):
        """A speaker that can wake TVs, or ``None``."""
        return None

    def presence(self, did):
        """Is the device back on the network yet?

        Cloud ``isOnline`` lags behind reality by tens of seconds, so after a
        wake we check the LAN address directly: a TCP connect that is *refused*
        still proves the host is up and answering.
        """
        return {"reachable": None, "ip": "", "checked": False}

    def wake_tv(self, did):
        raise NotImplementedError

    def wake_lan(self, did):
        """Wake-on-LAN fallback: needs no speaker at all."""
        raise NotImplementedError

    def _plugin_texts(self, model_name):
        """Cached ``texts.json`` of a model's plugin (``{}`` when absent)."""
        if not model_name:
            return {}
        cache = getattr(self, "_texts_cache", None)
        if cache is None:
            cache = self._texts_cache = {}
        if model_name not in cache:
            cache[model_name] = plugin_text.load(
                model_name, os.path.join(_data_dir(), "plugins"))
        return cache[model_name]

    def state_seen(self, did):
        """``{"4.1": <unix seconds>}`` for values the device last reported.

        Offline devices still answer ``prop/get`` with the last value they
        pushed, tagged with ``updateTime``; the UI uses this to say how old it
        is instead of presenting a cached number as live.
        """
        return {}

    def view(self, did):
        raise KeyError(did)

    def set_property(self, did, siid, piid, value):
        raise NotImplementedError

    def availability(self, did):
        return None

    def run_action(self, did, siid, aiid, inputs=None):
        raise NotImplementedError
