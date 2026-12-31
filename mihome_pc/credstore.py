"""Protect the saved account credentials at rest (standard library only).

The file ``credentials.json`` holds long-lived Xiaomi account tokens
(``pass_token`` can mint fresh ``service_token`` values).  On Windows the
whole credential payload is encrypted with DPAPI (CurrentUser scope) before it
is written, so a copy of the file is useless on another machine or to another
Windows account.  This is implemented through ``ctypes`` -- no third-party
package is added and Windows 7 SP1 works.

On Linux/macOS there is no universal keychain available without extra
dependencies; there the payload stays readable JSON and the protection is the
data directory/file permission (0700/0600).  The module still exposes the same
``seal``/``unseal`` interface, so the two formats are indistinguishable to the
caller.

Format 2 envelope (only produced when DPAPI is available)::

    {"format": 2, "protection": "dpapi-user", "data": "<base64>"}

Anything without a ``protection`` field is the legacy plaintext JSON; it is
accepted on load and transparently rewritten in the protected format by
:func:`mihome_pc.xiaomi.auth.load_credentials` (best effort).
"""
import base64
import contextlib
import ctypes
import json
import os
import sys

__all__ = [
    "CredentialStoreError", "FORMAT_VERSION", "PROTECTION_DPAPI",
    "dpapi_available", "protect", "unprotect", "seal", "unseal",
    "needs_upgrade", "ensure_private_dir", "secure_file_mode",
    "protection_mode", "protection_info", "save_sealed_json",
    "load_sealed_json",
]

FORMAT_VERSION = 2
PROTECTION_DPAPI = "dpapi-user"
_ENTROPY = b"mihome-pc.credentials.v2"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

try:                                    # pragma: no cover - platform specific
    from ctypes import wintypes as _wintypes
except ImportError:                     # pragma: no cover
    _wintypes = None


class CredentialStoreError(ValueError):
    """The stored credentials are unreadable or cannot be protected.

    Subclasses ``ValueError`` so existing callers that already treat a bad
    credentials file as a value error (and fall back to demo mode) keep
    working.
    """


# --------------------------------------------------------------------------
# Windows DPAPI through ctypes
# --------------------------------------------------------------------------

if _wintypes is not None:

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", _wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    def _make_blob(data):
        buffer = ctypes.create_string_buffer(data, len(data))
        blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        return blob, buffer

    def _crypt32():
        library = ctypes.WinDLL("crypt32", use_last_error=True)
        library.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob), _wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
            _wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        library.CryptProtectData.restype = _wintypes.BOOL
        library.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.POINTER(_wintypes.LPWSTR),
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
            _wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        library.CryptUnprotectData.restype = _wintypes.BOOL
        return library

    def _local_free(pointer):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(pointer)

    def _blob_bytes(blob):
        try:
            return ctypes.string_at(blob.pbData, blob.cbData)
        finally:
            if blob.pbData:
                _local_free(blob.pbData)

    def _dpapi_call(data, protect):
        library = _crypt32()
        in_blob, in_buffer = _make_blob(data)
        entropy_blob, entropy_buffer = _make_blob(_ENTROPY)
        out_blob = _DataBlob()
        if protect:
            ok = library.CryptProtectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        else:
            ok = library.CryptUnprotectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        # Keep both input buffers alive until the call has returned.
        del in_buffer, entropy_buffer
        if not ok:
            raise CredentialStoreError(
                "DPAPI %s failed (error %d)"
                % ("protect" if protect else "unprotect", ctypes.get_last_error()))
        return _blob_bytes(out_blob)


def dpapi_available():
    """True on Windows, where the current-user DPAPI can be used."""
    return sys.platform.startswith("win") and _wintypes is not None


def protect(data):
    """Encrypt ``data`` (bytes) for the current Windows user."""
    if not dpapi_available():
        raise CredentialStoreError("DPAPI is only available on Windows")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("data must be bytes")
    return _dpapi_call(bytes(data), True)


def unprotect(blob):
    """Decrypt a blob produced by :func:`protect` for the current user."""
    if not dpapi_available():
        raise CredentialStoreError("DPAPI is only available on Windows")
    if not isinstance(blob, (bytes, bytearray)):
        raise TypeError("blob must be bytes")
    return _dpapi_call(bytes(blob), False)


# --------------------------------------------------------------------------
# Envelope helpers
# --------------------------------------------------------------------------

_UNSET = object()


def _default_protector():
    return protect if dpapi_available() else None


def _default_unprotector():
    return unprotect if dpapi_available() else None


