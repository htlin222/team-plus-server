"""TeamPlus live terminal client.

Ensure stdlib TLS (urllib in teamplus.py + websocket-client) has a CA bundle:
uv-managed CPython ships without system certs, so point OpenSSL at certifi's
bundle via SSL_CERT_FILE before any TLS handshake happens. Done here because
this package is imported first for every `python -m tui.*` entrypoint.
"""
from __future__ import annotations

import os as _os

if not _os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi as _certifi

        _os.environ["SSL_CERT_FILE"] = _certifi.where()
    except Exception:
        pass  # system python already has certs
