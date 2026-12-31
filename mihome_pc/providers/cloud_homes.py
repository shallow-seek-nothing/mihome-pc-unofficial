"""CloudProvider home/room management and wake helpers."""
import socket
import time
from ..domain import labels
from ..xiaomi import cloud
from .support import log_line

class CloudHomesMixin:
    MAX_OWNED_HOMES = 11


    def _load_home(self):
        """The same home record ``rooms()`` caches (for rename payloads)."""
        self.rooms()
        return getattr(self, "_home_record", {}) or {}

    def _owner(self):
        self._home_id()                 # fills _home_uid for the selected home
        return getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)

    def _home_maps(self):
        """did -> home ref, and home id -> name/owner for message grouping."""
        by_did = {}
        by_id = {}
        for home in self._home_records():
            ref = {"id": str(home.get("id") or ""),
                   "name": home.get("name") or "",
                   "owner_uid": home.get("uid") or 0}
            if not ref["id"]:
                continue
            by_id[ref["id"]] = {"name": ref["name"],
                                "owner_uid": ref["owner_uid"]}
            for did in self._home_dids(home):
                by_did[did] = ref
        return by_did, by_id

    def _home_id(self):
        """Id of the locally selected home (scenes/status/members need it)."""
        home = self._selected_home()
        if home is None:
            return None
        self._home_id_value = home.get("id")
        self._home_name = home.get("name") or ""
        self._home_uid = home.get("uid")
        self._home_record = home
        return self._home_id_value

    def wake_helper(self):
        """Find an online Xiaoai speaker in this account.

        Speakers expose ``execute-text-directive`` (service 5 action 4), which is
        how Mi Home makes one act on a spoken sentence.  We use it to wake a TV
        that the cloud cannot reach directly.
        """
        if self._wake_helper:
            return self._wake_helper          # 只缓存命中结果，别把「没找到」缓存死
        best = None
        for record in self._home_device_records():
            model_name = (record.get("model") or "").lower()
            if "speaker" not in model_name and "xiaoai" not in model_name:
                continue
            if not record.get("isOnline"):
                continue
            candidate = {"did": str(record.get("did")),
                         "name": record.get("name") or model_name,
                         "model": record.get("model")}
            best = candidate
            break
        self._wake_helper = best
        return best

    def presence(self, did):
        record = None
        for candidate in self._home_device_records():
            if str(candidate.get("did")) == str(did):
                record = candidate
                break
        if record is None:
            return {"reachable": None, "ip": "", "checked": False}
        ip = record.get("localip") or ""
        if not ip:
            return {"reachable": None, "ip": "", "checked": False}
        reachable = False
        for port in (54321, 6466, 6095, 80):
            try:
                with socket.create_connection((ip, port), timeout=0.7):
                    reachable = True
                    break
            except ConnectionRefusedError:
                # 端口关着但主机在应答 —— 说明已经开机联网
                reachable = True
                break
            except OSError:
                continue
        return {"reachable": reachable, "ip": ip, "checked": True}

    def wake_lan(self, did):
        """Send a Wake-on-LAN magic packet to the device's WiFi MAC.

        Some Xiaomi TV models offer 「网络唤醒 / 远程唤醒」 in their own settings;
        when that is on, the set answers a magic packet even though it dropped off
        the network otherwise.  This path needs no speaker and no Bluetooth, so it
        is the fallback when an account has no Xiaoai device.
        """
        record = None
        for candidate in self._home_device_records():
            if str(candidate.get("did")) == str(did):
                record = candidate
                break
        if record is None:
            return {"ok": False, "message": "\u627e\u4e0d\u5230\u8bbe\u5907"}
        mac = (record.get("mac") or "").replace("-", ":").lower()
        try:
            raw = bytes(int(part, 16) for part in mac.split(":"))
            if len(raw) != 6:
                raise ValueError(mac)
        except ValueError:
            return {"ok": False, "message": "MAC \u5730\u5740\u65e0\u6548: %s" % mac}

        packet = b"\xff" * 6 + raw * 16
        targets = [("255.255.255.255", 9), ("255.255.255.255", 7)]
        ip = record.get("localip") or ""
        if ip:
            targets.append((ip, 9))
        sent = 0
        for host, port in targets:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    sock.sendto(packet, (host, port))
                    sent += 1
            except OSError:
                continue
        log_line("wol %s mac=%s sent=%d" % (did, mac, sent))
        self._devices = None
        self._devices_at = 0.0
        return {"ok": sent > 0, "mac": mac, "sent": sent,
                "message": "" if sent else "\u53d1\u9001\u5931\u8d25"}

    def wake_tv(self, did):
        helper = self.wake_helper()
        if not helper:
            return {"ok": False,
                    "message": "\u6ca1\u6709\u5728\u7ebf\u7684\u5c0f\u7231\u97f3\u7bb1"}
        # 电视的 turn-on 只在 ble-control 服务里；让音箱去执行
        text = "\u6253\u5f00\u7535\u89c6"
        # 唤醒后立即作废缓存，否则界面上永远是旧状态
        self._devices = None
        self._devices_at = 0.0
        self._views.pop(did, None)
        payload = self.client.execute_text_directive(helper["did"], text, True)
        code = payload.get("code", -1) if isinstance(payload, dict) else -1
        log_line("wake_tv %s via speaker %s code=%s" % (did, helper["did"], code))
        return {"ok": cloud.is_success(code), "code": code,
                "speaker": helper["name"],
                "text": text,
                "message": "" if cloud.is_success(code) else ("\u5931\u8d25 (code %s)" % code)}

    def home_status(self):
        """Fault / running / security, as computed by the cloud.

        The server returns one module per (category, device type); items carry
        ``hidden`` and a countdown, so the client only has to label them.
        """
        info = self.rooms()
        home = self._selected_home()
        if home is None:
            return {"total": 0, "groups": []}
        owner = home.get("uid")
        try:
            payload = self.client.home_status(home.get("id"), owner)
        except Exception as exc:                # noqa: BLE001
            log_line("home_status failed: %s" % exc)
            return {"total": 0, "groups": []}

        names = {}
        for record in self._load_devices():
            names[str(record.get("did"))] = record.get("name") or record.get("model") or ""

        groups = []
        total = 0
        for module in payload.get("module_datas") or ():
            name = module.get("name") or ""
            kind = module.get("type") or ""
            devices = []
            for item in (module.get("data") or {}).get("device_list") or ():
                if item.get("hidden"):
                    continue
                did = str(item.get("did") or "")
                countdown = item.get("countdown_value") or ""
                text = ""
                if countdown not in ("", "0"):
                    text = "\u5269\u4f59 %s \u5206\u949f" % countdown
                elif name == "working":
                    text = "\u8fd0\u884c\u4e2d"
                devices.append({"did": did, "model": item.get("model") or "",
                                "name": names.get(did, did), "text": text,
                                "countdown": countdown})
            if not devices:
                continue
            total += len(devices)
            groups.append({
                "name": name,
                "label": labels.zh_status(name),
                "type": kind,
                "type_label": labels.zh_type(kind) if kind else "",
                "count": module.get("count") or len(devices),
                "devices": devices,
            })
        return {"total": total, "home": info.get("home") or "", "groups": groups}

    def rooms(self):
        """Rooms come from ``/v2/homeroom/gethome_merged`` (`roomlist[].dids`)."""
        fresh = (time.time() - (self._rooms_at or 0)) < self.DEVICES_TTL
        if self._rooms is not None and fresh:
            return self._rooms
        info = {"home": "", "rooms": []}
        home = self._selected_home(self._home_records(force=True))
        if home is None:
            self._rooms = info
            return info
        info["home"] = home.get("name") or ""
        self._home_id_value = home.get("id")
        self._home_uid = home.get("uid")      # rename/move need the owner
        self._home_name = home.get("name") or ""
        self._home_record = home              # rename keeps icon/background
        room_of = {}
        for room in home.get("roomlist") or ():
            name = room.get("name") or ""
            dids = room.get("dids") or []
            info["rooms"].append({"id": room.get("id"), "name": name,
                                  "count": len(dids)})
            for did in dids:
                room_of[str(did)] = name
        self._room_of = room_of
        self._rooms = info
        self._rooms_at = time.time()
        return info

    def homes(self):
        homes = self._home_records()
        selected = self._selected_home(homes)
        current_id = str(selected.get("id") or "") if selected else ""
        owned_count = sum(1 for home in homes
                          if int(home.get("shareflag") or 0) == 0)
        result = []
        for home in homes:
            shareflag = int(home.get("shareflag") or 0)
            permit = int(home.get("permit_level") or 0)
            is_owner = shareflag == 0
            result.append({
                "id": str(home.get("id") or ""),
                "name": home.get("name") or "",
                "device_count": len(self._home_dids(home)),
                "room_count": len(home.get("roomlist") or []),
                "is_owner": is_owner,
                "can_rename": is_owner or permit >= 9,
                "can_delete": is_owner and owned_count > 1,
                "shareflag": shareflag,
                "permit_level": permit,
                "current": str(home.get("id") or "") == current_id,
            })
        return {"homes": result, "current": current_id}

    def select_home(self, home_id):
        home = self._home_by_id(home_id, force=True)
        if home is None:
            return {"ok": False, "message": "\u6ca1\u6709\u8fd9\u4e2a\u5bb6\u5ead"}
        self._selected_home_id = str(home.get("id") or "")
        self._selection_loaded = True
        self._save_selected_home_id(self._selected_home_id)
        self._invalidate_home_caches()
        log_line("select home %s (%s)" % (self._selected_home_id,
                                           home.get("name") or ""))
        return {"ok": True, "home_id": self._selected_home_id,
                "name": home.get("name") or "", "message": ""}

    def create_home(self, name):
        clean = (name or "").strip()
        if not clean:
            return {"ok": False, "message": "\u5bb6\u5ead\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        if len(clean) > 41:
            return {"ok": False,
                    "message": "\u5bb6\u5ead\u540d\u592a\u957f\uff08\u2264 41 \u5b57\uff09"}
        homes = self._home_records(force=True)
        owned = sum(1 for home in homes
                    if int(home.get("shareflag") or 0) == 0)
        if owned >= self.MAX_OWNED_HOMES:
            return {"ok": False,
                    "message": "\u5df2\u8fbe\u5230\u6700\u591a %d \u4e2a"
                               "\u81ea\u5efa\u5bb6\u5ead\u7684\u4e0a\u9650"
                               % self.MAX_OWNED_HOMES}
        try:
            payload = self.client.create_home(clean)
        except Exception as exc:                # noqa: BLE001
            log_line("create home failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        new_id = ""
        if isinstance(payload, dict):
            new_id = str(payload.get("id") or payload.get("result")
                         or payload.get("home_id") or "")
        elif payload is not None:
            new_id = str(payload)
        self._invalidate_home_caches(homes=True)
        log_line("create home -> %r: %r" % (clean, payload))
        return {"ok": True, "home_id": str(new_id), "message": ""}

    def delete_home(self, home_id):
        homes = self._home_records(force=True)
        target = None
        for home in homes:
            if str(home.get("id") or "") == str(home_id or ""):
                target = home
                break
        if target is None:
            return {"ok": False, "message": "\u6ca1\u6709\u8fd9\u4e2a\u5bb6\u5ead"}
        if int(target.get("shareflag") or 0) != 0:
            return {"ok": False,
                    "message": "\u53ea\u80fd\u5220\u9664\u81ea\u5df1\u521b\u5efa\u7684\u5bb6\u5ead"}
        owned = [home for home in homes
                 if int(home.get("shareflag") or 0) == 0]
        if len(owned) <= 1:
            return {"ok": False,
                    "message": "\u81f3\u5c11\u4fdd\u7559\u4e00\u4e2a"
                               "\u81ea\u5df1\u521b\u5efa\u7684\u5bb6\u5ead"}
        try:
            payload = self.client.delete_home(target.get("id"),
                                            target.get("uid"))
        except Exception as exc:                # noqa: BLE001
            log_line("delete home failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        if payload is False or (isinstance(payload, dict)
                                and payload.get("affect") == 0):
            return {"ok": False,
                    "message": "\u5220\u9664\u5bb6\u5ead\u88ab\u62d2\u7edd"}
        current_id = str(getattr(self, "_selected_home_id", "") or "")
        remaining = [home for home in homes
                     if str(home.get("id") or "") != str(target.get("id"))]
        if str(target.get("id") or "") == current_id:
            fallback = remaining[0] if remaining else None
            self._selected_home_id = str(fallback.get("id") or "") if fallback else ""
            self._selection_loaded = True
            self._save_selected_home_id(self._selected_home_id)
        self._invalidate_home_caches(homes=True)
        log_line("delete home %s -> %r" % (target.get("id"), payload))
        return {"ok": True, "home_id": str(target.get("id") or ""),
                "current": self._selected_home_id or "", "message": ""}

    def rename_home(self, name, home_id=None):
        clean = (name or "").strip()
        if not clean:
            return {"ok": False,
                    "message": "\u5bb6\u5ead\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        if len(clean) > 41:
            return {"ok": False,
                    "message": "\u5bb6\u5ead\u540d\u592a\u957f\uff08\u2264 41 \u5b57\uff09"}
        if home_id:
            target = self._home_by_id(home_id)
            if target is None:
                target = self._home_by_id(home_id, force=True)
        else:
            target = self._selected_home()
        if target is None:
            return {"ok": False, "message": "\u6ca1\u6709\u8fd9\u4e2a\u5bb6\u5ead"}
        permit = int(target.get("permit_level") or 0)
        if int(target.get("shareflag") or 0) != 0 and permit < 9:
            return {"ok": False,
                    "message": "\u6ca1\u6709\u4fee\u6539\u8fd9\u4e2a\u5bb6\u5ead"
                               "\u540d\u79f0\u7684\u6743\u9650"}
        try:
            payload = self.client.rename_home(
                target.get("id"), target.get("uid"), clean,
                icon=target.get("icon"),
                smart_room_background=target.get("smart_room_background"),
                smart_scene_background=target.get("smart_scene_background"))
        except Exception as exc:                # noqa: BLE001
            log_line("rename home failed: %s" % (exc,))
            return {"ok": False, "message": str(exc)[:160]}
        self._home_name = clean if str(target.get("id") or "") == str(
            getattr(self, "_selected_home_id", "") or "") else self._home_name
        self._invalidate_home_caches(homes=True)
        log_line("rename home %s -> %r: %r"
                 % (target.get("id"), clean, payload))
        return {"ok": True, "home_id": str(target.get("id") or ""),
                "message": ""}

    def add_room(self, name):
        clean = (name or "").strip()
        if not clean:
            return {"ok": False,
                    "message": "\u623f\u95f4\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        if len(clean) > 20:
            return {"ok": False,
                    "message": "\u623f\u95f4\u540d\u592a\u957f\uff08\u2264 20 \u5b57\uff09"}
        home_id = self._home_id()
        try:
            payload = self.client.add_room(self._owner(), home_id, clean)
        except Exception as exc:            # noqa: BLE001
            log_line("add room %r failed: %s" % (clean, exc))
            return {"ok": False, "message": str(exc)[:160]}
        self._rooms_at = 0
        self._homes_at = 0.0
        room_id = ""
        if isinstance(payload, dict):
            # the gateway answers {"roomid": "<room_id>", "did": []}
            room_id = str(payload.get("roomid") or payload.get("id")
                           or payload.get("room_id") or "")
        log_line("add room %r -> %r" % (clean, payload))
        return {"ok": True, "room_id": room_id, "message": ""}

    def delete_room(self, room_id):
        try:
            payload = self.client.delete_rooms([room_id], self._owner())
        except Exception as exc:            # noqa: BLE001
            log_line("delete room %s failed: %s" % (room_id, exc))
            return {"ok": False, "message": str(exc)[:160]}
        self._rooms_at = 0
        self._homes_at = 0.0
        log_line("delete room %s -> %r" % (room_id, payload))
        return {"ok": True, "message": ""}

    def move_device(self, did, room_id):
        try:
            payload = self.client.move_devices_to_room(room_id, [did],
                                                       self._owner())
        except Exception as exc:            # noqa: BLE001
            log_line("move %s -> %s failed: %s" % (did, room_id, exc))
            return {"ok": False, "message": str(exc)[:160]}
        self._rooms_at = 0
        self._homes_at = 0.0
        self._devices_at = 0                 # the device's room label changed
        log_line("move %s -> %s: %r" % (did, room_id, payload))
        return {"ok": True, "message": ""}

    def rename_room(self, room_id, name):
        clean = (name or "").strip()
        if not clean:
            return {"ok": False,
                    "message": "\u623f\u95f4\u540d\u4e0d\u80fd\u4e3a\u7a7a"}
        if len(clean) > 20:
            return {"ok": False,
                    "message": "\u623f\u95f4\u540d\u592a\u957f\uff08\u2264 20 \u5b57\uff09"}
        owner = self._owner()
        try:
            payload = self.client.set_room(owner, room_id, name=clean)
        except Exception as exc:            # noqa: BLE001
            log_line("rename room %s failed: %s" % (room_id, exc))
            return {"ok": False, "message": str(exc)[:160]}
        self._rooms_at = 0                  # chips must show the new name
        self._homes_at = 0.0
        log_line("rename room %s -> %s: %r" % (room_id, clean, payload))
        return {"ok": True, "message": ""}
