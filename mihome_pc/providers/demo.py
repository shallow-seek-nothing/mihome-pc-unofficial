"""Demo data provider built from bundled MIoT spec fixtures."""
import json
import os
import time
from ..domain import availability, message as message_mod, model, scene as scene_mod
from ..xiaomi import spec as spec_mod
from .support import FIXTURE_DIR
from .base import Provider

class DemoProvider(Provider):
    """Serves synthetic devices built from the bundled spec fixtures."""

    demo = True

    # (did, model, display name, fixture file, online)
    DEMO_DEVICES = [
        ("demo-airconditioner", "xiaomi.aircondition.ma1", "\u5ba2\u5385\u7a7a\u8c03",
         "airconditioner_ma1.json", True),
        ("demo-dishwasher", "xiaomi.dishwasher.s2", "\u53a8\u623f\u6d17\u7897\u673a",
         "dishwasher_s2.json", True),
        ("demo-washer", "minij.washer.v5", "\u6d17\u8863\u673a",
         "washer_v5.json", True),
        ("demo-fryer", "careli.fryer.maf04", "\u7a7a\u6c14\u70b8\u9505",
         "fryer_maf04.json", False),
        ("demo-healthpot", "xiaomi.health_pot.p1v2", "\u517b\u751f\u58f6",
         "health_pot_p1v2.json", True),
        # 电视是唯一「只有遥控面板」的设备：所有属性都归遥控面板，
        # 没有通用控件。它能演示音量/静音/输入源的当前值。
        ("demo-tv", "xiaomi.tv.fsv1", "\u7535\u89c6",
         "television_fsv1.json", True),
    ]

    def __init__(self):
        self._views = {}
        self._states = {}
        self._availability = {}
        self._room_of = {}          # filled by rooms(); devices() reads it
        self._load()
        # ``MIHOME_PC_DEMO_EMPTY=1`` starts with nothing: the cheapest way to
        # look at the empty states (fresh account before adding a device).
        flag = str(os.environ.get("MIHOME_PC_DEMO_EMPTY", ""))
        self.empty = flag not in ("", "0", "false", "False")
        if self.empty:
            self._views = {}
            self._states = {}

    def _load(self):
        for did, model_name, name, fixture, online in self.DEMO_DEVICES:
            path = os.path.join(FIXTURE_DIR, fixture)
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as handle:
                parsed = spec_mod.parse_spec(json.load(handle))
            i18n_path = path[:-len(".json")] + ".i18n.json"
            if os.path.exists(i18n_path):
                with open(i18n_path, encoding="utf-8") as handle:
                    spec_mod.apply_i18n(parsed, json.load(handle).get("data") or {})
            self._views[did] = model.DeviceView(
                did=did, model=model_name, name=name, online=online, spec=parsed,
                catalog=model.load_catalog_entry(model_name),
                layout=model.load_card_layout(model_name),
                texts=self._plugin_texts(model_name))
            # seed state with plausible values from the spec
            state = {}
            for prop in parsed.readable_properties():
                if prop.value_list:
                    state[(prop.siid, prop.piid)] = prop.value_list[0].value
                elif prop.format == "bool":
                    state[(prop.siid, prop.piid)] = False
                elif prop.value_range:
                    state[(prop.siid, prop.piid)] = prop.value_range[0]
            self._states[did] = state

        # a hand-written blocker so the demo shows disabled controls
        self._availability["demo-dishwasher"] = availability.Availability(
            "xiaomi.dishwasher.s2",
            [availability.Blocker({"2.2": [6]}, ["2.4"],
                                  reason="\u5173\u673a\u72b6\u6001\u4e0b\u4e0d\u53ef\u8bbe\u7f6e\u6a21\u5f0f",
                                  source="manual")])
        # start the dishwasher in the "off" state to make the rule visible
        if "demo-dishwasher" in self._states:
            self._states["demo-dishwasher"][(2, 2)] = 6
        # a TV that looks alive: volume 12%, unmuted, input = TV
        if "demo-tv" in self._states:
            self._states["demo-tv"].update({(4, 1): 12, (4, 2): False, (2, 1): 1})

    DEMO_MESSAGES = [
        (9001, 6, "\u6d17\u6da4\u5b8c\u6210", "\u6d17\u8863\u673a", "demo-washer", 1),
        (9002, 13, "\u89c2\u5f71\u6a21\u5f0f\u6267\u884c\u5931\u8d25", "", "", 0),
    ]

    def scene_icons(self):
        return {"icons": [{"id": 1, "url": "https://example.invalid/a.png"},
                           {"id": 2, "url": "https://example.invalid/b.png"}]}

    def reorder_scenes(self, scene_ids):
        return {"ok": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u8c03\u6574\u987a\u5e8f"}

    def set_scene_icon(self, scene_id, icon_url):
        return {"ok": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6362\u56fe\u6807"}

    def move_scene(self, scene_id, direction):
        return {"ok": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u8c03\u6574\u987a\u5e8f"}

    def rename_device(self, did, name):
        if did not in self._views:
            return {"ok": False,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u8bbe\u5907\u4e0d\u5b58\u5728"}
        if not (name or "").strip():
            return {"ok": False,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u540d\u5b57\u4e0d\u80fd\u4e3a\u7a7a"}
        return {"ok": True, "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6539\u540d"}

    def rename_home(self, name, home_id=None):
        if not (name or "").strip():
            return {"ok": False,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u540d\u5b57\u4e0d\u80fd\u4e3a\u7a7a"}
        return {"ok": True, "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6539\u540d"}

    def homes(self):
        rooms = self.rooms()
        return {
            "homes": [{
                "id": "demo-home", "name": "\u6f14\u793a\u5bb6\u5ead",
                "device_count": len(self.devices()),
                "room_count": len(rooms.get("rooms") or []),
                "is_owner": True, "can_rename": False, "can_delete": False,
                "current": True,
            }],
            "current": "demo-home", "demo": True,
        }

    def select_home(self, home_id):
        return {"ok": True, "home_id": "demo-home", "message": ""}

    def add_room(self, name):
        if not (name or "").strip():
            return {"ok": False, "message": "\u623f\u95f4\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        return {"ok": True, "room_id": "demo-room-new",
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u521b\u5efa"}

    def delete_room(self, room_id):
        return {"ok": True, "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u5220\u9664"}

    def move_device(self, did, room_id):
        if did not in self._views:
            return {"ok": False,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u8bbe\u5907\u4e0d\u5b58\u5728"}
        return {"ok": True, "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u79fb\u52a8"}

    def rename_room(self, room_id, name):
        if not (name or "").strip():
            return {"ok": False, "message": "\u623f\u95f4\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        return {"ok": True, "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u91cd\u547d\u540d"}

    def mark_messages_read(self):
        for index, item in enumerate(self.DEMO_MESSAGES):
            msg_id, kind, title, device, did, _ = item
            self.DEMO_MESSAGES[index] = (msg_id, kind, title, device, did, 0)
        return {"ok": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6807\u4e3a\u5df2\u8bfb"}

    def delete_message(self, msg_id):
        before = len(self.DEMO_MESSAGES)
        self.DEMO_MESSAGES = [item for item in self.DEMO_MESSAGES
                              if str(item[0]) != str(msg_id).replace("demo-", "")]
        return {"ok": len(self.DEMO_MESSAGES) < before,
                "message": "\u6f14\u793a\u6a21\u5f0f"}

    def device_info(self, did):
        view = self._views.get(did)
        if view is None:
            raise KeyError(did)
        state = self._state_dict(did)
        rooms = getattr(self, "_room_of", {})
        return {"did": did, "name": view.name, "room": rooms.get(did, ""),
                "model": view.model, "urn": view.spec.urn if view.spec else "",
                "online": view.online, "localip": "",
                "mac": "AA:BB:CC:DD:EE:FF", "token": "demo12\u2026(24 hex)",
                "home": "\u6f14\u793a\u5bb6\u5ead",
                "info": {"manufacturer": "demo", "model": view.model,
                         "serial-number": "demo-sn",
                         "firmware-revision": "1.0.0"},
                "plugin": {"texts": 0},
                "last_report": int(time.time()) if state else 0,
                "presence": {"reachable": None, "ip": "", "checked": False}}

    def messages(self):
        if self.empty:
            return {"messages": [], "types": [], "unread": 0}
        now = int(time.time())
        # 走和云端一样的 normalise，避免两边字段不一致（types 就是这样漏掉的）
        rows = [{"msg_id": msg_id, "type": kind, "title": title,
                 "content": "", "did": did,
                 "ctime": now - msg_id % 3600, "is_new": is_new}
                for msg_id, kind, title, _device, did, is_new in self.DEMO_MESSAGES]
        names = {did: device for _msg, _kind, _title, device, did, _new
                 in self.DEMO_MESSAGES if did}
        home_of = {did: {"id": "demo-home", "name": "\u6f14\u793a\u5bb6\u5ead",
                         "owner_uid": 0} for did in self._views}
        return message_mod.normalise({"messages": rows}, names, home_of=home_of)

    DEMO_SCENES = [
        ("demo-scene-movie", "\u89c2\u5f71\u6a21\u5f0f", "lighting",
         ["\u5ba2\u5385\u7a7a\u8c03", "\u706f\u6ce1", "\u7535\u89c6"]),
        ("demo-scene-sleep", "\u7761\u7720\u6a21\u5f0f", "lighting",
         ["\u5ba2\u5385\u7a7a\u8c03", "\u706f\u6ce1"]),
    ]

    def scenes(self):
        if self.empty:
            return {"home": {"name": "\u6f14\u793a\u5bb6\u5ead"},
                    "scenes": [], "automations": [], "voice_count": 0}
        scenes = []
        for scene_id, name, category, devices in self.DEMO_SCENES:
            scenes.append({
                "id": scene_id, "name": name, "enabled": True,
                "category": category,
                "category_label": scene_mod.category_label(category),
                "icon": "", "updated": int(time.time()),
                "actions": [{"device": device, "did": "demo-" + str(index),
                              "model": "", "command": "set_properties",
                              "delay": 0}
                             for index, device in enumerate(devices)],
                "devices": list(devices),
            })
        return {"home": {"id": "demo-home", "name": "\u6f14\u793a\u5bb6\u5ead"},
                "scenes": scenes, "automations": [], "voice_count": 0}

    def run_scene(self, scene_id):
        known = {item[0] for item in self.DEMO_SCENES}
        if scene_id not in known:
            return {"ok": False, "code": -1,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        return {"ok": True, "code": 0,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6a21\u62df\u6267\u884c"}

    def set_scene_status(self, scene_id, enable):
        known = {item[0] for item in self.DEMO_SCENES}
        if scene_id not in known:
            return {"ok": False, "code": -1,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        return {"ok": True, "code": 0,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u5207\u6362"}

    _NO_SPEC = ("\u6f14\u793a\u6a21\u5f0f\uff1a\u8bbe\u5907\u4e0d\u5b58\u5728"
                "\u6216\u6ca1\u6709\u52a8\u4f5c")

    def _demo_specs(self, did, actions):
        specs = actions or ([{"did": did}] if did else [])
        for spec in specs:
            if str(spec.get("did")) not in self._views:
                return None
        return specs

    def clone_automation(self, scene_id, name, actions=None):
        return {"ok": True, "scene_id": "demo-auto-new",
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u590d\u5236"}

    def update_scene(self, scene_id, name=None, actions=None, icon_url=None):
        known = {item[0] for item in self.DEMO_SCENES}
        if str(scene_id) not in known:
            return {"ok": False,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        return {"ok": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u4fdd\u5b58"}

    def create_scene(self, name, did=None, kind="prop", siid=None, piid=None,
                     aiid=None, value=None, inputs=None, actions=None,
                     icon_url=None):
        specs = self._demo_specs(did, actions)
        if not specs:
            return {"ok": False, "message": self._NO_SPEC}
        return {"ok": True, "scene_id": "demo-scene-new",
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u521b\u5efa"}

    def create_timer(self, did=None, hour=None, minute=None, name="",
                     kind="prop", siid=None, piid=None, aiid=None, value=None,
                     inputs=None, repeat="daily", days=None, actions=None):
        specs = self._demo_specs(did, actions)
        if not specs:
            return {"ok": False, "message": self._NO_SPEC}
        return {"ok": True, "scene_id": "demo-timer-new",
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u521b\u5efa"}

    def update_timer(self, scene_id, name=None, hour=None, minute=None):
        known = {item[0] for item in self.DEMO_SCENES}
        if scene_id not in known:
            return {"ok": False, "scene_id": str(scene_id),
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        return {"ok": True, "scene_id": str(scene_id), "message": ""}

    def delete_timer(self, scene_id):
        known = {item[0] for item in self.DEMO_SCENES}
        if scene_id not in known:
            return {"ok": False, "code": -1,
                    "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        return {"ok": True, "code": 0,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u5220\u9664"}

    def status(self):
        return {"logged_in": False, "demo": True,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff08\u672a\u767b\u5f55\uff09"}

    DEMO_ROOMS = {"\u5ba2\u5385": ["demo-airconditioner", "demo-tv"],
                  "\u53a8\u623f": ["demo-dishwasher", "demo-fryer",
                                    "demo-healthpot"],
                  "\u536b\u751f\u95f4": ["demo-washer"]}
    DEMO_HOME_ID = "demo-home"
    DEMO_HOME_NAME = "\u6f14\u793a\u5bb6\u5ead"

    def rooms(self):
        if self.empty:
            self._room_of = {}
            return {"home": "\u6f14\u793a\u5bb6\u5ead", "rooms": []}
        mapping = {}
        for room, dids in self.DEMO_ROOMS.items():
            for did in dids:
                mapping[did] = room
        self._room_of = mapping
        return {"home": "\u6f14\u793a\u5bb6\u5ead",
                "rooms": [{"id": room, "name": room, "count": len(dids)}
                          for room, dids in self.DEMO_ROOMS.items()]}

    def devices(self):
        self.rooms()                            # fill the did -> room map
        result = []
        for did, view in sorted(self._views.items()):
            payload = view.to_dict()
            payload["state"] = self._state_dict(did)
            payload["blocked"] = self._blocked(did)
            payload["room"] = self._room_of.get(did, "")
            payload["home_id"] = self.DEMO_HOME_ID
            payload["home_name"] = self.DEMO_HOME_NAME
            payload["last_seen"] = int(time.time()) if view.online else 0
            result.append(payload)
        return self._with_favorites(result)

    def favorite_devices(self):
        return [item for item in self.devices() if item.get("pinned")]

    def view(self, did):
        view = self._views.get(did)
        if view is None:
            raise KeyError(did)
        payload = view.to_dict()
        payload["state"] = self._state_dict(did)
        payload["state_seen"] = self.state_seen(did)
        payload["blocked"] = self._blocked(did)
        payload["home_id"] = self.DEMO_HOME_ID
        payload["home_name"] = self.DEMO_HOME_NAME
        return payload

    def _state_dict(self, did):
        return {"%d.%d" % key: value
                    for key, value in (self._states.get(did) or {}).items()}

    def _blocked(self, did):
        evaluator = self._availability.get(did)
        if evaluator is None:
            return {}
        state = self._states.get(did) or {}
        blocked = evaluator.evaluate(state)
        return {"%d.%d" % key: reason for key, (_, reason) in blocked.items()}

    def set_property(self, did, siid, piid, value):
        if did not in self._views:
            raise KeyError(did)
        evaluator = self._availability.get(did)
        state = self._states.setdefault(did, {})
        if evaluator is not None and not evaluator.is_enabled((siid, piid), state):
            return {"ok": False, "code": -5000,
                    "message": evaluator.reason_for((siid, piid), state)}
        prop = self._views[did].spec.property(siid, piid)
        if prop is None:
            return {"ok": False, "code": -1, "message": "unknown property"}
        try:
            state[(siid, piid)] = prop.coerce(value)
        except (TypeError, ValueError):
            return {"ok": False, "code": -1, "message": "bad value"}
        return {"ok": True, "code": 0, "state": self._state_dict(did)}

    def availability(self, did):
        evaluator = self._availability.get(did)
        return evaluator.to_dict() if evaluator else None

    def run_action(self, did, siid, aiid, inputs=None):
        if did not in self._views:
            raise KeyError(did)
        return {"ok": True, "code": 0,
                "message": "\u6f14\u793a\u6a21\u5f0f\uff1a\u5df2\u6a21\u62df\u6267\u884c"}