def seal(payload, protector=_UNSET):
    """Return the JSON-ready on-disk form of a credentials dict.

    ``protector`` is injectable for tests; production defaults to Windows
    DPAPI when available.  Without DPAPI the payload is returned unmodified
    (the file permission is the only protection on those platforms).
    """
    if not isinstance(payload, dict):
        raise TypeError("payload must be a dict")
    if protector is _UNSET:
        protector = _default_protector()
    if protector is None:
        return dict(payload)
    raw = json.dumps(payload, ensure_ascii=False, separators=(", ", ": "))
    encoded = protector(raw.encode("utf-8"))
    if not isinstance(encoded, (bytes, bytearray)) or not encoded:
        raise CredentialStoreError("credential protector returned no data")
    return {
        "format": FORMAT_VERSION,
        "protection": PROTECTION_DPAPI,
        "data": base64.b64encode(bytes(encoded)).decode("ascii"),
    }


def unseal(stored, unprotector=_UNSET):
    """Reverse :func:`seal`; accepts legacy plaintext dicts too."""
    if not isinstance(stored, dict):
        raise CredentialStoreError("credentials file is not an object")
    protection = stored.get("protection")
    if protection is None:
        return dict(stored)
    if protection != PROTECTION_DPAPI:
        raise CredentialStoreError("unsupported credentials protection")
    if stored.get("format") != FORMAT_VERSION:
        raise CredentialStoreError("unsupported credentials format")
    if unprotector is _UNSET:
        unprotector = _default_unprotector()
    if unprotector is None:
        raise CredentialStoreError(
            "credentials are protected by Windows DPAPI and cannot be read here")
    try:
        blob = base64.b64decode(stored.get("data") or "", validate=True)
    except Exception:
        raise CredentialStoreError("stored credentials are corrupted")
    try:
        raw = unprotector(blob)
    except CredentialStoreError:
        raise
    except Exception as exc:                    # noqa: BLE001
        raise CredentialStoreError(
            "stored credentials cannot be decrypted (%s)" % type(exc).__name__)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:                           # noqa: BLE001
        raise CredentialStoreError("decrypted credentials are not valid JSON")
    if not isinstance(payload, dict):
        raise CredentialStoreError("decrypted credentials are not an object")
    return payload


def needs_upgrade(stored):
    """True when a loaded legacy plaintext file should be sealed on rewrite."""
    if not isinstance(stored, dict):
        return False
    if stored.get("protection") is not None:
        return False
    return dpapi_available()


# --------------------------------------------------------------------------
# Protection strength / generic sealed JSON files
# --------------------------------------------------------------------------

def protection_mode():
    """Machine-readable protection level of stored credentials/secrets."""
    return PROTECTION_DPAPI if dpapi_available() else "file-0600"


def protection_info():
    """Honest, user-presentable statement of the at-rest protection level.

    DPAPI only protects files at rest (another machine/user cannot decrypt a
    copied file); it does not isolate a running plugin from core memory.
    Linux has no universal DPAPI equivalent in the standard library, so the
    fallback is plaintext JSON guarded by 0700/0600 permissions and is
    explicitly weaker.
    """
    if dpapi_available():
        return {
            "mode": PROTECTION_DPAPI,
            "encrypted": True,
            "label": "Windows DPAPI（当前用户）——保护磁盘上的凭据文件",
        }
    return {
        "mode": "file-0600",
        "encrypted": False,
        "label": ("仅文件权限（目录 0700 / 文件 0600），无系统级加密，"
                  "强度低于 Windows DPAPI"),
    }


def save_sealed_json(path, payload):
    """Atomically write a DPAPI-sealed JSON payload (shared storage path).

    Windows: DPAPI CurrentUser envelope.  Other platforms: plaintext JSON with
    0700 directory and 0600 file permissions (documented weaker fallback).
    """
    if not isinstance(payload, dict):
        raise TypeError("payload must be a dict")
    directory = os.path.dirname(os.path.abspath(path))
    ensure_private_dir(directory)
    stored = seal(payload)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(stored, handle, indent=1)
            handle.flush()
            with contextlib.suppress(OSError):
                os.fsync(handle.fileno())
        secure_file_mode(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)


def load_sealed_json(path):
    """Read a file written by :func:`save_sealed_json`; None when absent."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        stored = json.load(handle)
    return unseal(stored)


# --------------------------------------------------------------------------
# File permissions
# --------------------------------------------------------------------------

def ensure_private_dir(directory):
    """Create ``directory`` and tighten its mode on POSIX (0700)."""
    if not directory:
        return
    if not os.path.isdir(directory):
        os.makedirs(directory)
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)


def secure_file_mode(path):
    """Best-effort 0600 file mode (a no-op for Windows ACLs)."""
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
