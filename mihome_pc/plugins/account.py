"""Account and QR-login plugin."""

from ..kernel import ApiProblem, Plugin, RawResponse


def _web():
    from ..web import server
    return server


class AccountPlugin(Plugin):
    id = "account"
    name = "账号与登录"
    version = "1.0.0"
    description = "登录状态、扫码登录/二维码、退出登录。"
    requires = ("core",)

    def setup(self, api):
        api.get("/api/status", self.status)
        api.get("/api/qr", self.qr_start)
        api.get("/api/qr/status", self.qr_status)
        api.get("/api/qr/image", self.qr_image)
        api.post("/api/logout", self.logout)

    def status(self, request):
        provider = request.provider
        payload = provider.status()
        payload["provider"] = request.provider_name
        health = request.credentials_status()
        payload["credentials"] = health["credentials"]
        if payload.get("demo") and health.get("credentials_error"):
            payload["credentials_error"] = health["credentials_error"]
        payload["login"] = request.login_flow.status() if request.login_flow else None
        payload["version"] = _web()._app_version()
        payload["credential_protection"] = request.credential_protection()
        return payload

    def qr_start(self, request):
        if request.login_flow is None:
            raise ApiProblem(400, {"error": "login not available"})
        request.login_flow.start()
        return request.login_flow.status()

    def qr_status(self, request):
        return request.login_flow.status() if request.login_flow else {"state": "idle"}

    def qr_image(self, request):
        if request.login_flow is None or not request.login_flow.qr_png:
            raise ApiProblem(404, {"error": "no image"})
        return RawResponse(request.login_flow.qr_png, "image/png")

    def logout(self, request):
        return request.logout()
