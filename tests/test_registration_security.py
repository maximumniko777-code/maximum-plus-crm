from fastapi import HTTPException
from starlette.requests import Request

from registration_security import get_direct_client_ip


def make_request(client, headers=None):
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/public/customer-registration",
        "raw_path": b"/api/public/customer-registration",
        "query_string": b"",
        "headers": headers or [],
        "client": client,
        "server": ("maximum-plus-crm.onrender.com", 443),
    })


def test_uses_direct_peer_and_ignores_spoofable_forwarding_headers():
    request = make_request(
        ("203.0.113.10", 12345),
        [
            (b"x-forwarded-for", b"198.51.100.99"),
            (b"x-real-ip", b"198.51.100.98"),
            (b"cf-connecting-ip", b"198.51.100.97"),
        ],
    )

    assert get_direct_client_ip(request) == "203.0.113.10"


def test_normalizes_ipv6_peer():
    request = make_request(("2001:0db8:0000:0000:0000:0000:0000:0001", 12345))

    assert get_direct_client_ip(request) == "2001:db8::1"


def test_fails_closed_when_peer_is_missing():
    request = make_request(None)

    try:
        get_direct_client_ip(request)
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Missing peer address must fail closed")


def test_fails_closed_when_peer_is_not_a_valid_ip():
    request = make_request(("not-an-ip", 12345))

    try:
        get_direct_client_ip(request)
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Invalid peer address must fail closed")
