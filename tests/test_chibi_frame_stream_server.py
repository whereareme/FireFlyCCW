import http.client
import json

import pytest

from fireflyccw.live2d.server import AssetServer


@pytest.fixture
def server():
    asset_server = AssetServer()
    asset_server.start()
    try:
        yield asset_server
    finally:
        asset_server.close()


def request(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.httpd.server_port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        response_body = response.read()
        return response.status, response.getheaders(), response_body
    finally:
        connection.close()


def get_token(server):
    status, _headers, body = request(server, "GET", "/api/live2d/config")
    assert status == 200
    token = json.loads(body)["chibiFrameToken"]
    assert token
    return token


def frame_path(token, stream=7, width=4, height=3):
    return f"/api/chibi/frame?stream={stream}&w={width}&h={height}&token={token}"


def test_config_exposes_non_empty_chibi_frame_token(server):
    token = get_token(server)
    assert isinstance(token, str)


def test_valid_frame_is_delivered_to_handler(server):
    received = []
    server.set_chibi_frame_handler(lambda *frame: received.append(frame))
    payload = bytes(range(48))

    status, headers, body = request(
        server,
        "POST",
        frame_path(get_token(server)),
        body=payload,
        headers={"Content-Type": "application/octet-stream"},
    )

    assert status == 204
    assert dict(headers)["Content-Length"] == "0"
    assert dict(headers)["Cache-Control"] == "no-store"
    assert body == b""
    assert received == [(7, 4, 3, payload)]


@pytest.mark.parametrize("token", ["", "wrong-token"])
def test_missing_or_wrong_token_is_rejected_without_handler_invocation(server, token):
    received = []
    server.set_chibi_frame_handler(lambda *frame: received.append(frame))

    status, _headers, _body = request(
        server,
        "POST",
        frame_path(token),
        body=b"x" * 48,
    )

    assert status == 403
    assert received == []


@pytest.mark.parametrize(
    ("path_values", "content_length", "payload", "expected_status"),
    [
        ({"stream": 0}, 48, b"x" * 48, 400),
        ({"width": 0}, 48, b"x" * 48, 400),
        ({"width": 2000}, 48, b"x" * 48, 400),
        ({}, 47, b"x" * 47, 400),
        ({}, 1280 * 1280 * 4 + 1, b"", 413),
    ],
)
def test_invalid_frame_metadata_is_rejected_without_handler_invocation(
    server, path_values, content_length, payload, expected_status
):
    received = []
    server.set_chibi_frame_handler(lambda *frame: received.append(frame))
    token = get_token(server)
    stream = path_values.get("stream", 7)
    width = path_values.get("width", 4)
    height = path_values.get("height", 3)
    path = frame_path(token, stream=stream, width=width, height=height)
    headers = {"Content-Length": str(content_length)}

    status, _headers, _body = request(server, "POST", path, body=payload, headers=headers)

    assert status == expected_status
    assert received == []


def test_non_loopback_origin_is_rejected(server):
    token = get_token(server)
    status, _headers, _body = request(
        server,
        "POST",
        frame_path(token),
        body=b"x" * 48,
        headers={"Origin": "http://example.com"},
    )
    assert status == 403


def test_unknown_post_path_is_not_handled(server):
    status, _headers, _body = request(server, "POST", "/api/chibi/unknown", body=b"")
    assert status == 404


def test_clearing_handler_and_closing_server_stop_frame_invocation(server):
    received = []
    server.set_chibi_frame_handler(lambda *frame: received.append(frame))
    token = get_token(server)
    server.set_chibi_frame_handler(None)

    status, _headers, _body = request(
        server,
        "POST",
        frame_path(token),
        body=b"x" * 48,
    )
    assert status == 204
    assert received == []

    server.close()
    server.close()
    assert server._chibi_frame_handler is None
