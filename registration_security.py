"""Security helpers for extracting the visitor IP behind Render's ingress."""

import ipaddress

from fastapi import HTTPException, Request


# The dedicated MAXIMUM+ header-test service observed Render's private ingress
# peer at 10.231.26.181. Trust CF-Connecting-IP only from the private 10/8 peer.
_RENDER_INGRESS_NETWORK = ipaddress.ip_network("10.0.0.0/8")


def get_direct_client_ip(request: Request) -> str:
    """Read Cloudflare's visitor-IP header only from Render's private ingress."""
    client = request.client
    peer_text = client.host if client else None
    try:
        peer = ipaddress.ip_address(peer_text) if peer_text else None
    except ValueError:
        peer = None

    if peer is None or peer not in _RENDER_INGRESS_NETWORK:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося підтвердити довірений проксі запиту. Спробуйте пізніше.",
        )

    raw_client_ip = request.headers.get("cf-connecting-ip")
    try:
        visitor = ipaddress.ip_address(raw_client_ip) if raw_client_ip else None
    except ValueError:
        visitor = None

    # Never fall back to X-Forwarded-For; a caller may supply spoofed values.
    if visitor is None or not visitor.is_global:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно визначити адресу відвідувача. Спробуйте пізніше.",
        )

    return visitor.compressed
