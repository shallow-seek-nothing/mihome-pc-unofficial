"""CloudProvider messages and home members."""
import time
from ..domain import member as member_mod, message as message_mod
from .support import log_line

class CloudMessagesMixin:
    MESSAGES_TTL = 20.0


    def messages(self):
        fresh = (time.time() - (getattr(self, "_messages_at", 0) or 0)) < self.MESSAGES_TTL
        if getattr(self, "_messages", None) is not None and fresh:
            return self._messages
        try:
            payload = self.client.messages()
        except Exception as exc:            # noqa: BLE001 - badge must not break the UI
            log_line("messages failed: %s" % (exc,))
            payload = {}
        names = {}
        for record in self._load_devices():
            names[str(record.get("did"))] = (record.get("name")
                                              or record.get("model") or "")
        home_of, home_lookup = self._home_maps()
        data = message_mod.normalise(payload, names, home_of=home_of,
                                     home_lookup=home_lookup)
        self._messages = data
        self._messages_at = time.time()
        return data

    def refresh_messages(self):
        self._messages_at = 0
        return self.messages()

    def device_messages(self, did, limit=20):
        try:
            payload = self.client.device_messages(did, limit=limit)
        except Exception as exc:            # noqa: BLE001
            log_line("device messages %s failed: %s" % (did, exc))
            return {"messages": [], "types": [], "unread": 0}
        names = {}
        for record in self._load_devices():
            names[str(record.get("did"))] = (record.get("name")
                                              or record.get("model") or "")
        home_of, home_lookup = self._home_maps()
        return message_mod.normalise(payload, names, home_of=home_of,
                                     home_lookup=home_lookup)

    def members(self):
        home_id = self._home_id()
        try:
            payload = self.client.home_members(home_id)
        except Exception as exc:            # noqa: BLE001 - sharing view is optional
            log_line("member list failed: %s" % (exc,))
            return {"members": [], "count": 0}
        return member_mod.normalise(payload, getattr(self, "_home_uid", None))

    def mark_messages_read(self):
        current = self.messages()
        by_did, by_id = self._home_maps()
        current_home = self._home_id()
        current_owner = getattr(self, "_home_uid", None) or getattr(
            self.credentials, "user_id", None)
        groups = {}
        for item in current["messages"]:
            did = item.get("did")
            if not did:
                continue
            home_id = item.get("home_id") or ""
            owner = item.get("home_owner") or 0
            ref = by_did.get(did)
            if ref:
                home_id = home_id or ref.get("id") or ""
                owner = owner or ref.get("owner_uid") or 0
            if home_id and not owner:
                ref = by_id.get(str(home_id)) or {}
                owner = ref.get("owner_uid") or 0
            if not home_id:
                home_id = current_home or 0
                owner = owner or current_owner or 0
            key = (str(home_id or 0), str(owner or 0))
            group = groups.setdefault(key, {"home_id": home_id,
                                            "owner": owner, "dids": []})
            group["dids"].append(str(did))
        if not groups:
            return {"ok": False,
                    "message": "\u6ca1\u6709\u53ef\u5b9a\u4f4d\u7684\u8bbe\u5907\u6d88\u606f"}
        ok = True
        marked = 0
        for group in groups.values():
            dids = sorted(set(group["dids"]))
            marked += len(dids)
            try:
                payload = self.client.mark_messages_read(
                    dids, group["home_id"] or 0, group["owner"] or 0)
            except Exception as exc:        # noqa: BLE001
                log_line("mark read home=%s failed: %s"
                         % (group["home_id"], exc))
                ok = False
                continue
            if not payload:
                ok = False
            log_line("mark read home=%s %r -> %r"
                     % (group["home_id"], dids, payload))
        self._messages_at = 0
        message = "" if ok else "\u90e8\u5206\u6d88\u606f\u6807\u8bb0\u5931\u8d25"
        return {"ok": ok, "message": message, "marked": marked}

    def delete_message(self, msg_id):
        current = self.messages()
        target = None
        for item in current["messages"]:
            if item["id"] == str(msg_id):
                target = item
        if target is None:
            return {"ok": False, "message": "\u6ca1\u6709\u8fd9\u6761\u6d88\u606f"}
        try:
            payload = self.client.delete_message(msg_id, target["type"],
                                                 target["did"])
        except Exception as exc:            # noqa: BLE001
            log_line("delete message %s failed: %s" % (msg_id, exc))
            return {"ok": False, "message": str(exc)[:160]}
        self._messages_at = 0
        log_line("delete message %s -> %r" % (msg_id, payload))
        return {"ok": payload is not False, "message": ""}
