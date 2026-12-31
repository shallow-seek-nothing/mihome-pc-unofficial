"""CloudProvider device listing, state refresh, control and quick actions."""
import contextlib
import json
import os
import time
from ..domain import availability, limits, model, model as model_mod, quick as quick_mod
from ..xiaomi import appconfig, cloud
from .base import Provider
from .support import (
    _data_dir, _newest_seen, _plugin_text_count, _spec_cache_dir,
    build_action_args, load_availability, load_availability_evaluator,
    log_line, validate_write,
)

class CloudDevicesMixin:
    INFO_PROPERTIES = ((1, 1), (1, 2), (1, 3), (1, 4))   # manufacturer/model/sn/fw

    DEVICES_TTL = 20.0

    DEVICE_PAGE_LIMIT = 200
    MAX_DEVICE_PAGES = 100

    QUICK_CONFIG_TTL = 86400.0

    STATE_BATCH_ITEMS = 250


    def rename_device(self, did, name):
        clean = (name or "").strip()
        if not clean:
            return {"ok": False,
                    "message": "\u8bbe\u5907\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        if len(clean) > 30:
            return {"ok": False,
                    "message": "\u8bbe\u5907\u540d\u592a\u957f\uff08\u2264 30 \u5b57\uff09"}
        try:
            payload = self.client.rename_device(did, clean)
        except Exception as exc:            # noqa: BLE001
            log_line("rename device %s failed: %s" % (did, exc))
            return {"ok": False, "message": str(exc)[:160]}
        # DeviceView copies the name, so the built view must be dropped too --
        # otherwise /api/device keeps answering with the old name forever.
        self._views.pop(str(did), None)
        self._devices_at = 0
        self._scenes_at = 0                 # actions carry the old device name
        log_line("rename device %s -> %r: %r" % (did, clean, payload))
        return {"ok": True, "message": ""}

    def device_info(self, did):
        record = None
        for candidate in self._load_devices():
            if str(candidate.get("did")) == str(did):
                record = candidate
                break
        if record is None:
            raise KeyError(did)
        self.rooms()                        # fills the did -> room map
        # last_report 用已经轮询到的结果；没轮询过就是 0（详情页会先请求 /api/device，
        # 那次会把 state_seen 填上）。这里刻意不主动 refresh，避免每次开信息卡都打一轮请求。
        model = record.get("model") or ""
        info = {"manufacturer": "", "model": "", "serial-number": "",
                "firmware-revision": ""}
        try:
            payload = self.client.props([(did, siid, piid)
                                         for siid, piid in self.INFO_PROPERTIES])
        except Exception as exc:            # noqa: BLE001 - info is best effort
            log_line("device info props failed: %s" % (exc,))
            payload = []
        names = {1: "manufacturer", 2: "model", 3: "serial-number",
                 4: "firmware-revision"}
        for item in cloud.property_records(payload):
            if item.get("code") != 0:
                continue
            name = names.get(item.get("piid"))
            if name:
                info[name] = item.get("value")
        seen = self.state_seen(did) or {}
        token = str(record.get("token") or "")
        # /api/presence is an explicit, on-demand TCP probe (used after a TV
        # wake-up).  It must not run inside the device-info request: on a
        # real account an unreachable LAN address cost four 0.7s timeouts
        # (~3s) every time a device page opened, while the info card does not
        # render this field.  Keep the response shape but do not block on it.
        localip_value = record.get("localip") or ""
        presence = {"reachable": None, "ip": localip_value, "checked": False}
        home_by_did, room_by_did = self._home_membership_maps()
        membership = home_by_did.get(str(did)) or {}
        return {
            "did": str(did),
            "name": record.get("name") or "",
            "room": (room_by_did.get(str(did))
                     or self._room_of.get(str(did), "")),
            "model": model,
            "urn": record.get("spec_type") or "",
            "online": bool(record.get("isOnline")),
            "localip": record.get("localip") or "",
            "mac": record.get("mac") or "",
            "token": (token[:6] + "\u2026" + "(%d hex)" % len(token)) if token else "",
            "home": (membership.get("home_name")
                     or getattr(self, "_home_name", "")),
            "home_id": membership.get("home_id") or "",
            "home_name": membership.get("home_name") or "",
            "info": info,
            "plugin": {"texts": _plugin_text_count(model)},
            "last_report": max(seen.values()) if seen else 0,
            "presence": presence,
        }

    def _load_devices(self, force=False):
        """Cached device list with a short TTL.

        The list was cached forever, so after waking a TV the UI kept showing
        "离线" from the stale record even though the device was already back.

        Pagination follows ``has_more`` / ``next_start_did`` from
        ``/v2/home/device_list_page`` (reverse 05 §2.8; DeviceApi.java:1299-1313).
        Responses without ``has_more`` are treated as one page for legacy
        stubs/clients.  Duplicate dids across pages and repeated/empty cursors
        are ignored so a bad server reply can never loop forever.
        """
        fresh = (time.time() - (self._devices_at or 0)) < self.DEVICES_TTL
        if self._devices is not None and fresh and not force:
            return self._devices
        self._devices_warning = ""
        devices = []
        seen_dids = set()
        seen_cursors = set()
        start_did = ""
        pages = 0
        while pages < self.MAX_DEVICE_PAGES:
            pages += 1
            if start_did:
                try:
                    payload = self.client.devices(
                        start_did=start_did, limit=self.DEVICE_PAGE_LIMIT)
                except TypeError:
                    # Minimal stubs / legacy clients that only expose no-arg
                    # devices() cannot follow a cursor; don't loop blindly.
                    log_line("device pagination unsupported by client", "warning")
                    self._devices_warning = (
                        "设备分页不受当前客户端支持，结果可能不完整")
                    break
            else:
                payload = self.client.devices()
            if not isinstance(payload, dict):
                break
            page = []
            for key in ("list", "devices", "device_info"):
                value = payload.get(key)
                if isinstance(value, list):
                    page = value
                    break
            added = 0
            for record in page:
                if not isinstance(record, dict):
                    continue
                did = str(record.get("did") or "")
                if did:
                    if did in seen_dids:
                        continue
                    seen_dids.add(did)
                devices.append(record)
                added += 1
            has_more = payload.get("has_more")
            if isinstance(has_more, str):
                has_more = has_more.strip().lower() in ("1", "true", "yes")
            if not has_more:
                break
            cursor = (payload.get("next_start_did")
                      or payload.get("max_did") or "")
            cursor = str(cursor or "")
            if (not cursor or cursor in seen_cursors
                    or cursor == start_did):
                log_line("device pagination stopped: invalid/repeated cursor %r"
                         % (cursor,), "warning")
                self._devices_warning = (
                    "设备分页游标无效或重复，结果可能不完整")
                break
            if added == 0:
                log_line("device pagination stopped: empty page with has_more=true",
                         "warning")
                self._devices_warning = (
                    "设备分页出现空页但服务端仍标记 has_more，结果可能不完整")
                break
            seen_cursors.add(cursor)
            start_did = cursor
        else:
            log_line("device pagination hit page cap (%d)"
                     % self.MAX_DEVICE_PAGES, "warning")
            self._devices_warning = (
                "设备分页达到页数上限（%d 页），结果可能不完整"
                % self.MAX_DEVICE_PAGES)
        if pages > 1:
            log_line("device list loaded: %d devices across %d pages"
                     % (len(devices), pages))
        self._devices = devices
        self._devices_at = time.time()
        return devices

    def meta(self):
        payload = Provider.meta(self)
        payload.update({"user_id": self.credentials.user_id,
                        "base_url": self.client.base_url,
                        "models": len(self.models())})
        return payload

    def devices_warning(self):
        return getattr(self, "_devices_warning", "")

    def models(self):
        found = {record.get("model") for record in self._load_devices()
                 if record.get("model")}
        return sorted(found)

    def devices(self):
        self.rooms()                            # populate the did -> room map
        result = []
        for record in self._home_device_records():
            did = record.get("did")
            try:
                # The card grid only needs names/rooms/online first; the
                # expensive state refresh runs in one batch via /api/states.
                payload = self.view(did, refresh=False)
                payload["room"] = self._room_of.get(str(did), "")
                # 最后一次有数据的时间：离线卡片靠它说「上次在线什么时候」
                payload["last_seen"] = _newest_seen(payload.get("state_seen"))
                result.append(payload)
            except Exception:                      # noqa: BLE001 - one bad device must not hide the rest
                result.append({"did": did, "model": record.get("model"),
                               "name": (record.get("name")
                                        or model_mod.display_model(record.get("model"))),
                               "online": bool(record.get("isOnline")),
                               "last_seen": 0,
                               "error": "spec unavailable"})
        return self._with_favorites(result)

    def favorite_devices(self):
        """Pinned devices from every home, in local star order.

        ``devices()`` stays current-home only.  This separate view powers the
        common page so a star from another home is still visible and usable.
        State is attached from the shared cache; ``refresh_states`` includes
        all pinned records, so cross-home cards get values too.
        """
        dids = [str(value) for value in (self.favorites().get("dids") or [])]
        if not dids:
            return []
        records = {str(record.get("did")): record
                   for record in self._load_devices()}
        home_by_did, room_by_did = self._home_membership_maps()
        result = []
        for order, did in enumerate(dids):
            record = records.get(did)
            if record is None:
                continue
            try:
                payload = self.view(did, refresh=False)
            except Exception:                      # noqa: BLE001 - one bad card
                payload = {
                    "did": did, "model": record.get("model"),
                    "name": (record.get("name")
                             or model_mod.display_model(record.get("model"))),
                    "online": bool(record.get("isOnline")),
                    "state": {}, "state_seen": {}, "last_seen": 0,
                    "error": "spec unavailable",
                }
            else:
                payload["last_seen"] = _newest_seen(payload.get("state_seen"))
            info = home_by_did.get(did) or {}
            payload["home_id"] = info.get("home_id") or ""
            payload["home_name"] = info.get("home_name") or ""
            payload["room"] = (room_by_did.get(did)
                               or self._room_of.get(did, ""))
            payload["pinned"] = True
            payload["favorite_order"] = order
            result.append(payload)
        return result

    def _quick_config_path(self):
        return os.path.join(_data_dir(), "catalog",
                            "card_control_miotspec_config.json")

    def _card_config_entries(self, force=False):
        """Fetch/cache Xiaomi's per-type quick-card definition (not bundled)."""
        now = time.time()
        fresh = (now - (self._quick_entries_at or 0)) < self.QUICK_CONFIG_TTL
        if self._quick_entries is not None and fresh and not force:
            return self._quick_entries
        path = self._quick_config_path()
        file_entries = None
        try:
            if (now - os.path.getmtime(path)) < self.QUICK_CONFIG_TTL:
                with open(path, encoding="utf-8") as handle:
                    file_entries = json.load(handle)
        except (OSError, ValueError):
            file_entries = None
        if file_entries is not None and not force:
            self._quick_entries = file_entries
            self._quick_entries_at = now
            return file_entries
        try:
            entries = appconfig.fetch_action_config(self.client.base_url)
        except Exception as exc:                # noqa: BLE001 - cards must degrade
            log_line("quick action config failed: %s" % (exc,))
            if file_entries is None:
                file_entries = self._quick_entries or []
            self._quick_entries = file_entries
            # retry after a few minutes instead of every request
            self._quick_entries_at = now - self.QUICK_CONFIG_TTL + 300.0
            return file_entries
        self._quick_entries = entries
        self._quick_entries_at = now
        log_line("quick action config loaded: %d entries" % len(entries))
        if entries:
            try:
                directory = os.path.dirname(path)
                if directory and not os.path.isdir(directory):
                    os.makedirs(directory)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(entries, handle, ensure_ascii=False,
                              separators=(",", ":"))
                os.replace(tmp, path)
            except OSError as exc:              # noqa: BLE001
                log_line("save quick action config failed: %s" % (exc,))
        return entries

    def quick_actions(self):
        entries = self._card_config_entries()
        actions = {}
        if not entries:
            return {"actions": actions}
        devices = list(self.devices())
        seen = {str(device.get("did") or "") for device in devices}
        try:
            favorite_devs = self.favorite_devices()
        except Exception:                      # noqa: BLE001 - minimal test doubles
            favorite_devs = []
        for device in favorite_devs:
            did = str(device.get("did") or "")
            if did not in seen:
                seen.add(did)
                devices.append(device)
        for device in devices:
            items = quick_mod.select_card_items(entries,
                                                device.get("urn") or "")
            refs = quick_mod.build_actions(items, device)
            if refs:
                actions[str(device.get("did") or "")] = refs
        return {"actions": actions}

    def _ensure_view(self, did):
        """Build and cache the DeviceView without touching the network."""
        view = self._views.get(did)
        if view is not None:
            return view
        record = None
        for candidate in self._load_devices():
            if candidate.get("did") == did:
                record = candidate
                break
        if record is None:
            raise KeyError(did)
        urn = record.get("spec_type") or ""
        if not urn:
            raise KeyError("device %s has no spec_type" % did)
        parsed = cloud.load_spec(urn, _spec_cache_dir())
        view = model.DeviceView(
            did=did, model=record.get("model") or "",
            name=(record.get("name")
                  or model_mod.display_model(record.get("model") or "")),
            online=bool(record.get("isOnline")), spec=parsed,
            catalog=model.load_catalog_entry(record.get("model") or ""),
            layout=model.load_card_layout(record.get("model") or ""),
            texts=self._plugin_texts(record.get("model") or ""))
        self._views[did] = view
        return view

    def view(self, did, refresh=True):
        view = self._ensure_view(did)
        # Only pull fresh values when this device has no cached state yet.
        # /api/states has normally filled every online device's state before
        # the card is clicked; blocking every click on another prop/get made
        # the detail view wait for the cloud (several seconds on a slow link)
        # even though it already had the data to render.  The detail page's
        # 5s poll (/api/refresh) still updates values in the background.
        # A read failure must not hide the device.
        if refresh and not self._states.get(did):
            with contextlib.suppress(Exception):
                self.refresh_state(did)
        payload = view.to_dict()
        payload["state"] = self._state_dict(did)
        payload["state_seen"] = self.state_seen(did)
        payload["blocked"] = self._blocked(did, view.model)
        # 有些属性的范围取决于另一个属性的当前值（空气炸锅：温度越高时长越短）
        state = self._states.get(did) or {}
        flat = {"%d.%d" % key: value for key, value in state.items()}
        for _bucket in ("groups", ):
            pass
        for group in payload.get("groups") or ():
            for control in group.get("writable") or ():
                override = limits.dynamic_range(view.model, control["address"], flat)
                if override:
                    control["range"] = override
                    control["limit_hint"] = limits.explain(view.model, control["address"], flat)
        for control in payload.get("status_list") or ():
            override = limits.dynamic_range(view.model, control["address"], flat)
            if override:
                control["range"] = override
        # 电视的开机键只存在于 ble-control 服务；账号里若有在线小爱音箱，
        # 可以借它执行「打开电视」把电视唤醒（实测可行）。
        if view.remote and (view.remote.get("roles") or {}).get("power_on"):
            payload["wake_via"] = self.wake_helper()
            for candidate in self._load_devices():
                if str(candidate.get("did")) == str(did):
                    payload["mac"] = candidate.get("mac") or ""
                    payload["localip"] = candidate.get("localip") or ""
                    break
        home_by_did, _room_by_did = self._home_membership_maps()
        info = home_by_did.get(str(did))
        if info:
            payload["home_id"] = info["home_id"]
            payload["home_name"] = info["home_name"]
        return payload

    def _blocked(self, did, model_name):
        """``{"2.3": reason}`` for controls the rules disable right now."""
        rules = load_availability(model_name=model_name)
        if not rules:
            return {}
        evaluator = availability.Availability.from_dict(rules)
        state = self._states.get(did) or {}
        blocked = evaluator.evaluate(state)
        return {"%d.%d" % key: reason for key, (_, reason) in blocked.items()}

    def _state_dict(self, did):
        return {"%d.%d" % key: value
                    for key, value in (self._states.get(did) or {}).items()}

    def state_seen(self, did):
        return {"%d.%d" % key: stamp
                for key, stamp in (self._state_at.get(did) or {}).items()}

    def _apply_state_records(self, payload, default_did=None):
        """Store every successful prop/get record; batch replies carry a did."""
        for record in cloud.property_records(payload):
            if record.get("code") != 0:
                continue
            did = default_did if default_did is not None else record.get("did")
            siid = record.get("siid")
            piid = record.get("piid")
            if did is None or siid is None or piid is None:
                continue
            key = (siid, piid)
            self._states.setdefault(did, {})[key] = record.get("value")
            if record.get("updateTime"):
                self._state_at.setdefault(did, {})[key] = int(
                    record["updateTime"])

    def refresh_state(self, did):
        view = self._views.get(did)
        if view is None:
            view = self._ensure_view(did)
        items = view.poll_items()
        if not items:
            return {}
        # Routine UI reads use datasource=1 (fast cloud cache).  rc.2 first
        # switched this to datasource=2, but the live acceptance run showed
        # why that cannot be the default: the gateway waits for the device
        # round-trip and AC/dishwasher/pet-waterer returned -704083036
        # ("Connect device timeout") after ~6s for every property, leaving the
        # cards empty.  datasource=2 remains available for explicit probes
        # (see CloudClient.props), while display/polling must stay responsive.
        payload = self.client.props(items, datasource=1)
        self._apply_state_records(payload, default_did=did)
        return self._state_dict(did)

    def refresh_states(self):
        """Refresh current-home devices plus pinned devices from other homes.

        ``/api/devices`` used to call refresh_state() once per device, which
        meant 12+ sequential cloud round trips (4-5s) before the grid could
        render.  The gateway accepts many (did, siid, piid) entries in one
        request; measured with 14 devices it returned all 249 records in one
        round trip.  Chunk conservatively for larger accounts.
        """
        records = {}
        for record in self._home_device_records():
            records.setdefault(str(record.get("did")), record)
        # The common page aggregates favorites across homes, so their states
        # must be refreshed too; otherwise an off-home favorite would render
        # with an empty state forever on that page.
        try:
            favorite_records = self._favorite_device_records()
        except Exception as exc:                # noqa: BLE001 - minimal test doubles
            favorite_records = []
            log_line("favorite state refresh skipped: %s" % (exc,))
        for record in favorite_records:
            records.setdefault(str(record.get("did")), record)
        dids = []
        items = []
        for record in records.values():
            did = record.get("did")
            try:
                view = self._ensure_view(did)
            except Exception:                      # noqa: BLE001
                continue
            poll = list(view.poll_items())
            if not poll:
                continue
            dids.append(did)
            items.extend(poll)
        for start in range(0, len(items), self.STATE_BATCH_ITEMS):
            chunk = items[start:start + self.STATE_BATCH_ITEMS]
            try:
                payload = self.client.props(chunk, datasource=1)
            except Exception as exc:               # noqa: BLE001
                log_line("batch state refresh failed (%d items): %s: %s"
                         % (len(chunk), type(exc).__name__, exc), "warning")
                continue
            self._apply_state_records(payload)
        return {str(did): {"state": self._state_dict(did),
                           "state_seen": self.state_seen(did)}
                for did in dids}

    def set_property(self, did, siid, piid, value):
        """先在本地把能拒的全拒掉，最后才发一次云端请求。

        以前是先 `set_props()` 再检查：云端已经被调用一次，才告诉用户“不行”。
        """
        view = self._views.get(did)
        if view is None:
            self.view(did)
            view = self._views.get(did)
        state = self._states.setdefault(did, {})
        model_name = view.model if view is not None else ""
        evaluator = self._availability.get(did)
        if evaluator is None:
            evaluator = load_availability_evaluator(view, model_name)
            if evaluator is not None:
                self._availability[did] = evaluator
        coerced, error = validate_write(view, state, evaluator, model_name,
                                        siid, piid, value)
        if error is not None:
            code, why = error
            log_line("set %s %d.%d=%r rejected locally: %s"
                     % (did, siid, piid, value, why))
            return {"ok": False, "code": code, "state": self._state_dict(did),
                    "message": why}
        payload = self.client.set_props([(did, siid, piid, coerced)])
        code = None
        for record in cloud.property_records(payload):
            if record.get("siid") == siid and record.get("piid") == piid:
                code = record.get("code")
                break
        accepted = cloud.is_success(code)
        if accepted:
            # 存转换后的值，不存用户原始输入
            state[(siid, piid)] = coerced
        log_line("set %s %d.%d=%r code=%s accepted=%s"
                 % (did, siid, piid, value, code, accepted))
        return {"ok": accepted, "code": code,
                "state": self._state_dict(did),
                "message": "" if accepted else ("设备拒绝 (code %s)" % code)}

    def availability(self, did):
        return load_availability(view_model=self._views.get(did))

    def run_action(self, did, siid, aiid, inputs=None):
        """Send an action with its arguments in spec order.

        两种参数要分开处理：裸 iid 引用读当前属性值，inline 字面量取用户输入。
        参数不完整或不合法时直接拒绝，不调云端。
        """
        view = self._views.get(did)
        if view is None:
            self.view(did)
            view = self._views.get(did)
        control = view.find_action(siid, aiid) if view is not None else None
        if control is None:
            return {"ok": False, "code": -1, "args": [],
                    "message": "\u8bbe\u5907\u6ca1\u6709\u8fd9\u4e2a\u52a8\u4f5c %d.%d"
                               % (siid, aiid)}
        # 参数里有 inline 时才需要最新的属性值
        if control.in_refs:
            with contextlib.suppress(Exception):
                self.refresh_state(did)
        args, error = build_action_args(control, self._states.get(did, {}), inputs)
        if error is not None:
            log_line("action %s %d.%d rejected locally: %s"
                     % (did, siid, aiid, error))
            return {"ok": False, "code": -1, "args": [], "message": error}
        payload = self.client.call_action(did, siid, aiid, args)
        record = payload if isinstance(payload, dict) else {}
        code = record.get("code", -1)
        accepted = cloud.is_success(code)
        log_line("action %s %d.%d in=%r code=%s" % (did, siid, aiid, args, code))
        return {"ok": accepted, "code": code, "args": args,
                "message": "" if accepted else ("\u8bbe\u5907\u62d2\u7edd (code %s)" % code)}
