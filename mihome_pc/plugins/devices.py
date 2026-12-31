"""Device cards, properties, actions and device metadata plugin."""

from ..kernel import ApiProblem, Plugin


class DevicesPlugin(Plugin):
    id = "devices"
    name = "设备与控制"
    version = "1.0.0"
    description = "设备列表/详情、状态刷新、属性写入、动作、配网唤醒辅助、改名。"
    requires = ("core",)

    def setup(self, api):
        api.get("/api/devices", self.list)
        api.get("/api/quick-actions", self.quick_actions)
        api.get("/api/states", self.states)
        api.get("/api/device", self.view)
        api.get("/api/availability", self.availability)
        api.get("/api/presence", self.presence)
        api.get("/api/home-status", self.home_status)
        api.get("/api/device/info", self.device_info)
        api.post("/api/set", self.set_property)
        api.post("/api/wol", self.wol)
        api.post("/api/wake-tv", self.wake_tv)
        api.post("/api/action", self.action)
        api.post("/api/device/rename", self.rename)
        api.post("/api/refresh", self.refresh)

    def list(self, request):
        provider = request.provider
        payload = provider.rooms()
        payload["devices"] = provider.devices()
        homes = provider.homes()
        payload["homes"] = homes.get("homes") or []
        payload["home_id"] = homes.get("current") or ""
        # All-home stars for the common page; ``devices`` above remains
        # filtered to the selected home exactly as before.
        getter = getattr(provider, "favorite_devices", None)
        payload["favorite_devices"] = getter() if getter else []
        warning_getter = getattr(provider, "devices_warning", None)
        warning = warning_getter() if warning_getter else ""
        if warning:
            payload["devices_warning"] = warning
        return payload

    def quick_actions(self, request):
        return request.provider.quick_actions()

    def states(self, request):
        provider = request.provider
        refresh = getattr(provider, "refresh_states", None)
        return {"states": refresh() if refresh else {}}

    def view(self, request):
        did = request.query.get("did")
        if not did:
            raise ApiProblem(400, {"error": "did required"})
        provider = request.provider
        payload = provider.view(did)
        payload["availability"] = provider.availability(did)
        return payload

    def availability(self, request):
        return {"availability": request.provider.availability(
            request.query.get("did"))}

    def presence(self, request):
        return request.provider.presence(request.query.get("did") or "")

    def home_status(self, request):
        return request.provider.home_status()

    def device_info(self, request):
        did = request.query.get("did")
        if not did:
            raise ApiProblem(400, {"error": "did required"})
        return request.provider.device_info(did)

    def set_property(self, request):
        body = request.body
        did, siid, piid = body.get("did"), body.get("siid"), body.get("piid")
        if did is None or siid is None or piid is None:
            raise ApiProblem(400, {"error": "did/siid/piid required"})
        return request.provider.set_property(
            did, int(siid), int(piid), body.get("value"))

    def wol(self, request):
        did = request.body.get("did")
        if not did:
            raise ApiProblem(400, {"error": "did required"})
        return request.provider.wake_lan(did)

    def wake_tv(self, request):
        did = request.body.get("did")
        if not did:
            raise ApiProblem(400, {"error": "did required"})
        return request.provider.wake_tv(did)

    def action(self, request):
        body = request.body
        did, siid, aiid = body.get("did"), body.get("siid"), body.get("aiid")
        if did is None or siid is None or aiid is None:
            raise ApiProblem(400, {"error": "did/siid/aiid required"})
        return request.provider.run_action(
            did, int(siid), int(aiid), inputs=body.get("inputs"))

    def rename(self, request):
        body = request.body
        did, name = body.get("did"), body.get("name")
        if not did or name is None:
            raise ApiProblem(400, {"error": "did/name required"})
        return request.provider.rename_device(str(did), name)

    def refresh(self, request):
        did = request.body.get("did")
        provider = request.provider
        refresh = getattr(provider, "refresh_state", None)
        if refresh is None:
            return {"state": provider.view(did).get("state") or {}}
        return {"state": refresh(did)}
