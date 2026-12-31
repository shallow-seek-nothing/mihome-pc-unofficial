"""Small network-address helpers shared by the HTTP server and agent CLI."""
import ipaddress

__all__ = ["is_loopback_host"]


def is_loopback_host(host):
    """True only for literal loopback hosts (``localhost`` / loopback IPs).

    Uses ``ipaddress`` rather than string prefix matching so names like
    ``127.0.0.1.evil.com`` are rejected.  IPv4-mapped IPv6 loopback
    (``::ffff:127.0.0.1``) is accepted; zone-scoped IPv6 (``::1%lo``) is not.
    """
    text = (host or "").strip().lower()
    if not text:
        return False
    if text == "localhost":
        return True
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if "%" in text:
        return False
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)
