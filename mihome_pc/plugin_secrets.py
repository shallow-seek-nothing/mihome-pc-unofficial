"""Per-plugin secret storage backed by the same protected store as credentials.

Third-party/optional plugins that need their own API keys or service secrets
must not write plain files themselves.  ``PluginSecretStore`` namespaces data
by plugin id and uses :mod:`mihome_pc.credstore`:

* Windows: DPAPI CurrentUser envelope (same as Xiaomi credentials);
* Linux/macOS: plaintext JSON with private directory (0700) / file (0600)
  permissions -- explicitly weaker than DPAPI (see ``credstore.protection_info``).

Secrets are never the Xiaomi account tokens; those stay inside the core
provider/credential broker and are never exposed to plugins.
"""
import os
import re

from . import credstore

__all__ = ["PluginSecretStore", "PluginSecretError", "MAX_SECRET_CHARS"]

MAX_SECRET_CHARS = 16384
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class PluginSecretError(ValueError):
    """Invalid plugin id/secret name or a corrupt secret file."""


def _check_plugin_id(plugin_id):
    if not isinstance(plugin_id, str) or not _PLUGIN_ID_RE.match(plugin_id) \
            or ".." in plugin_id:
        raise PluginSecretError("invalid plugin id for secret storage")
    return plugin_id


def _check_name(name):
    if not isinstance(name, str) or not _SECRET_NAME_RE.match(name) \
            or ".." in name:
        raise PluginSecretError("invalid secret name")
    return name


class PluginSecretStore:
    """Namespace-scoped secret storage for one plugin.

    ``base_dir`` is injectable for tests; the default is
    ``<data_dir>/plugin-secrets`` resolved through the standard data-dir seam.
    """

    def __init__(self, plugin_id, base_dir=None):
        self.plugin_id = _check_plugin_id(plugin_id)
        if base_dir is None:
            from .providers.support import _data_dir
            base_dir = os.path.join(_data_dir(), "plugin-secrets")
        self.base_dir = base_dir
        self.path = os.path.join(base_dir, self.plugin_id + ".json")

    @property
    def protection(self):
        return credstore.protection_info()

    def _load(self):
        try:
            payload = credstore.load_sealed_json(self.path)
        except credstore.CredentialStoreError:
            raise
        except (OSError, ValueError) as exc:
            raise PluginSecretError(
                "cannot read plugin secrets (%s)" % type(exc).__name__)
        if payload is None:
            return {}
        secrets = payload.get("secrets") if isinstance(payload, dict) else None
        if not isinstance(secrets, dict):
            raise PluginSecretError("plugin secret file is invalid")
        clean = {}
        for name, value in secrets.items():
            if isinstance(name, str) and isinstance(value, str):
                clean[name] = value
        return clean

    def _save(self, secrets):
        credstore.save_sealed_json(self.path, {
            "version": 1,
            "plugin_id": self.plugin_id,
            "secrets": secrets,
        })

    def set(self, name, value):
        _check_name(name)
        if not isinstance(value, str):
            raise PluginSecretError("secret value must be a string")
        if len(value) > MAX_SECRET_CHARS:
            raise PluginSecretError("secret value is too large")
        secrets = self._load()
        secrets[name] = value
        self._save(secrets)
        return None

    def get(self, name, default=None):
        _check_name(name)
        return self._load().get(name, default)

    def delete(self, name):
        _check_name(name)
        secrets = self._load()
        if name not in secrets:
            return False
        del secrets[name]
        self._save(secrets)
        return True

    def names(self):
        return sorted(self._load().keys())

    def clear(self):
        try:
            os.remove(self.path)
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise PluginSecretError(
                "cannot remove plugin secrets (%s)" % type(exc).__name__)
