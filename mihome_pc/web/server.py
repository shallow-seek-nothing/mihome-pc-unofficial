"""Zero-dependency HTTP server + JSON API for the local web UI.

Design constraints that shaped this file:

* **Python 3.8 / stdlib only** -- ``http.server.ThreadingHTTPServer`` is enough
  for a handful of local requests; no framework, no WSGI server.
* **The UI is a browser tab (or a ``--app`` window)**, so the server must serve
  both static assets and JSON from one origin.  That kills CORS entirely.
* **Two data providers.**  ``DemoProvider`` renders from the spec fixtures so
  the UI can be developed and tested without an account; ``CloudProvider``
  talks to the real gateway.

Routing is intentionally not in this file anymore.  ``create_server`` builds a
``PluginRegistry`` from the built-in capability plugins; the HTTP handler only
checks local-origin policy, serves static files and dispatches one JSON route.
The Provider data adapters now live in ``mihome_pc.providers`` and are
re-exported here for compatibility with rc.1-era imports and tests.
"""
import json
import ntpath
import os
import re
import signal
import sys
import threading
import time
import traceback

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from .. import logs
from ..netutil import is_loopback_host
from ..domain import availability
from ..domain import labels
from ..domain import limits
from ..domain import model
from ..domain import model as model_mod
from ..domain import plugin_text
from ..domain import scene as scene_mod
from ..domain import timer as timer_mod
from ..domain import automation as automation_mod
from ..domain import message as message_mod
from ..domain import member as member_mod
from ..domain import favorites as favorites_mod
from ..domain import quick as quick_mod
from ..xiaomi import appconfig, auth, cloud, spec as spec_mod
import contextlib

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "static")
# POST body 上限：这个接口只接几十字节的 JSON，1 MiB 已经很宽松
MAX_BODY_BYTES = 1024 * 1024


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


# --------------------------------------------------------------------------
# providers (moved to mihome_pc/providers; re-exported for compatibility)
# --------------------------------------------------------------------------
from ..providers.base import Provider
from ..providers.demo import DemoProvider
from ..providers.cloud import CloudProvider
from ..providers.support import (
    FIXTURE_DIR, _app_version, _newest_seen, _parse_actions,
    _plugin_text_count, _scene_result, _session, _spec_cache_dir,
    build_action_args, load_availability, load_availability_evaluator,
    log_line, plugin_coverage, validate_write,
)


def _data_dir():
    """Single source of truth: the CLI's resolver.

    This used to duplicate the logic and therefore disagreed with ``cli`` about
    where credentials/availability/specs live -- the web UI then silently saw no
    rules while the CLI wrote them somewhere else.
    """
    from ..cli import data_dir
    return data_dir()


# --------------------------------------------------------------------------
# QR login state machine (for the web UI)
# --------------------------------------------------------------------------

class LoginFlow:
    """Drives a QR login in the background so the page can poll for status."""

    def __init__(self, credentials_path):
        self.credentials_path = credentials_path
        self.state = "idle"          # idle|waiting|ok|error
        self.message = ""
        self.qr_png = None
        self.qr_url = None
        self._login = None
        self._thread = None
        self._generation = 0         # 作废「退出登录/重开弹窗」之前的扫码线程
        # 「读 generation 再写凭据」必须是原子的：否则退出登录删掉文件之后，
        # 一条已经过了检查的扫码线程仍会把它写回来，用户会莫名又被登录。
        self._guard = threading.Lock()
        self.credentials = None

    def start(self):
        with self._guard:
            if self.state == "waiting":
                return self.state
            self.state = "waiting"
            self.message = ""
            self.qr_png = None
            self.qr_url = None
            self.credentials = None
            self._generation += 1
            generation = self._generation
        self._thread = threading.Thread(target=self._run, args=(generation,))
        self._thread.daemon = True
        self._thread.start()
        return self.state

    def reset(self):
        """Forget the finished login (used by logout / a fresh QR request).

        Bumps the generation so a scan that is still in flight cannot write
        credentials *after* the user logged out.  Takes the same lock the scan
        thread holds while it writes, so a scan that is already past its check
        finishes first and its file is then removed by the caller.
        """
        with self._guard:
            self._generation += 1
            self.state = "idle"
            self.message = ""
            self.qr_png = None
            self.qr_url = None
            self.credentials = None
            self._login = None
        return self.state

    def _run(self, generation):
        try:
            login = _new_login()
            self._login = login
            qr_url, _lp, _lu = login.request_qr()
            self.qr_url = qr_url
            png = _fetch_image(login, qr_url)
            if generation != self._generation:
                return
            self.qr_png = png
            credentials = login.wait_for_scan(timeout=300)
            with self._guard:
                if generation != self._generation:
                    return             # logged out / restarted meanwhile
                auth.save_credentials(credentials, self.credentials_path)
                self.credentials = credentials
                self.state = "ok"
                self.message = "logged in"
        except Exception as exc:                   # noqa: BLE001 - surfaced to the page
            if generation != self._generation:
                return
            self.state = "error"
            # 只告诉页面错误类型：异常文本可能带 passToken / ticket / 响应体，
            # 而 /api/status 是不鉴权的（只限本机页面），不能把它当信使用。
            if isinstance(exc, auth.LoginTimeout):
                self.message = "LoginTimeout: 扫码登录超时，请重试"
            else:
                self.message = "%s: 登录失败（详情见日志）" % type(exc).__name__
            log_line("login failed: %s" % type(exc).__name__)

    def status(self):
        return {"state": self.state, "message": self.message,
                "has_image": bool(self.qr_png)}


