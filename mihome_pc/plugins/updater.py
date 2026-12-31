"""Version display and self-update plugin."""

from .. import VERSION
from ..kernel import ApiProblem, Plugin
from ..update import UpdateError


class UpdatePlugin(Plugin):
    id = "update"
    name = "版本与更新"
    version = "1.0.0"
    description = "显示版本、检查更新、查看更新内容、下载校验并自动重启安装。"
    requires = ("core",)

    def setup(self, api):
        api.get("/api/update/status", self.status)
        api.post("/api/update/check", self.check)
        api.post("/api/update/install", self.install)
        api.post("/api/update/ack", self.ack)

    def _manager(self, request):
        manager = request.update_manager
        if manager is None:
            raise ApiProblem(503, {"error": "更新服务不可用"})
        return manager

    def status(self, request):
        payload = self._manager(request).snapshot()
        payload.setdefault("current_version", VERSION)
        return payload

    def check(self, request):
        manager = self._manager(request)
        force = bool((request.body or {}).get("force"))
        return manager.check(force=force)

    def install(self, request):
        try:
            return self._manager(request).start_install()
        except UpdateError as exc:
            raise ApiProblem(400, {"error": str(exc)})

    def ack(self, request):
        return self._manager(request).acknowledge()
