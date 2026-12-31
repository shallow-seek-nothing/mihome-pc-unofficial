"""Shared helpers for the data-provider adapters (stdlib only).

Moved out of ``mihome_pc/web/server.py`` during the Provider-layer split.
Everything is re-exported from ``web.server`` so existing callers and tests keep
working.  ``_data_dir()`` deliberately resolves through ``web.server._data_dir``
at call time: the old test-suite monkeypatches that attribute, and the
Provider modules must honour the patched value.
"""
import json
import logging
import os

from .. import logs
from ..domain import availability
from ..domain import limits
from ..xiaomi import auth
from ..xiaomi import cloud

__all__ = [
    "FIXTURE_DIR", "log_line", "load_availability_evaluator",
    "load_availability", "build_action_args", "validate_write", "_data_dir",
    "_session", "_spec_cache_dir", "_scene_result", "_parse_actions",
    "_newest_seen", "_plugin_text_count", "plugin_coverage", "_app_version",
]

_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Demo specs ship inside the package (mihome_pc/assets/demo) so a fresh install
# shows a populated UI before the user logs in.  During development we fall back
# to the unit-test fixtures, which are the source of truth.
_SHIPPED_DEMO = os.path.join(_PACKAGE_DIR, "assets", "demo")
_TEST_FIXTURES = os.path.join(os.path.dirname(_PACKAGE_DIR), "tests",
                              "fixtures", "specs")
FIXTURE_DIR = _SHIPPED_DEMO if os.path.isdir(_SHIPPED_DEMO) else _TEST_FIXTURES


def log_line(message, level="info"):
    """写一行 web 日志（时间戳/模块名/请求 id 由 logs 统一补齐）。"""
    logs.get("web").log(logs.LEVELS.get(str(level).lower(), logging.INFO), message)


def _data_dir():
    """Resolve the data directory through ``web.server._data_dir``.

    The single source is ``cli.data_dir`` but the HTTP server owns the
    patchable seam used by tests; resolving lazily keeps that compatibility.
    """
    from ..web import server
    return server._data_dir()


def load_availability_evaluator(view_model=None, model_name=None):
    """返回可调用 `is_enabled()` 的评估器；写入路径需要它。

    `load_availability()` 返回的是 `.to_dict()` 后的字典（给 API 用），
    只能读不能判断，所以判断路径必须走这一个函数。
    """
    name = model_name or (view_model.model if view_model else "")
    if not name:
        return None
    path = os.path.join(_data_dir(), "availability", name + ".json")
    if not os.path.exists(path):
        return None
    return availability.Availability.load(path)


def load_availability(view_model=None, model_name=None):
    """Per-model availability rules saved by ``python -m mihome_pc probe``."""
    evaluator = load_availability_evaluator(view_model, model_name)
    return evaluator.to_dict() if evaluator else None


_TRUE_WORDS = ("1", "true", "on", "yes")
_FALSE_WORDS = ("0", "false", "off", "no")


