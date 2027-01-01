"""Security helpers for extracting the visitor IP behind Render's ingress."""

import ipaddress

from fastapi import HTTPException, Request


# Render deployments can expose either the private ingress peer (10/8) or the
# actual public TCP peer to the ASGI app. Trust CF-Connecting-IP only in the
# former case. When the TCP peer itself is public, use that socket peer and
# ignore all forwarding headers so callers cannot spoof the rate-limit key.
_RENDER_INGRESS_NETWORK = ipaddress.ip_network("10.0.0.0/8")


def get_direct_client_ip(request: Request) -> str:
    """Return a non-spoofable visitor IP from the trusted TCP peer or ingress."""
    client = request.client
    peer_text = client.host if client else None
    try:
        peer = ipaddress.ip_address(peer_text) if peer_text else None
    except ValueError:
        peer = None

    if peer is None:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно визначити адресу відвідувача. Спробуйте пізніше.",
        )

    if peer in _RENDER_INGRESS_NETWORK:
        raw_client_ip = request.headers.get("cf-connecting-ip")
        try:
            visitor = ipaddress.ip_address(raw_client_ip) if raw_client_ip else None
        except ValueError:
            visitor = None
        if visitor is None or not visitor.is_global:
            raise HTTPException(
                status_code=503,
                detail="Не вдалося безпечно визначити адресу відвідувача. Спробуйте пізніше.",
            )
        return visitor.compressed

    # Uvicorn's socket peer is authoritative. Never trust X-Forwarded-For or
    # CF-Connecting-IP when the request did not arrive from the private ingress.
    if not peer.is_global:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося підтвердити довірене мережеве підключення. Спробуйте пізніше.",
        )
    return peer.compressed
