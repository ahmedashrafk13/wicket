"""Canonical forms for the values that decide where data goes. Anything ambiguous is refused."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from urllib.parse import urlsplit

_EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def email(value: object) -> str | None:
    """Return the lower-cased address, or None for display names, lists, comments and non-ASCII."""
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if _EMAIL.fullmatch(lowered) else None


def url_host(value: object) -> str | None:
    """Return the host of a plain https URL, or None.

    URL parsers disagree about user info, backslashes, control characters and unusual ports, and an
    allowlist is only as good as the agreement between this parser and the one that connects.
    """
    if not isinstance(value, str) or not re.fullmatch(r"https://[!-~]+", value) or "\\" in value:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    host = parts.netloc.lower().removesuffix(":443")
    if "@" in parts.netloc or port not in (None, 443) or not _HOST.fullmatch(host):
        return None
    return host


def host_allowed(host: str, allow: tuple[str, ...]) -> bool:
    return any(host == a or (a.startswith("*.") and host.endswith(a[1:])) for a in allow)


def email_allowed(address: str, allow: tuple[str, ...]) -> bool:
    return any(fnmatchcase(address, a) for a in allow)
