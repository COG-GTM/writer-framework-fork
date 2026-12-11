import base64
import types

import fastapi
import fastapi.testclient
import pytest
import writer.serve
from writer import auth

from tests.backend import test_basicauth_dir

FORGED_SESSION_ID = "a" * 64


def _protected_app() -> fastapi.FastAPI:
    app = fastapi.FastAPI()

    @app.get("/protected")
    async def protected():
        return {"ok": True}

    @app.post("/api/init")
    async def init():
        return {"ok": True}

    return app


def _basic_auth_header(username: str, password: str) -> dict:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _oidc_app(monkeypatch, init_status: str = "ok"):
    app = _protected_app()
    oidc = auth.Oidc(
        client_id="client-id",
        client_secret="client-secret",
        host_url="http://localhost",
        url_authorize="https://issuer.example/authorize",
        url_oauthtoken="https://issuer.example/token",
    )
    oidc.register(app)
    monkeypatch.setattr(oidc.authlib, "fetch_token", lambda **kwargs: {"access_token": "token"})

    class FakeAppRunner:
        async def init_session(self, payload):
            return types.SimpleNamespace(status=init_status)

    monkeypatch.setattr(writer.serve, "app_runner", lambda asgi_app: FakeAppRunner())
    return app


class TestAuth:

    def test_basicauth_authentication_module_should_ask_user_to_write_basic_auth(self):
        """
        This test verifies that a user has to authenticate when the basic auth module is active.

        """
        asgi_app: fastapi.FastAPI = writer.serve.get_asgi_app(test_basicauth_dir, "run")
        with fastapi.testclient.TestClient(asgi_app) as client:
            res = client.get("/api/init")
            assert res.status_code == 401

    def test_basicauth_authentication_module_should_accept_user_using_authorization(self):
        """
        This test verifies that a user can use the application when providing basic auth credentials.

        """
        asgi_app: fastapi.FastAPI = writer.serve.get_asgi_app(test_basicauth_dir, "run")
        with fastapi.testclient.TestClient(asgi_app) as client:
            res = client.get("/static/file.js", auth=("admin", "admin"))
            assert res.status_code == 200

    def test_basicauth_authentication_module_disabled_when_server_setup_hook_is_disabled(self):
        """
        This test verifies that a user bypass the authentication when server setup hook is disabled.
        """
        asgi_app: fastapi.FastAPI = writer.serve.get_asgi_app(test_basicauth_dir, "run", enable_server_setup=False)
        with fastapi.testclient.TestClient(asgi_app) as client:
            res = client.get("/api/init")
            assert res.status_code == 405

    def test_basicauth_callback_mode_still_checks_password(self):
        callback_calls = []
        app = _protected_app()
        auth.BasicAuth(login="admin", password="admin", delay_after_failure=0).register(
            app, callback=lambda request, session_id, data: callback_calls.append(data)
        )
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers=_basic_auth_header("admin", "wrong-password"))
            assert res.status_code == 401
            res = client.get("/protected", headers=_basic_auth_header("someone", "admin"))
            assert res.status_code == 401
            assert callback_calls == []

            res = client.get("/protected", headers=_basic_auth_header("admin", "admin"))
            assert res.status_code == 200
            assert callback_calls == [{"username": "admin"}]

    def test_basicauth_callback_can_still_reject_valid_credentials(self):
        def reject(request, session_id, data):
            raise auth.Unauthorized(message="Not allowed")

        app = _protected_app()
        auth.BasicAuth(login="admin", password="admin", delay_after_failure=0).register(app, callback=reject)
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers=_basic_auth_header("admin", "admin"))
            assert res.status_code == 401

    def test_basicauth_rejects_malformed_authorization_header(self):
        app = _protected_app()
        auth.BasicAuth(login="admin", password="admin", delay_after_failure=0).register(app)
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers={"Authorization": "Basic not-base64!"})
            assert res.status_code == 401

    def test_oidc_rejects_forged_session_cookie(self, monkeypatch):
        app = _oidc_app(monkeypatch)
        with fastapi.testclient.TestClient(app) as client:
            client.cookies.set("session", FORGED_SESSION_ID)
            res = client.get("/protected", follow_redirects=False)
            assert res.status_code in (302, 307)
            assert res.headers["location"].startswith("https://issuer.example/authorize")

    def test_oidc_host_header_cannot_make_route_public(self, monkeypatch):
        app = _oidc_app(monkeypatch)
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers={"host": "testserver/authorize#"}, follow_redirects=False)
            assert res.status_code in (302, 307)

    def test_oidc_accepts_session_cookie_issued_by_callback(self, monkeypatch):
        app = _oidc_app(monkeypatch)
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/authorize?code=abc&state=xyz", follow_redirects=False)
            assert res.status_code in (302, 307)
            issued_session_id = res.cookies.get("session")
            assert issued_session_id is not None
            assert issued_session_id != FORGED_SESSION_ID

            res = client.get("/protected", follow_redirects=False)
            assert res.status_code == 200

    def test_oidc_session_cookie_is_single_use_after_init(self, monkeypatch):
        app = _oidc_app(monkeypatch)
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/authorize?code=abc&state=xyz", follow_redirects=False)
            assert res.cookies.get("session") is not None

            assert client.post("/api/init", follow_redirects=False).status_code == 200
            res = client.get("/protected", follow_redirects=False)
            assert res.status_code in (302, 307)

    def test_oidc_get_on_init_does_not_consume_grant(self, monkeypatch):
        app = _oidc_app(monkeypatch)
        with fastapi.testclient.TestClient(app) as client:
            client.get("/authorize?code=abc&state=xyz", follow_redirects=False)
            assert client.get("/api/init", follow_redirects=False).status_code == 405
            assert client.post("/api/init", follow_redirects=False).status_code == 200

    def test_oidc_does_not_issue_session_rejected_by_app(self, monkeypatch):
        app = _oidc_app(monkeypatch, init_status="error")
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/authorize?code=abc&state=xyz", follow_redirects=False)
            assert res.status_code == 401
            assert res.cookies.get("session") is None

    def test_basicauth_accepts_extra_spaces_after_scheme(self):
        app = _protected_app()
        auth.BasicAuth(login="admin", password="admin", delay_after_failure=0).register(app)
        token = _basic_auth_header("admin", "admin")["Authorization"].split(" ", 1)[1]
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers={"Authorization": f"Basic   {token}"})
            assert res.status_code == 200

    def test_basicauth_without_configured_credentials_rejects(self):
        app = _protected_app()
        auth.BasicAuth(login=None, password=None, delay_after_failure=0, block_user_after_failure=False).register(
            app, callback=lambda request, session_id, userinfo: None
        )
        with fastapi.testclient.TestClient(app) as client:
            res = client.get("/protected", headers=_basic_auth_header("admin", "admin"))
            assert res.status_code == 401

    @pytest.mark.parametrize("path,expected_path", [
        ("", "/"),
        ("http://localhost", "/"),
        ("http://localhost/", "/"),
        ("http://localhost/any", "/any"),
        ("http://localhost/any/", "/any/"),
        ("/any/yolo", "/any/yolo")
    ])
    def test_url_path_scenarios(self, path: str, expected_path: str):
        assert auth.urlpath(path) == expected_path

    @pytest.mark.parametrize("path,expected_path", [
        ("/", ""),
        ("/yolo", "yolo"),
        ("/yolo/", "yolo"),
        ("http://localhost", "http://localhost"),
        ("http://localhost/", "http://localhost"),
        ("http://localhost/any", "http://localhost/any"),
        ("http://localhost/any/", "http://localhost/any")
    ])
    def test_url_split_scenarios(self, path: str, expected_path: str):
        assert auth.urlstrip(path) == expected_path

    @pytest.mark.parametrize("path1,path2,expected_path", [
        ("/", "any", "/any"),
        ("", "any", "any"),
        ("/yolo", "any", "/yolo/any"),
        ("/yolo", "/any", "/yolo/any"),
        ("http://localhost", "any", "http://localhost/any"),
        ("http://localhost/", "/any", "http://localhost/any"),
        ("http://localhost/yolo", "/any", "http://localhost/yolo/any"),
    ])
    def test_urljoin_scenarios(self, path1: str, path2, expected_path: str):
        assert auth.urljoin(path1, path2) == expected_path
