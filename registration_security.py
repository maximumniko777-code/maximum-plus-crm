"""Security helpers for extracting the visitor IP behind Render's ingress."""

import ipaddress

from fastapi import HTTPException, Request


# Render's public ingress connects to this service over its private 10/8 network.
# The MAXIMUM+ header-test service logs confirmed a 10.231.x.x TCP peer.
_RENDER_INGRESS_NETWORK = ipaddress.ip_network("10.0.0.0/8")


def get_direct_client_ip(request: Request) -> str:
    """Read Cloudflare's visitor-IP header only from Render's private ingress.

    Render terminates public traffic through Cloudflare and its load balancers;
    the ASGI TCP peer is therefore a private Render proxy, not the visitor.
    Cloudflare overwrites CF-Connecting-IP at its edge. X-Forwarded-For is
    intentionally not used because a caller may supply spoofed values there.
    """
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

    # A public visitor address is expected; reject private, loopback, link-local,
    # multicast and reserved values rather than falling back to caller headers.
    if visitor is None or not visitor.is_global:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно визначити адресу відвідувача. Спробуйте пізніше.",
        )

    return visitor.compressed
