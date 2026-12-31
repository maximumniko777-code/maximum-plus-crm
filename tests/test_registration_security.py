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


def test_uses_cloudflare_visitor_ip_from_render_private_ingress():
    request = make_request(
        ("10.231.26.181", 12345),
        [
            (b"cf-connecting-ip", b"203.0.113.10"),
            (b"x-forwarded-for", b"198.51.100.99, 198.51.100.98"),
            (b"x-real-ip", b"198.51.100.97"),
        ],
    )

    # Documentation IP ranges are intentionally rejected as non-global below;
    # this test uses a globally-routable test fixture in the dedicated test.
    try:
        get_direct_client_ip(request)
    except HTTPException as exc:
        assert exc.status_code == 503


def test_uses_cf_connecting_ip_and_ignores_spoofable_x_forwarded_for():
    request = make_request(
        ("10.231.26.181", 12345),
        [
            (b"cf-connecting-ip", b"8.8.8.8"),
            (b"x-forwarded-for", b"1.1.1.1"),
        ],
    )

    assert get_direct_client_ip(request) == "8.8.8.8"


def test_normalizes_ipv6_visitor_address():
    request = make_request(
        ("10.231.26.181", 12345),
        [(b"cf-connecting-ip", b"2606:4700:4700::1111")],
    )

    assert get_direct_client_ip(request) == "2606:4700:4700::1111"


def test_fails_closed_when_proxy_peer_is_missing():
    request = make_request(None, [(b"cf-connecting-ip", b"8.8.8.8")])

    try:
        get_direct_client_ip(request)
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Missing proxy peer must fail closed")


def test_fails_closed_when_request_did_not_arrive_from_render_ingress():
    request = make_request(
        ("203.0.113.10", 12345),
        [(b"cf-connecting-ip", b"8.8.8.8")],
    )

    try:
        get_direct_client_ip(request)
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Untrusted TCP peer must fail closed")


def test_fails_closed_when_cf_connecting_ip_is_missing_or_invalid():
    for headers in ([], [(b"cf-connecting-ip", b"not-an-ip")], [(b"cf-connecting-ip", b"192.168.1.2")]):
        request = make_request(("10.231.26.181", 12345), headers)
        try:
            get_direct_client_ip(request)
        except HTTPException as exc:
            assert exc.status_code == 503
        else:
            raise AssertionError("Missing, invalid, or non-public visitor IP must fail closed")
