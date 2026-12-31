"""Read-only provider view exposed to plugins.

Plugins must use the core service interface to act on the account; they never
receive decrypted Xiaomi tokens, the HTTP client/session, or the credentials
object.  This view forwards only the public methods declared on the Provider
base interface and blocks attribute access to everything else.

Note: Python plugins running in the same process are trusted code.  This is an
API boundary (prevents accidental token access and keeps the interface clean),
not an OS sandbox against malicious Python code; untrusted third-party plugins
would require process-level isolation.
"""
from .base import Provider

__all__ = ["ProviderView", "PROVIDER_METHODS"]

PROVIDER_METHODS = frozenset(
    name for name, value in vars(Provider).items()
    if not name.startswith("_") and callable(value)
)

_ALLOWED_DUNDERS = frozenset({
    "__class__", "__doc__", "__repr__", "__str__", "__dir__", "__slots__",
    "__init__", "__module__", "__name__",
})


class ProviderView:
    """Capability-preserving, credential-free facade over a Provider."""

    __slots__ = ("__target",)

    def __init__(self, provider):
        if isinstance(provider, ProviderView):
            provider = object.__getattribute__(provider, "_ProviderView__target")
        object.__setattr__(self, "_ProviderView__target", provider)

    def __getattribute__(self, name):
        if name in PROVIDER_METHODS:
            target = object.__getattribute__(self, "_ProviderView__target")
            return getattr(target, name)
        if name in _ALLOWED_DUNDERS:
            return object.__getattribute__(self, name)
        raise AttributeError(
            "provider attribute %r is not part of the plugin API" % (name,))

    def __setattr__(self, name, value):
        raise AttributeError("provider view is read-only")

    def __delattr__(self, name):
        raise AttributeError("provider view is read-only")

    def __dir__(self):
        return sorted(PROVIDER_METHODS)

    def __repr__(self):
        target = object.__getattribute__(self, "_ProviderView__target")
        return "<ProviderView of %s>" % type(target).__name__