def _new_login():
    """Use the 11.10.703 CN sid while keeping old test doubles/signatures."""
    import inspect
    try:
        parameters = inspect.signature(auth.QrLogin).parameters.values()
        accepts_sid = any(p.name == "sid" or p.kind == inspect.Parameter.VAR_KEYWORD
                          for p in parameters)
    except (TypeError, ValueError):
        accepts_sid = False
    if accepts_sid:
        return auth.QrLogin(qr_size=400, sid=getattr(auth, "SID_CN", "mijia"))
    login = auth.QrLogin(qr_size=400)
    with contextlib.suppress(Exception):
        login.sid = getattr(auth, "SID_CN", "mijia")
    return login


def _fetch_image(login, url):
    try:
        response = login.transport._opener.open(url, timeout=20)
        return response.read()
    except Exception:                              # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    server_version = "mihome-pc/0.1"

    # 每个请求一个短 id：日志、响应头 X-Request-Id、错误 JSON 三处同值，
    # 用户截图或复制弹框内容时，开发能直接在日志里定位这一次请求。
    request_id = ""
    _status_sent = 0

    # injected by AppServer
    provider_state = None      # {"provider", "stamp", "follow", "lock"}
    login_flow = None

    @property
    def provider(self):
        """Current provider, swapping in the cloud one once a login lands.

        ``follow`` says "this server owns the provider and keeps watching the
        credentials file"; tests pass an explicit provider and leave it False,
        so they never touch the network.

        Issue #1 (2026-11-24): this used ``stamp is None`` to mean "do not
        follow", but a *fresh install* has no credentials file, so its stamp is
        ``None`` too.  The first QR login therefore wrote the file while the
        property kept returning the demo provider forever -- users had to
        restart the process even though the docs promised otherwise.  Now the
        intent is a separate boolean and ``None`` only means "file absent".
        """
        state = self.provider_state
        if state is None:
            return DemoProvider()
        if not state.get("follow"):
            return state["provider"]
        stamp = _credentials_stamp(self.credentials_path)
        if stamp == state.get("stamp"):
            return state["provider"]
        lock = state.get("lock")
        with lock:            # two requests can notice the change at once
            stamp = _credentials_stamp(self.credentials_path)
            if stamp == state.get("stamp"):
                return state["provider"]
            provider = make_provider(self.credentials_path)
            state["provider"] = provider
            state["stamp"] = stamp
            log_line("provider -> %s (credentials %s)" % (
                "demo" if getattr(provider, "demo", True) else "cloud",
                "present" if stamp is not None else "absent"))
        sync_plugins_in_background(provider)
        return provider
    quiet = True

    def log_message(self, fmt, *args):            # noqa: A003 - stdlib signature
        if not self.quiet:
            BaseHTTPRequestHandler.log_message(self, fmt, *args)

    # -- helpers -------------------------------------------------------
    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._status_sent = status
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Request-Id", self.request_id or "-")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def _json(self, payload, status=200):
        if status >= 400 and isinstance(payload, dict) and "error" in payload:
            # 错误响应统一带上 request_id：弹框里展示它，用户一贴就能对上日志。
            payload = dict(payload)
            payload.setdefault("request_id", self.request_id or "-")
            log_line("api %s %s -> %d: %s" % (
                self.command, self.path.split("?")[0], status, payload.get("error")),
                "warning")
        self._send(status, json.dumps(payload, ensure_ascii=False))

    # -- account -------------------------------------------------------
    def _logout(self):
        """Drop the stored credentials and go back to demo data.

        Only this app's own file is touched: the account is the same one the
        phone's Mi Home app uses, and revoking the passToken server-side would
        sign the user out there too.  Every later request sees the file gone
        (see ``provider``) and swaps back to the demo provider on its own.
        """
        path = self.credentials_path
        state = self.provider_state
        # 先作废进行中的扫码（它会等写凭据的那把锁），再删文件：
        # 顺序反过来时，刚过检查的扫码线程会把文件重新写出来。
        if self.login_flow is not None:
            self.login_flow.reset()          # a scan in flight must not log back in
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            log_line("logout: cannot remove credentials: %s" % (exc,))
            return {"ok": False, "demo": False,
                    "error": "无法删除凭据文件：%s" % (getattr(exc, "strerror", None) or exc)}
        if state is not None and state.get("follow"):
            with state["lock"]:
                state["provider"] = DemoProvider()
                state["stamp"] = _credentials_stamp(path)
        log_line("logout: credentials removed")
        return {"ok": True, "demo": True}

    def _credentials_status(self):
        """Safe account-plugin view: presence/readability only, never tokens."""
        path = self.credentials_path
        present = _credentials_stamp(path) is not None
        error = ""
        if present and self.provider.demo:
            try:
                auth.load_credentials(path)
            except (OSError, ValueError, AttributeError) as exc:
                log_line("status: credentials unreadable: %s" % (exc,))
                error = ("凭据文件无法读取（%s），请重新扫码登录"
                         % type(exc).__name__)
        return {"credentials": present, "credentials_error": error}

    def _static(self, relative):
        """只能读 STATIC_DIR 里的文件。

        这个服务没有鉴权，路径必须自己守住：只拒绝 `..` 不够，因为 Windows 上
        `os.path.join(root, 'C:/x')` 会丢掉 root（带盘符的第二段被当成绝对路径）。
        所以：先解码一次 → 拒绝所有绝对/盘符/UNC/NUL 形式 → 最后用 realpath + commonpath
        确认结果确实在目录内（进程符号链接 / junction 也绕不过去）。
        """
        root = os.path.realpath(STATIC_DIR)
        try:
            safe = unquote(relative, errors="strict").replace("\\", "/")
        except (UnicodeDecodeError, ValueError):
            self._json({"error": "bad path"}, 400)
            return
        if not safe:
            safe = "index.html"
        # ntpath.splitdrive 在 POSIX 上也能识别 `C:` / `\\\\host\\share`
        invalid = ("\x00" in safe or safe.startswith("/")
                   or bool(ntpath.splitdrive(safe)[0]) or os.path.isabs(safe))
        if invalid:
            self._json({"error": "bad path"}, 400)
            return
        path = os.path.realpath(os.path.join(root, safe))
        try:
            contained = os.path.commonpath([root, path]) == root
        except ValueError:            # 跨盘符会抛这个，直接当拒绝
            contained = False
        if not contained:
            self._json({"error": "bad path"}, 400)
            return
        if not os.path.isfile(path):
            self._json({"error": "not found", "path": safe}, 404)
            return
        ext = os.path.splitext(path)[1].lower()
        with open(path, "rb") as handle:
            self._send(200, handle.read(), CONTENT_TYPES.get(ext, "application/octet-stream"))

    # -- request validation -------------------------------------------
    @staticmethod
    def _parse_host(value):
        """'[::1]:8080' -> ('::1', '8080')、'127.0.0.1' -> ('127.0.0.1', '')。"""
        text = (value or "").strip()
        if not text or "@" in text or "/" in text or "\\" in text:
            return None
        if text.startswith("["):
            end = text.find("]")
            if end < 0:
                return None
            name = text[1:end]
            rest = text[end + 1:]
            if rest and not rest.startswith(":"):
                return None
            port = rest[1:] if rest else ""
        else:
            if text.count(":") > 1:      # 不带括号的 IPv6 不合法
                return None
            name, _sep, port = text.partition(":")
        if port and not port.isdigit():
            return None
        if not name:
            return None
        return name, port

    @staticmethod
    def _is_loopback_name(name):
        return is_loopback_host(name)

    def _reject(self, status, message):
        self._json({"error": message}, status)
        return False

    def _request_allowed(self, write=False):
        """只对本机页面开放。

        这个服务没有鉴权，只绑 127.0.0.1；但浏览器里的其他站点仍可以
        通过 DNS rebinding 或跳过 CORS 的简单请求去碰它，不能只靠绑定地址。
        Host / Origin / Sec-Fetch-Site 三道校验就是为了把它关在本页面里。
        """
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1:
            return self._reject(403, "bad Host")
        parsed = self._parse_host(hosts[0])
        if parsed is None:
            return self._reject(403, "bad Host")
        host_name, host_port = parsed
        listen_port = self.server.server_address[1]
        if host_port and int(host_port) != listen_port:
            return self._reject(403, "bad Host")
        if not self._is_loopback_name(host_name):
            return self._reject(403, "bad Host")

        origins = self.headers.get_all("Origin") or []
        if len(origins) > 1:
            return self._reject(403, "bad Origin")
        if origins:
            origin = origins[0].strip()
            if origin.lower() == "null":
                return self._reject(403, "bad Origin")
            # `urlsplit` 与 `.port` 都会对恶意输入抛 ValueError
            # （`http://[::1`、`http://h:bad`、`http://h:99999`），这里必须当拒绝，
            # 不能让它变成一个断开的连接（那样反而看不出是被拒绝还是出错）。
            try:
                parts = urlsplit(origin)
                origin_host = (parts.hostname or "").lower()
                origin_port = parts.port or 80
            except ValueError:
                return self._reject(403, "bad Origin")
            if parts.scheme != "http" or parts.username or parts.password:
                return self._reject(403, "bad Origin")
            if parts.path not in ("", "/") or parts.query or parts.fragment:
                return self._reject(403, "bad Origin")
            if origin_host != host_name.lower():
                return self._reject(403, "bad Origin")
            if origin_port != listen_port:
                return self._reject(403, "bad Origin")

        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site and site not in ("same-origin", "none"):
            return self._reject(403, "cross-site request")
        return True

    def _read_json(self):
        """读 POST body：返回 (data, None) 或 (None, (status, message))。

        严格的理由：这个接口能改设备状态，不能接受一个恰好
        长得像表单的跨站请求（`text/plain` 能免预检）。
        """
        if self.headers.get("Transfer-Encoding"):
            return None, (400, "unsupported Transfer-Encoding")
        # 类型校验必须在所有 Content-Length 提前返回之前：
        # 否则「无 Content-Length + text/plain」会从“没有 body”那个分支漏过去。
        media = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if media != "application/json":
            return None, (415, "Content-Type must be application/json")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return {}, None
        raw_length = raw_length.strip()
        if not raw_length.isdigit():
            return None, (400, "bad Content-Length")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            return None, (413, "body too large")
        if length == 0:
            return {}, None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, (400, "bad JSON body")
        if not isinstance(data, dict):
            return None, (400, "JSON body must be an object")
        return data, None

    # -- routes --------------------------------------------------------
    def do_GET(self):                              # noqa: N802 - stdlib signature
        self._serve("GET", self._handle_get)

    def do_POST(self):                             # noqa: N802 - stdlib signature
        self._serve("POST", self._handle_post)

    def _serve(self, method, route):
        """一次请求的公共外壳：请求 id、访问日志、耗时、未捕获异常。"""
        self.request_id = logs.new_request_id()
        self._status_sent = 0
        started = time.time()
        with logs.request_scope(self.request_id):
            try:
                route()
            except (BrokenPipeError, ConnectionResetError):
                raise
            except Exception:
                log_line("unhandled %s %s\n%s"
                         % (method, self.path.split("?")[0], traceback.format_exc()),
                         "error")
                with contextlib.suppress(Exception):
                    if not self._status_sent:
                        self._json({"error": "internal error", "request_id": self.request_id}, 500)
                raise
            finally:
                elapsed = int((time.time() - started) * 1000)
                status = self._status_sent or 0
                target = self.path.split("?")[0]
                level = "debug" if target.startswith("/static/") or target == "/" else "info"
                if status >= 500:
                    level = "error"
                elif status >= 400:
                    level = "warning"
                log_line("%s %s -> %s in %dms client=%s"
                         % (method, target, status or "-", elapsed,
                            self._client_source()), level)

    def _client_source(self):
        """Audit hint: caller-supplied ``X-Mihome-Client`` header (not auth).

        Only a short safe token is kept so a malformed header cannot inject
        log lines.  Browser/other clients default to ``web``.
        """
        raw = (self.headers.get("X-Mihome-Client") or "").strip()
        if raw and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", raw):
            return raw
        return "web"

    def _api_dispatch(self, method, path, query, body):
        """Route one /api request through the configured plugin registry."""
        from ..kernel import ApiProblem, JsonResponse, RawResponse, Request
        route = self.server.plugins.route(method, path)
        if route is None:
            self._json({"error": "not found"}, 404)
            return
        try:
            request = Request(self, method, path, query, body,
                              route_plugin=route.plugin)
            result = route.handler(request)
            if isinstance(result, RawResponse):
                self._send(result.status, result.body, result.content_type)
            elif isinstance(result, JsonResponse):
                self._json(result.payload, result.status)
            else:
                self._json(result)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except ApiProblem as exc:
            self._json(exc.payload, exc.status)
        except KeyError as exc:
            self._json({"error": "not found: %s" % exc}, 404)
        except cloud.AuthError as exc:
            self._json({"error": str(exc), "auth": True}, 401)
        except Exception as exc:                   # noqa: BLE001
            log_line("%s %s failed: %s: %s"
                     % (method, path, type(exc).__name__, exc))
            self._json({"error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    def _handle_get(self):                         # noqa: N802 - stdlib signature
        if not self._request_allowed():
            return
        path = self.path.split("?")[0]
        if path == "/" or path == "/index.html":
            self._static("index.html")
        elif path.startswith("/static/"):
            self._static(path[len("/static/"):])
        elif path.startswith("/api/"):
            self._api_dispatch("GET", path, _parse_query(self.path), {})
        else:
            self._json({"error": "not found"}, 404)

    def _handle_post(self):                        # noqa: N802 - stdlib signature
        if not self._request_allowed(write=True):
            return
        path = self.path.split("?")[0]
        body, body_error = self._read_json()
        if body_error is not None:
            self._json({"error": body_error[1]}, body_error[0])
            return
        if not path.startswith("/api/"):
            self._json({"error": "not found"}, 404)
            return
        self._api_dispatch("POST", path, {}, body)


def _parse_query(path):
    if "?" not in path:
        return {}
    from urllib.parse import parse_qs
    return {k: v[0] for k, v in parse_qs(path.split("?", 1)[1]).items()}


class AppServer(ThreadingHTTPServer):
    """ThreadingHTTPServer already mixes in ThreadingMixIn -- do not add it twice."""

    daemon_threads = True
    allow_reuse_address = True

    def server_close(self):
        plugins = getattr(self, "plugins", None)
        if plugins is not None:
            plugins.shutdown()
        manager = getattr(self, "plugin_manager", None)
        if manager is not None:
            manager.shutdown()
        super().server_close()


def create_server(provider=None, host="127.0.0.1", port=0, credentials_path=None,
                  quiet=True, mode="app"):
    """Build a server bound to an ephemeral port unless one is given.

    ``provider=None`` means "decide from the credentials on disk, and keep
    following that file so a QR login takes effect without a restart".  Any
    explicit provider is used as-is (tests rely on this: they must never touch
    the network just because this machine happens to be logged in).
    """
    credentials_path = credentials_path or os.path.join(_data_dir(), "credentials.json")
    if provider is None:
        provider = make_provider(credentials_path)
        stamp = _credentials_stamp(credentials_path)
        follow = True
    else:
        stamp = None                       # explicit provider: never swap it
        follow = False
    handler = type("BoundHandler", (_Handler,), {
        "provider_state": {"provider": provider, "stamp": stamp, "follow": follow,
                           "lock": threading.Lock()},
        "credentials_path": credentials_path,
        "login_flow": LoginFlow(credentials_path),
        "quiet": quiet,
    })
    from ..kernel import PluginRegistry
    from ..plugins import builtin_plugins
    plugins = PluginRegistry(builtin_plugins()).start()
    server = AppServer((host, port), handler)
    server.plugins = plugins
    from ..plugin_manager import PluginManager
    server.plugin_manager = PluginManager(data_dir=_data_dir())
    from ..update import UpdateManager
    server.update_manager = UpdateManager(
        data_dir=_data_dir(), port=server.server_address[1], mode=mode)
    return server


def _credentials_stamp(path):
    """Cheap change detector for the credentials file.

    ``(mtime, size)`` rather than a bare mtime: a re-login can rewrite the file
    within the same clock tick on some filesystems, and the token length is a
    free second signal.  ``None`` means "no file", which is *not* the same as
    "do not follow the file" -- see ``_Handler.provider``.
    """
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_mtime, info.st_size)


def sync_plugins_in_background(provider):
    """Fill in missing plugin text tables without blocking the UI.

    Every device model can ship a plugin whose ``texts.json`` gives official
    wording (enum labels, fault codes).  Cached packages are parsed locally;
    only genuinely missing ones hit the network, so a normal start is cheap.
    """
    if getattr(provider, "demo", True) or not hasattr(provider, "client"):
        return None
    from ..xiaomi import plugin as plugin_mod
    root = os.path.join(_data_dir(), "plugins")

    def run():
        try:
            models = plugin_mod.missing_models(provider.models(), root)
            if not models:
                return
            for row in plugin_mod.sync_all(provider.client, models, root):
                log_line("plugin sync %s strings=%s texts=%s %s" % (
                    row.get("model"), row.get("strings"), row.get("texts"),
                    row.get("error") or ""))
        except Exception as exc:            # noqa: BLE001 - must never kill the UI
            log_line("plugin sync failed: %s" % (exc,))

    thread = threading.Thread(target=run, name="plugin-sync", daemon=True)
    thread.start()
    return thread


def make_provider(credentials_path=None):
    """Cloud provider when credentials exist, demo otherwise.

    An unreadable/half-written credentials file falls back to demo with a log
    line instead of raising: ``provider`` runs on every request, and a corrupt
    JSON blob used to turn the whole UI into 500s.  ``AttributeError`` is the
    ``[1, 2]`` / ``"x"`` case: valid JSON, but not an object we can build
    ``Credentials`` from.
    """
    credentials_path = credentials_path or os.path.join(_data_dir(), "credentials.json")
    try:
        credentials = auth.load_credentials(credentials_path)
    except (OSError, ValueError, AttributeError) as exc:
        log_line("credentials unreadable (%s): %s" % (type(exc).__name__, exc))
        return DemoProvider()
    if credentials is None:
        return DemoProvider()
    return CloudProvider(credentials, credentials_path=credentials_path)


def serve(port=0, open_browser=True, credentials_path=None, quiet=True):
    from .. import lockfile
    logs.setup()
    resolved = credentials_path or os.path.join(_data_dir(), "credentials.json")
    log_line("serve: data=%s credentials=%s exists=%s log=%s" % (
        _data_dir(), resolved, os.path.exists(resolved), logs.log_path()))
    provider = make_provider(credentials_path)
    server = create_server(provider=None, port=port,
                           credentials_path=credentials_path, quiet=quiet,
                           mode="serve")
    host, bound_port = server.server_address[0], server.server_address[1]
    url = "http://%s:%d/" % (host, bound_port)
    # 记下自己，`mihome-pc stop` 才有得可停（Linux 没有托盘可点）
    lockfile.write(url)
    log_line("listening %s provider=%s pid=%d log_level=%s" % (
        url, "demo" if provider.demo else "cloud", os.getpid(), logs.current_level()))
    print("mihome-pc web \u5df2\u542f\u52a8: %s" % url)
    print("provider: %s" % ("cloud" if not provider.demo else "demo"))
    print("log: %s" % logs.log_path())
    tray_runtime = None
    if sys.platform.startswith("linux"):
        from ..app import _TrayRuntime
        tray_runtime = _TrayRuntime(url, _data_dir(), logs.get("app"))
        server.plugin_manager.set_runtime(tray_runtime)
        for pid, message in server.plugin_manager.start_active_desktop():
            log_line("optional desktop plugin %s not started: %s"
                     % (pid, message), "warning")
    if not provider.demo:
        print("plugins: \u540e\u53f0\u8865\u5168\u6587\u6848\u8868")
        sync_plugins_in_background(provider)
    if open_browser:
        from .launcher import open_ui
        opened = open_ui(url)
        print("window: %s" % (opened or "please open the URL manually"))

    def _on_signal(signum, _frame):
        # 优雅退出：日志里留下"是谁让它停的"，Linux 上 mihome-pc stop 走 SIGTERM
        log_line("signal %s -> shutdown" % signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    for signum in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)):
        if signum is None:
            continue
        with contextlib.suppress(ValueError, OSError, RuntimeError):
            signal.signal(signum, _on_signal)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("")
        print("bye")
    finally:
        if tray_runtime is not None:
            tray_runtime.shutdown()
        server.server_close()
        lockfile.drop(own=True)
        log_line("stopped")
    return 0


def _now():
    return time.time()
