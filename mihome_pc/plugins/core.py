"""Core plugin: read-only metadata, plugin manifest and optional-plugin manager."""
from ..kernel import ApiProblem, Plugin
from ..plugin_manager import PluginManagerError


class CorePlugin(Plugin):
    id = "core"
    name = "内核与元数据"
    version = "1.0.0"
    description = "版本/数据目录/插件清单与可选插件安装启用；其它内置插件依赖它。"
    requires = ()

    def setup(self, api):
        api.get("/api/meta", self.meta)
        api.get("/api/plugins", self.plugins)
        api.post("/api/plugins/manage", self.manage_plugin)

    def meta(self, request):
        return request.provider.meta()

    @staticmethod
    def _manager(request):
        manager = request.plugin_manager
        if manager is None:
            raise ApiProblem(503, {"error": "plugin manager unavailable"})
        return manager

    def plugins(self, request):
        manager = self._manager(request)
        overview = manager.overview()
        manifest = request.plugin_manifest()
        return {
            "plugins": manifest,
            "count": len(manifest),
            "optional_desktop_plugins": overview["desktop"],
            "optional_tool_plugins": overview["tools"],
            "optional_plugins_default": "not_installed_not_enabled",
        }

    def manage_plugin(self, request):
        manager = self._manager(request)
        pid = request.body.get("id")
        action = request.body.get("action")
        if not isinstance(pid, str) or not pid:
            raise ApiProblem(400, {"error": "plugin id required",
                                   "code": "invalid_argument"})
        handlers = {
            "install": manager.install,
            "uninstall": manager.uninstall,
            "enable": manager.enable,
            "disable": manager.disable,
        }
        handler = handlers.get(action)
        if handler is None:
            raise ApiProblem(400, {
                "error": "action must be install/uninstall/enable/disable",
                "code": "invalid_argument",
            })
        try:
            info = handler(pid)
        except PluginManagerError as exc:
            raise ApiProblem(exc.status, {"error": str(exc),
                                          "code": exc.code})
        return {"ok": True, "plugin": info}
