from __future__ import annotations

import pytest
from starlette.websockets import WebSocketDisconnect

from ssd_studio.api.auth import DEV_SERVER_PORT, WS_CLOSE_FORBIDDEN, WS_CLOSE_UNAUTHENTICATED

TEST_PORT = 8765
ORIGIN = f"http://127.0.0.1:{TEST_PORT}"
API = "/api/studio/projects"


def test_requests_without_session_are_rejected(make_studio) -> None:
    studio = make_studio(login=False)
    response = studio.client.get(API)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    page = studio.client.get("/")
    assert page.status_code == 401
    assert page.headers["content-type"].startswith("text/plain")
    # 마운트 지점(/agent/...)도 같은 검사를 받는다.
    assert studio.client.get("/agent/ws/provider/x").status_code == 401


def test_bootstrap_sets_strict_session_cookie(make_studio) -> None:
    studio = make_studio(login=False)
    response = studio.client.get(studio.auth.bootstrap_path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    name, _, rest = cookie.partition("=")
    value = rest.split(";", 1)[0]
    assert name == f"ssd_studio_session_{TEST_PORT}"
    assert value and value != studio.auth.token
    attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "samesite=strict", "path=/"} <= attributes
    assert studio.client.get(API).status_code == 200
    # 토큰은 서버가 도는 동안 다시 쓸 수 있고, 매번 새 세션을 만든다.
    again = studio.client.get(studio.auth.bootstrap_path, follow_redirects=False)
    assert again.headers["set-cookie"].split(";", 1)[0] != cookie.split(";", 1)[0]


def test_desktop_bootstrap_is_single_use_and_browser_bootstrap_still_works(make_studio) -> None:
    studio = make_studio(login=False)
    desktop_url = studio.auth.desktop_bootstrap_url()
    assert desktop_url != studio.auth.bootstrap_url()
    first = studio.client.get(desktop_url, follow_redirects=False)
    assert first.status_code == 303 and "set-cookie" in first.headers
    assert studio.client.get(API).status_code == 200

    second = studio.client.get(desktop_url, follow_redirects=False)
    assert second.status_code == 401 and "set-cookie" not in second.headers
    browser = studio.client.get(studio.auth.bootstrap_path, follow_redirects=False)
    assert browser.status_code == 303 and "set-cookie" in browser.headers


def test_cross_site_bootstrap_hops_through_same_origin_page(make_studio) -> None:
    # POSIX의 file:// 이동 페이지에서 오면 체인이 cross-site라,
    # 303이면 `/`에 Strict 쿠키가 안 실린다.
    studio = make_studio(login=False)
    response = studio.client.get(
        studio.auth.bootstrap_path,
        headers={"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "url=/'" in response.text and studio.auth.token not in response.text
    assert response.headers["set-cookie"].startswith(f"ssd_studio_session_{TEST_PORT}=")
    # 이동 페이지가 연 `/`는 같은 출처 탐색이다.
    page = studio.client.get("/", headers={"sec-fetch-site": "same-origin"})
    assert page.status_code != 401 and page.status_code != 403
    assert studio.client.get(API).status_code == 200


def test_wrong_token_and_foreign_host_cannot_bootstrap(make_studio) -> None:
    studio = make_studio(login=False)
    wrong = studio.client.get("/_studio/bootstrap/wrong-token", follow_redirects=False)
    assert wrong.status_code == 401 and "set-cookie" not in wrong.headers
    rebinding = studio.client.get(
        studio.auth.bootstrap_path, headers={"host": f"evil.example:{TEST_PORT}"}
    )
    assert rebinding.status_code == 403 and "set-cookie" not in rebinding.headers
    assert studio.client.get(API).status_code == 401


def test_forged_session_cookie_is_rejected(make_studio) -> None:
    studio = make_studio(login=False)
    studio.client.cookies.set(studio.auth.cookie_name, studio.auth.token)
    assert studio.client.get(API).status_code == 401


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"host": f"localhost:{TEST_PORT}"}, 200),
        ({"host": f"evil.example:{TEST_PORT}"}, 403),
        ({"host": "127.0.0.1:9999"}, 403),
        ({"host": f"127.0.0.1:{DEV_SERVER_PORT}"}, 403),
        ({"origin": ORIGIN}, 200),
        ({"origin": "http://evil.example"}, 403),
        ({"origin": "null"}, 403),
        ({"origin": f"http://localhost:{DEV_SERVER_PORT}"}, 403),
        ({"sec-fetch-site": "same-origin"}, 200),
        ({"sec-fetch-site": "none"}, 200),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
    ],
)
def test_host_origin_and_fetch_metadata(make_studio, headers: dict[str, str], status: int) -> None:
    studio = make_studio()
    response = studio.client.get(API, headers=headers)
    assert response.status_code == status
    if status == 403:
        assert response.json()["error"]["code"] == "forbidden"
    # 정적 파일 쪽도 같은 규칙
    assert (studio.client.get("/", headers=headers).status_code == 403) == (status == 403)


def test_dev_mode_allows_vite_origin_only(make_studio) -> None:
    studio = make_studio(dev=True)
    vite = {"host": f"127.0.0.1:{DEV_SERVER_PORT}", "origin": f"http://localhost:{DEV_SERVER_PORT}"}
    assert studio.client.get(API, headers=vite).status_code == 200
    assert studio.client.get(API, headers={"origin": "http://127.0.0.1:3000"}).status_code == 403


def test_events_websocket_requires_session(make_studio) -> None:
    studio = make_studio(login=False)
    url = studio.ws_url("/api/studio/events")
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        studio.client.websocket_connect(url, headers={"origin": ORIGIN}) as ws,
    ):
        ws.receive_text()
    assert closed.value.code == WS_CLOSE_UNAUTHENTICATED


def test_terminal_websocket_requires_session(make_studio) -> None:
    studio = make_studio(login=False)
    url = studio.ws_url("/api/studio/terminals/any/ws")
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        studio.client.websocket_connect(url, headers={"origin": ORIGIN}) as ws,
    ):
        ws.receive_text()
    assert closed.value.code == WS_CLOSE_UNAUTHENTICATED


@pytest.mark.parametrize(
    "headers",
    [
        {},  # WebSocket은 Origin이 반드시 있어야 한다.
        {"origin": "http://evil.example"},
        {"origin": ORIGIN, "host": f"evil.example:{TEST_PORT}"},
    ],
)
def test_websocket_from_foreign_origin_is_refused(make_studio, headers: dict[str, str]) -> None:
    studio = make_studio()
    url = studio.ws_url("/api/studio/events")
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        studio.client.websocket_connect(url, headers=headers),
    ):
        pass
    assert closed.value.code == WS_CLOSE_FORBIDDEN


def test_events_websocket_delivers_changes(make_studio, tmp_path) -> None:
    studio = make_studio()
    url = studio.ws_url("/api/studio/events")
    with studio.client.websocket_connect(url, headers={"origin": ORIGIN}) as ws:
        response = studio.client.post(API, json={"path": str(tmp_path)})
        assert response.status_code == 200
        assert ws.receive_json() == {
            "type": "projects_changed",
            "project_id": response.json()["id"],
        }


def test_unknown_websocket_path_is_closed(make_studio) -> None:
    studio = make_studio()
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        studio.client.websocket_connect(studio.ws_url("/nope"), headers={"origin": ORIGIN}),
    ):
        pass
    assert closed.value.code == 1008
