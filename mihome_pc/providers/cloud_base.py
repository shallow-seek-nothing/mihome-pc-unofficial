"""CloudProvider core: session, token refresh, home caches and selection."""
import json
import os
import threading
import time
from ..xiaomi import auth, cloud
from .support import _data_dir, _session, log_line

class CloudBaseMixin:
    HOMES_TTL = 20.0


    def __init__(self, credentials, client=None, credentials_path=None,
                 refresher=None):
        self.credentials = credentials
        self.credentials_path = credentials_path
        self._refresher = refresher or auth.refresh_service_token
        self._refresh_lock = threading.Lock()
        self.client = client or cloud.CloudClient(
            _session(credentials),
            token_refresher=self._refresh_service_token)
        self._devices = None
        self._views = {}
        self._states = {}
        self._availability = {}      # did -> evaluator (loaded lazily)
        # last device-side report time per property (``updateTime``), so the UI
        # can say "this value is 11 hours old" instead of pretending it is live
        self._state_at = {}
        self._rooms = None
        self._rooms_at = 0.0
        self._room_of = {}
        self._wake_helper = None
        self._devices_at = 0.0
        self._devices_warning = ""
        # Homes are listed account-wide, but switching is a local choice (the
        # official app stores it in SharedPreferences and never calls a
        # "switch home" API).  Persist it per account in our data directory.
        self._homes = None
        self._homes_at = 0.0
        self._selected_home_id = None
        self._selection_loaded = False
        self._home_id_value = None
        self._home_name = ""
        self._home_uid = None
        self._home_record = None
        self._scenes = None
        self._scenes_at = 0.0
        self._quick_entries = None
        self._quick_entries_at = 0.0

    def status(self):
        return {"logged_in": True, "demo": False,
                "user_id": self.credentials.user_id,
                "base_url": self.client.base_url}

    def _refresh_service_token(self):
        """Renew the short-lived serviceToken from the long-lived passToken.

        Called by :class:`CloudClient` when a call answers 426
        ``SERVICETOKEN_EXPIRED``.  The new token is written back to the
        credentials file so the handler's watcher and later runs stay in sync.
        If another process already replaced the file, adopt that copy instead
        of refreshing our stale one.
        """
        with self._refresh_lock:
            stored = None
            if self.credentials_path:
                try:
                    stored = auth.load_credentials(self.credentials_path)
                except (OSError, ValueError, AttributeError):
                    stored = None
            if (stored is not None and stored.service_token
                    and stored.service_token != self.credentials.service_token):
                refreshed = stored
            else:
                refreshed = self._refresher(self.credentials)
                if self.credentials_path:
                    auth.save_credentials(refreshed, self.credentials_path)
            self.credentials = refreshed
            session = getattr(self.client, "session", None)
            if session is not None:
                session.service_token = refreshed.service_token
                if refreshed.ssecurity:
                    session.ssecurity = refreshed.ssecurity
                session.sid = getattr(refreshed, "sid", "") or session.sid
            log_line("serviceToken renewed after expiry")
            return refreshed

    def _selection_path(self):
        return os.path.join(_data_dir(), "selected_home.json")

    def _load_selected_home_id(self):
        if self._selection_loaded:
            return self._selected_home_id
        self._selection_loaded = True
        try:
            with open(self._selection_path(), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        user_id = str(getattr(self.credentials, "user_id", "") or "")
        if str(data.get("user_id") or "") != user_id:
            return None
        self._selected_home_id = str(data.get("home_id") or "") or None
        return self._selected_home_id

    def _save_selected_home_id(self, home_id):
        path = self._selection_path()
        try:
            directory = os.path.dirname(path)
            if directory and not os.path.isdir(directory):
                os.makedirs(directory)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"user_id": str(getattr(self.credentials, "user_id", "") or ""),
                           "home_id": str(home_id or "")},
                          handle, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as exc:
            log_line("save selected home failed: %s" % (exc,))

    def _home_records(self, force=False):
        fresh = (time.time() - (self._homes_at or 0)) < self.HOMES_TTL
        if self._homes is not None and fresh and not force:
            return self._homes
        try:
            payload = self.client.homes() or {}
        except Exception as exc:                # noqa: BLE001
            log_line("home list failed: %s" % (exc,))
            return self._homes if self._homes is not None else []
        homes = payload.get("homelist") if isinstance(payload, dict) else []
        if not isinstance(homes, list):
            homes = []
        self._homes = homes
        self._homes_at = time.time()
        return homes

    def _selected_home(self, homes=None):
        homes = self._home_records() if homes is None else homes
        if not homes:
            return None
        selected = self._load_selected_home_id()
        for home in homes:
            if str(home.get("id") or "") == str(selected or ""):
                self._selected_home_id = str(home.get("id") or "")
                return home
        home = homes[0]
        self._selected_home_id = str(home.get("id") or "")
        return home

    def _home_by_id(self, home_id, force=False):
        wanted = str(home_id or "")
        for home in self._home_records(force=force):
            if str(home.get("id") or "") == wanted:
                return home
        return None

    @staticmethod
    def _home_dids(home):
        """Union of a home's top-level dids and all room dids."""
        dids = set()
        for value in (home.get("dids") or []):
            if value:
                dids.add(str(value))
        for room in (home.get("roomlist") or []):
            if not isinstance(room, dict):
                continue
            for value in (room.get("dids") or []):
                if value:
                    dids.add(str(value))
        return dids

    def _home_membership_maps(self):
        """did -> home label/id and room name, for every home in the account."""
        home_by_did = {}
        room_by_did = {}
        for home in self._home_records():
            info = {"home_id": str(home.get("id") or ""),
                    "home_name": home.get("name") or ""}
            for room in (home.get("roomlist") or []):
                if not isinstance(room, dict):
                    continue
                room_name = room.get("name") or ""
                for value in (room.get("dids") or []):
                    if not value:
                        continue
                    did = str(value)
                    home_by_did.setdefault(did, info)
                    if room_name:
                        room_by_did.setdefault(did, room_name)
            for did in self._home_dids(home):
                home_by_did.setdefault(did, info)
        return home_by_did, room_by_did

    def _home_device_records(self):
        home = self._selected_home()
        if home is None:
            return []
        allowed = self._home_dids(home)
        return [record for record in self._load_devices()
                if str(record.get("did")) in allowed]

    def _favorite_device_records(self):
        """Pinned records from every home (a superset of the current home)."""
        dids = {str(value) for value in (self.favorites().get("dids") or [])}
        if not dids:
            return []
        return [record for record in self._load_devices()
                if str(record.get("did")) in dids]

    def _invalidate_home_caches(self, homes=False):
        self._rooms = None
        self._rooms_at = 0.0
        self._room_of = {}
        self._home_id_value = None
        self._home_name = ""
        self._home_uid = None
        self._home_record = None
        self._scenes = None
        self._scenes_at = 0.0
        self._messages_at = 0
        self._wake_helper = None
        if homes:
            self._homes = None
            self._homes_at = 0.0
