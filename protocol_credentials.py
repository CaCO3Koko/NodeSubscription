"""Correct only proven Hysteria 2 URI auth escaping in the pinned collector.

YAML/JSON credentials are literal strings. Never decode them without a unique
raw URI credential that still exactly matches the converter's output.
"""
from __future__ import annotations

import base64
from collections import Counter
from functools import wraps
import re
from urllib.parse import unquote, urlsplit


def wrap_decode(original):
    if getattr(original, "_hy2_once", False):
        return original

    @wraps(original)
    def decode(text, *args, **kwargs):
        body = text.strip()
        try:
            body = base64.b64decode(body + "=" * (-len(body) % 4), validate=True).decode("utf8")
        except (ValueError, UnicodeError):
            pass
        lines = [line.strip() for line in body.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        evidence, fixes = Counter(), {}
        if all(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", line) for line in lines):
            for line in lines:
                try:
                    uri = urlsplit(line)
                    if uri.scheme not in {"hysteria2", "hy2"} or "@" not in uri.netloc:
                        continue
                    raw = uri.netloc.rsplit("@", 1)[0]
                    if re.search(r"%(?![0-9A-Fa-f]{2})", raw):
                        continue
                    key = (uri.hostname, uri.port or 443, raw)
                    fixes[key] = unquote(raw, encoding="utf8", errors="strict")
                    evidence[key] += 1
                except (ValueError, UnicodeError):
                    continue
        nodes = original(text, *args, **kwargs)
        def key(node):
            return (str(node.get("server", "")).lower(), node.get("port"), node.get("password"))
        matches = Counter(key(node) for node in nodes if node.get("type") == "hysteria2")
        for node in nodes:
            identity = key(node)
            if node.get("type") == "hysteria2" and evidence[identity] == matches[identity] == 1:
                raw = node["password"]
                node["password"] = fixes[identity]
                if node.get("auth") == raw:
                    node["auth"] = fixes[identity]
        return nodes
    decode._hy2_once = True
    return decode


def install():
    import airport
    airport.AirPort.decode = staticmethod(wrap_decode(airport.AirPort.decode))