def _strict_int(value):
    """严格整数：拒绝 bool、拒绝小数（1.5 不能被截成 1）。

    审阅意见：静默改写用户输入比直接报错更危险，所以这里不做任何宽容。
    """
    if isinstance(value, bool):
        raise ValueError("需要整数，不接受布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("需要整数，不接受小数")
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        body = text[1:] if text[:1] in ("+", "-") else text
        if body.isdigit():
            return int(text)
        raise ValueError("需要整数")
    raise ValueError("需要整数")


def _strict_bool(value):
    """只接受明确的真/假表达；``"not-a-bool"`` 必须报错。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value in (0, 1):
            return bool(value)
        raise ValueError("布尔参数只接受 0/1")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_WORDS:
            return True
        if text in _FALSE_WORDS:
            return False
        raise ValueError("布尔参数只接受 true/false")
    raise ValueError("布尔参数只接受 true/false")


def _coerce_inline(param, value):
    """校验并转换一个 inline 动作参数；不合法时抛 ValueError。"""
    fmt = (param.get("format") or "").strip()
    options = param.get("value_list")
    if options:
        allowed = [option[0] for option in options]
        number = _strict_int(value)
        if number not in allowed:
            raise ValueError("不在可选范围")
        return number
    if fmt == "bool":
        return _strict_bool(value)
    if fmt.startswith(("uint", "int")):
        number = _strict_int(value)
    elif fmt == "float":
        if isinstance(value, bool):
            raise ValueError("需要数字，不接受布尔值")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("需要数字")
    else:
        if not isinstance(value, str):
            raise ValueError("需要文本")
        return value
    span = param.get("value_range")
    if span and len(span) >= 2:
        low, high = span[0], span[1]
        if number < low or number > high:
            raise ValueError("超出范围 %s..%s" % (low, high))
    return number


def build_action_args(control, state, inputs):
    """按 spec 声明顺序组装动作参数；返回 ``(args, error)``。

    引用参数读当前属性值（没有值就报错，不发 None），
    inline 参数取用户输入并校验。
    """
    given = inputs if isinstance(inputs, dict) else {}
    args = []
    for param in control.params:
        piid = param.get("piid")
        if param.get("inline"):
            raw = given.get(str(piid), given.get(piid))
            if raw is None:
                return None, "缺少参数 %s" % (param.get("label") or piid)
            try:
                args.append(_coerce_inline(param, raw))
            except ValueError as exc:
                return None, "参数 %s 不合法：%s" % (
                    param.get("label") or piid, exc)
        else:
            value = state.get((control.siid, piid))
            if value is None:
                return None, "引用属性 %d.%d 还没有值" % (control.siid, piid)
            args.append(value)
    return args, None


def validate_write(view, state, evaluator, model_name, siid, piid, value):
    """写入前的全部本地校验，返回 ``(coerced, None)`` 或 ``(None, (code, message))``。

    顺序完全按外部审阅的要求：属性存在 → 可写 → 类型转换 → spec 接受
    → availability → 型号限制。任何一步失败都不会调用云端。
    """
    prop = view.spec.property(siid, piid) if view is not None else None
    if prop is None:
        return None, (-1, "unknown property %d.%d" % (siid, piid))
    if not prop.writable:
        return None, (-1, "property %d.%d is read-only" % (siid, piid))
    try:
        coerced = prop.coerce(value)
    except (TypeError, ValueError):
        return None, (-1, "bad value for %d.%d: %r" % (siid, piid, value))
    if not prop.accepts(coerced):
        return None, (-1, "%d.%d does not accept %r" % (siid, piid, coerced))
    if evaluator is not None and not evaluator.is_enabled((siid, piid), state):
        return None, (-5000, evaluator.reason_for((siid, piid), state))
    rejected = limits.check_value(model_name, "%d.%d" % (siid, piid), coerced,
                                  {"%d.%d" % key: v for key, v in state.items()})
    if rejected:
        return None, (-1, rejected[1])
    return coerced, None


def _session(credentials):
    return cloud.Session(user_id=credentials.user_id,
                         c_user_id=credentials.c_user_id,
                         service_token=credentials.service_token,
                         ssecurity=credentials.ssecurity,
                         device_id=credentials.device_id,
                         sid=getattr(credentials, "sid", "") or auth.SID_MIHOME)


def _spec_cache_dir():
    directory = os.path.join(_data_dir(), "specs")
    if not os.path.isdir(directory):
        os.makedirs(directory)
    return directory


def _app_version():
    try:
        from .. import VERSION
        return VERSION
    except Exception:                     # noqa: BLE001 - never break the UI over this
        return ""


def plugin_coverage():
    """Which cached plugins have a text table, for the account panel."""
    root = os.path.join(_data_dir(), "plugins")
    rows = []
    try:
        for name in sorted(os.listdir(root)):
            texts = os.path.join(root, name, "texts.json")
            info = os.path.join(root, name, "info.json")
            if not os.path.isfile(texts):
                continue
            count = 0
            try:
                with open(texts, encoding="utf-8") as handle:
                    count = len(json.load(handle) or {})
            except (OSError, ValueError):
                count = 0
            has_package = os.path.isfile(os.path.join(root, name, "package.zip"))
            rows.append({"model": name, "texts": count,
                         "package": has_package,
                         "info": os.path.isfile(info)})
    except OSError:
        return []
    return rows


def _scene_result(payload, action):
    """Map a scene service reply to ``{ok, code, message}``.

    Success comes back as the boolean ``true`` (``NewRunScene``) or as
    ``{code: 0}`` depending on the call -- treating ``true`` as a dict once
    made every successful run look like a failure.
    """
    if payload is True:
        code = 0
    elif payload is False:
        code = -1
    elif isinstance(payload, dict):
        code = payload.get("code", 0)
    else:
        code = 0 if payload else -1
    ok = cloud.is_success(code)
    return {"ok": ok, "code": code,
            "message": "" if ok else ("%s失败 (code %s)" % (action, code))}


def _parse_actions(body):
    """Normalise ``actions`` (or the single-device fields) into spec dicts.

    Returns ``(specs, error)``; every spec is ``{did, kind, siid, piid,
    aiid, value, inputs}`` with the numbers already converted.
    """
    raw = body.get("actions")
    if raw is None:
        raw = []
        if body.get("did"):
            raw = [{"did": body.get("did"),
                    "kind": body.get("kind") or "prop",
                    "siid": body.get("siid"), "piid": body.get("piid"),
                    "aiid": body.get("aiid"), "value": body.get("value"),
                    "inputs": body.get("inputs")}]
    if not isinstance(raw, list):
        return [], "actions must be a list"
    specs = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("did"):
            return [], "each action needs a did"
        kind = item.get("kind") or "prop"
        if kind not in ("prop", "action"):
            return [], "kind must be prop or action"
        try:
            siid = int(item["siid"])
            piid = int(item["piid"]) if item.get("piid") is not None else None
            aiid = int(item["aiid"]) if item.get("aiid") is not None else None
        except (KeyError, TypeError, ValueError):
            return [], "siid/piid/aiid must be integers"
        specs.append({"did": str(item["did"]), "kind": kind, "siid": siid,
                      "piid": piid, "aiid": aiid,
                      "value": item.get("value"),
                      "inputs": item.get("inputs")})
    return specs, ""


def _newest_seen(state_seen):
    """Newest timestamp in a ``{"2.1": stamp}`` map, or 0 when empty."""
    values = [value for value in (state_seen or {}).values()
              if isinstance(value, (int, float))]
    return int(max(values)) if values else 0


def _plugin_text_count(model_name):
    """How many labelled plugin strings are cached for this model."""
    if not model_name:
        return 0
    path = os.path.join(_data_dir(), "plugins", model_name.replace("/", "_"),
                        "texts.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return len(json.load(handle) or {})
    except (OSError, ValueError):
        return 0
