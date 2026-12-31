"""Security helpers for deriving a client address without trusting caller headers."""

import ipaddress

from fastapi import HTTPException, Request


def get_direct_client_ip(request: Request) -> str:
    """Return the TCP peer address observed by the ASGI server.

    Deliberately ignore X-Forwarded-For, X-Real-IP and CF-Connecting-IP:
    caller-controlled forwarding headers must not influence security limits.
    Render request logs show the public peer address as the Uvicorn connection
    peer for requests reaching this service.
    """
    client = request.client
    raw_address = client.host if client else None
    if not raw_address:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно визначити адресу запиту. Спробуйте пізніше.",
        )
    try:
        return ipaddress.ip_address(raw_address).compressed
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно визначити адресу запиту. Спробуйте пізніше.",
        ) from exc
