"""CloudProvider scenes, automation and timer adapters."""
import time
from ..domain import automation as automation_mod, scene as scene_mod, timer as timer_mod
from .support import _scene_result, log_line

class CloudScenesMixin:
    ICONS_TTL = 600.0

    SCENES_TTL = 15.0


    def scene_icons(self):
        fresh = (time.time() - (getattr(self, "_icons_at", 0) or 0)) < self.ICONS_TTL
        if getattr(self, "_icons", None) is not None and fresh:
            return self._icons
        try:
            raw = self.client.scene_icons()
        except Exception as exc:            # noqa: BLE001 - icons are optional
            log_line("scene icons failed: %s" % (exc,))
            raw = []
        icons = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("icon_url"):
                continue
            icons.append({"id": item.get("icon_id"),
                          "url": item.get("icon_url")})
        data = {"icons": icons}
        self._icons = data
        self._icons_at = time.time()
        return data

    def reorder_scenes(self, scene_ids):
        wanted = [str(item) for item in (scene_ids or []) if str(item)]
        current = self._manual_order()
        unknown = [item for item in wanted if item not in current]
        if unknown:
            return {"ok": False,
                    "message": "\u4e0d\u8ba4\u8bc6\u8fd9\u4e9b\u573a\u666f\uff1a%s"
                               % ", ".join(unknown[:3])}
        # keep any scene the caller did not mention at its old place
        ordered = wanted + [item for item in current if item not in wanted]
        if ordered == current:
            return {"ok": True, "message": ""}
        try:
            payload = self.client.set_scene_order(
                self._home_id(), -1, self._owner(), ordered, home_page=False)
        except Exception as exc:            # noqa: BLE001
            log_line("reorder scenes failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        self._scenes_at = 0
        log_line("reorder scenes -> %r (%r)" % (ordered, payload))
        return {"ok": True, "message": ""}

    def set_scene_icon(self, scene_id, icon_url):
        home_id = self._home_id()
        owner = self._owner()
        try:
            info = self.client.scene_info(scene_id, home_id, owner_uid=owner)
            payload = automation_mod.build_update_payload(
                info, home_id=home_id or "", owner_uid=owner or "",
                icon_url=str(icon_url or ""))
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("set scene icon %s failed: %s" % (scene_id, exc))
            return {"ok": False, "message": str(exc)[:200]}
        self._scenes_at = 0
        log_line("set scene icon %s -> %r: %r" % (scene_id, icon_url, result))
        return {"ok": True, "message": ""}

    def _manual_order(self):
        """Scene ids in the order the user arranged them (saved order first)."""
        data = self.scenes()
        listed = [scene["id"] for scene in data.get("scenes") or ()]
        try:
            saved = self.client.scene_order(self._home_id(), self._owner())
        except Exception as exc:            # noqa: BLE001 - order is cosmetic
            log_line("scene order failed: %s" % (exc,))
            saved = {}
        ordered = [str(item) for item in
                   (list(saved.get("home_page_display_ids") or [])
                    + list(saved.get("second_page_display_ids") or []))
                   if str(item) in listed]
        ordered += [item for item in listed if item not in ordered]
        return ordered

    def move_scene(self, scene_id, direction):
        ids = self._manual_order()
        if str(scene_id) not in ids:
            return {"ok": False, "message": "\u6ca1\u6709\u8fd9\u4e2a\u573a\u666f"}
        index = ids.index(str(scene_id))
        target = index - 1 if direction == "up" else index + 1
        if target < 0 or target >= len(ids):
            return {"ok": True, "message": "\u5df2\u5728\u8fb9\u4e0a"}
        ids[index], ids[target] = ids[target], ids[index]
        try:
            # The whole order goes to "second page": that list accepts any
            # length, while home_page_display_ids answers -6 when it is full.
            payload = self.client.set_scene_order(
                self._home_id(), -1, self._owner(), ids, home_page=False)
        except Exception as exc:            # noqa: BLE001
            log_line("set scene order failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        self._scenes_at = 0
        log_line("move scene %s %s -> %r" % (scene_id, direction, payload))
        return {"ok": True, "message": ""}

    def scenes(self):
        fresh = (time.time() - (getattr(self, "_scenes_at", 0) or 0)) < self.SCENES_TTL
        if getattr(self, "_scenes", None) is not None and fresh:
            return self._scenes
        home_id = self._home_id()
        try:
            payload = self.client.scenes(home_id)
        except Exception as exc:            # noqa: BLE001 - never break the UI
            log_line("scenes failed: %s" % (exc,))
            payload = {}
        home = {"id": home_id or "", "name": getattr(self, "_home_name", "")}
        details = {}
        if isinstance(payload, dict):
            owner = getattr(self, "_home_uid", None) or getattr(
                self.credentials, "user_id", None)
            for record in payload.get("auto_scene_info_list") or ():
                scene_id = str((record or {}).get("scene_id") or "")
                if not scene_id:
                    continue
                try:
                    details[scene_id] = self.client.scene_info(
                        scene_id, home_id, owner_uid=owner)
                except Exception as exc:        # noqa: BLE001 - detail is optional
                    log_line("scene_info %s failed: %s" % (scene_id, exc))
        data = scene_mod.normalise(payload, home=home, details=details)
        self._scenes = self._apply_scene_order(data)
        self._scenes_at = time.time()
        return self._scenes

    def _apply_scene_order(self, data):
        """Sort the manual scenes the way the user arranged them in the app.

        The cloud list keeps its own order, so the saved display order
        (``GetLightingManualSceneOrder``) is applied here; unknown ids keep
        their cloud position at the end.
        """
        scenes = list(data.get("scenes") or ())
        try:
            saved = self.client.scene_order(self._home_id(), self._owner())
        except Exception as exc:            # noqa: BLE001 - order is cosmetic
            log_line("scene order failed: %s" % (exc,))
            saved = {}
        ids = [str(item) for item in
               (list(saved.get("home_page_display_ids") or [])
                + list(saved.get("second_page_display_ids") or []))]
        if not ids:
            return data
        rank = {scene_id: index for index, scene_id in enumerate(ids)}
        ordered = sorted(scenes, key=lambda scene: rank.get(scene["id"],
                                                           len(ids)))
        data["scenes"] = ordered
        return data

    def refresh_scenes(self):
        self._scenes_at = 0
        return self.scenes()

    def run_scene(self, scene_id):
        # 成功时网关直接回 ``true``（不是 {code:0}），失败走 CloudError。
        home_id = self._home_id()
        owner = getattr(self, "_home_uid", None)
        if owner is None:
            owner = getattr(self.credentials, "user_id", None)
        phone_id = str(getattr(self.credentials, "device_id", "") or "mihome-pc")
        try:
            payload = self.client.run_scene(scene_id, home_id, phone_id=phone_id,
                                            owner_uid=owner)
        except Exception as exc:            # noqa: BLE001 - report, never crash
            log_line("run scene %s failed: %s" % (scene_id, exc))
            return {"ok": False, "code": -1, "message": str(exc)[:160]}
        log_line("run scene %s -> %r" % (scene_id, payload))
        return _scene_result(payload, "\u6267\u884c")

    def set_scene_status(self, scene_id, enable):
        home_id = self._home_id()
        owner = getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)
        try:
            payload = self.client.set_scene_status(
                scene_id, bool(enable), home_id, owner_uid=owner)
        except Exception as exc:            # noqa: BLE001
            log_line("scene status %s failed: %s" % (scene_id, exc))
            return {"ok": False, "code": -1, "message": str(exc)[:160]}
        self._scenes_at = 0                 # enabled state changed
        log_line("scene status %s enable=%s -> %r" % (scene_id, enable, payload))
        return _scene_result(payload, "\u5207\u6362")

    def _action_specs(self, spec):
        """One spec dict or a list of them -> a plain list (back-compat)."""
        if not spec:
            return []
        if isinstance(spec, dict):
            return [spec]
        return [item for item in spec if isinstance(item, dict)]

    def _action_params_reason(self, did, spec):
        """场景/定时编辑器不支持带参数的动作；有参数就拒绝。

        前端会过滤，但后端也得兜底：否则直接调 API 仍会把空参数
        动作写进场景，而真实云端是否接受还不知道。
        """
        # fail-closed：**判断不了**就不能放行。这里三个分支都要拒绝：
        # demo 不知道动作定义、请求了不存在的 siid/aiid、spec 拿不到。
        view = self._views.get(did)
        if view is None:
            try:
                self.view(did)
                view = self._views.get(did)
            except Exception as exc:        # noqa: BLE001
                log_line("scene action spec unavailable: %s"
                         % type(exc).__name__)
                return "无法读取设备动作定义，请刷新设备后重试"
        if view is None:
            return "无法读取设备动作定义，请刷新设备后重试"
        siid = int(spec.get("siid") or 0)
        aiid = int(spec.get("aiid") or 0)
        for control in view.actions:
            if control.siid == siid and control.aiid == aiid:
                if control.params:
                    return ("场景/定时编辑器暂不支持带参数的动作（%s）"
                            % (control.label or control.name))
                return ""               # 已确认是无参数动作
        return "设备没有这个动作 %d.%d，已停止创建" % (siid, aiid)

    def _build_actions(self, specs):
        """Turn ``[{did, kind, siid, piid|aiid, value|inputs}]`` into action records.

        Each record is a copy of a real action of the same command, so the
        server keeps accepting what it produced itself (see 0.6.5 notes).
        Returns ``(actions, error_message)``.
        """
        devices = {str(record.get("did")): record
                   for record in self._load_devices()}
        owner = self._owner()
        templates = {}
        actions = []
        for order, spec in enumerate(specs, start=1):
            did = str(spec.get("did") or "")
            record = devices.get(did)
            if record is None:
                return None, "\u8bbe\u5907\u4e0d\u5b58\u5728\uff1a%s" % did
            kind = spec.get("kind") or "prop"
            command = "action" if kind == "action" else "set_properties"
            if command == "action":
                blocked = self._action_params_reason(did, spec)
                if blocked:
                    return None, blocked
            if command not in templates:
                templates[command] = self._scene_template(
                    want_action=(command == "action"))
            _template, template_action, reason = templates[command]
            if not template_action:
                text = reason or "\u6ca1\u6709\u53ef\u7528\u4f5c\u6a21\u677f\u7684\u52a8\u4f5c"
                return None, text
            action = automation_mod.build_action_from(
                template_action, command, did, int(spec.get("siid") or 0),
                piid=spec.get("piid"), aiid=spec.get("aiid"),
                value=(list(spec.get("inputs") or [])
                       if kind == "action" else spec.get("value")),
                device_name=record.get("name") or record.get("model") or did,
                model=record.get("model") or "",
                uid=record.get("uid") or owner)
            action["order"] = order
            action["id"] = order
            actions.append(action)
        return actions, ""

    def create_scene(self, name, did=None, kind="prop", siid=None, piid=None,
                     aiid=None, value=None, inputs=None, actions=None,
                     icon_url=None):
        specs = self._action_specs(actions)
        if not specs and did:
            specs = [{"did": did, "kind": kind, "siid": siid, "piid": piid,
                      "aiid": aiid, "value": value, "inputs": inputs}]
        if not specs:
            return {"ok": False, "message": "\u81f3\u5c11\u9700\u8981\u4e00\u4e2a\u52a8\u4f5c"}
        home_id = self._home_id()
        owner = self._owner()
        try:
            built, error = self._build_actions(specs)
            if built is None:
                return {"ok": False, "code": "no_template", "message": error}
            template, _action, reason = self._scene_template()
            if template is None:
                return {"ok": False, "code": "no_template",
                        "message": reason or "\u6ca1\u6709\u53ef\u7528\u6a21\u677f"}
            payload = automation_mod.build_scene_payload(
                template, name, built, home_id=home_id or "",
                owner_uid=owner or "", icon_url=icon_url)
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("create scene failed: %s: %s" % (type(exc).__name__, exc))
            return {"ok": False, "code": "failed",
                    "message": ("\u521b\u5efa\u573a\u666f\u5931\u8d25\uff08%s\uff09"
                                "\uff0c\u8be6\u60c5\u89c1\u65e5\u5fd7")
                               % type(exc).__name__}
        self._scenes_at = 0
        new_id = ""
        if isinstance(result, dict):
            new_id = str(result.get("scene_id") or "")
        log_line("create scene %r -> %r" % (name, result))
        return {"ok": True, "scene_id": new_id,
                "message": "\u5df2\u521b\u5efa\u573a\u666f"}

    def update_scene(self, scene_id, name=None, actions=None, icon_url=None):
        specs = self._action_specs(actions)
        home_id = self._home_id()
        owner = self._owner()
        try:
            info = self.client.scene_info(scene_id, home_id, owner_uid=owner)
            built = None
            if specs:
                built, error = self._build_actions(specs)
                if built is None:
                    return {"ok": False, "message": error}
            payload = automation_mod.build_update_payload(
                info, name=name, actions=built, home_id=home_id or "",
                owner_uid=owner or "", icon_url=icon_url)
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("update scene %s failed: %s" % (scene_id, exc))
            return {"ok": False, "message": str(exc)[:200]}
        self._scenes_at = 0
        log_line("update scene %s -> %r" % (scene_id, result))
        return {"ok": True, "message": ""}

    def clone_automation(self, scene_id, name, actions=None):
        specs = self._action_specs(actions)
        home_id = self._home_id()
        owner = self._owner()
        try:
            info = self.client.scene_info(scene_id, home_id, owner_uid=owner)
            built = None
            if specs:
                built, error = self._build_actions(specs)
                if built is None:
                    return {"ok": False, "message": error}
            payload = automation_mod.build_clone_payload(
                info, name, actions=built, home_id=home_id or "",
                owner_uid=owner or "")
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("clone %s failed: %s" % (scene_id, exc))
            return {"ok": False, "message": str(exc)[:200]}
        self._scenes_at = 0
        new_id = ""
        if isinstance(result, dict):
            new_id = str(result.get("scene_id") or "")
        log_line("clone %s -> %r (%r)" % (scene_id, name, result))
        return {"ok": True, "scene_id": new_id,
                "message": "\u5df2\u590d\u5236"}

    def _scene_template(self, want_action=False):
        """拿一条真实场景（含一个真实动作）当骨架。

        返回 ``(template, action, reason)``：成功时 reason 为空，
        失败时 reason 是给用户看的中文原因（不含异常文本）。
        之所以不能返回 None：调用方会去解包，空账号会直接 TypeError。
        """
        home_id = self._home_id()
        owner = getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)
        try:
            payload = self.client.scenes(home_id) or {}
        except Exception as exc:            # noqa: BLE001
            log_line("scene template list failed: %s" % (exc,))
            return None, None, ("读取场景列表失败（可能是网络或权限问题）")
        candidates = []
        for key in ("auto_scene_info_list", "manual_scene_info_list"):
            for record in payload.get(key) or ():
                scene_id = str((record or {}).get("scene_id") or "")
                if scene_id:
                    candidates.append(scene_id)
        if not candidates:
            return None, None, ("账号里还没有任何场景，新建需要先在手机 App "
                                   "里建一条同类场景作为模板")
        wanted = "action" if want_action else "set_properties"
        first = None
        first_reason = ""
        for scene_id in candidates:
            try:
                info = self.client.scene_info(scene_id, home_id, owner_uid=owner)
            except Exception:               # noqa: BLE001 - try the next one
                first_reason = "读取场景详情失败"
                continue
            if first is None:
                first = (info, None)
            for action in (info.get("scene_action") or {}).get("actions") or ():
                command = (action.get("payload_json") or {}).get("command")
                if command == wanted:
                    return info, action, ""
        if first is None:
            return None, None, (first_reason or "读取场景详情失败")
        return first[0], None, ("账号里还没有 %s 动作可作模板" % wanted)

    def create_timer(self, did=None, hour=None, minute=None, name="",
                     kind="prop", siid=None, piid=None, aiid=None, value=None,
                     inputs=None, repeat="daily", days=None, actions=None):
        specs = self._action_specs(actions)
        if not specs and did:
            specs = [{"did": did, "kind": kind, "siid": siid, "piid": piid,
                      "aiid": aiid, "value": value, "inputs": inputs}]
        if not specs:
            return {"ok": False,
                    "message": "\u81f3\u5c11\u9700\u8981\u4e00\u4e2a\u52a8\u4f5c"}
        home_id = self._home_id()
        owner = self._owner()
        try:
            repeat_kind = "" if repeat in (None, "daily", "") else str(repeat)
            weekdays = list(days or []) if repeat_kind == "weekly" else None
            label = timer_mod.label_for(hour, minute, weekdays, repeat_kind)
            if not (name or "").strip():
                name = label            # e.g. "07:30 周一、周三"
            built, error = self._build_actions(specs)
            if built is None:
                return {"ok": False, "code": "no_template", "message": error}
            template, _action, reason = self._scene_template()
            if template is None:
                return {"ok": False, "code": "no_template",
                        "message": reason or "\u6ca1\u6709\u53ef\u7528\u6a21\u677f"}
            payload = automation_mod.build_payload(
                template, name, hour, minute, built, home_id=home_id or "",
                owner_uid=owner or "", label=label, days=weekdays,
                kind=repeat_kind)
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("create timer failed: %s: %s" % (type(exc).__name__, exc))
            return {"ok": False, "code": "failed",
                    "message": ("\u521b\u5efa\u5b9a\u65f6\u5931\u8d25\uff08%s\uff09"
                                "\uff0c\u8be6\u60c5\u89c1\u65e5\u5fd7")
                               % type(exc).__name__}
        self._scenes_at = 0
        new_id = ""
        if isinstance(result, dict):
            new_id = str(result.get("scene_id") or "")
        log_line("create timer %r -> %r" % (name, result))
        return {"ok": True, "scene_id": new_id,
                "message": "\u5df2\u521b\u5efa\u5b9a\u65f6"}

    def update_timer(self, scene_id, name=None, hour=None, minute=None):
        home_id = self._home_id()
        owner = getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)
        try:
            info = self.client.scene_info(scene_id, home_id, owner_uid=owner)
            payload = timer_mod.build_payload(
                info, name=name, hour=hour, minute=minute,
                home_id=home_id or "", owner_uid=owner or "", scene_id=scene_id)
            result = self.client.edit_scene(payload)
        except Exception as exc:            # noqa: BLE001
            log_line("update timer %s failed: %s" % (scene_id, exc))
            return {"ok": False, "scene_id": str(scene_id),
                    "message": str(exc)[:200]}
        self._scenes_at = 0
        new_id = str((result or {}).get("scene_id") or scene_id) \
            if isinstance(result, dict) else str(scene_id)
        log_line("update timer %s -> %r" % (scene_id, result))
        return {"ok": True, "scene_id": new_id, "message": ""}

    def delete_timer(self, scene_id):
        home_id = self._home_id()
        owner = getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)
        try:
            payload = self.client.delete_scene(scene_id, home_id, owner_uid=owner)
        except Exception as exc:            # noqa: BLE001
            log_line("delete timer %s failed: %s" % (scene_id, exc))
            return {"ok": False, "code": -1, "message": str(exc)[:200]}
        self._scenes_at = 0
        result = _scene_result(payload, "\u5220\u9664")
        log_line("delete timer %s -> %r" % (scene_id, payload))
        return result
