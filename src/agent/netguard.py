"""Network guard deciding which addresses the browser may visit."""

from urllib.parse import urlsplit


def allowed_origin(portal_url):
    p = urlsplit(portal_url)
    return (p.scheme.lower(), (p.hostname or "").lower(), p.port or 80)


def is_allowed_url(url, origin):
    if not isinstance(url, str) or not url:
        return False
    if any(ord(c) <= 0x20 or ord(c) == 0x7f for c in url):
        return False
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        return False
    if p.scheme.lower() != "http" or p.username is not None or p.password is not None:
        return False
    return (p.scheme.lower(), (p.hostname or "").lower(), port or 80) == origin
