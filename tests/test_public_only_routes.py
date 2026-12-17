import pytest
from fastapi.testclient import TestClient
from dse_collector import web
from dse_collector.admin_auth import COOKIE_NAME, new_session


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/auth/session"),
    ("POST", "/api/market/ai-analysis"),
    ("POST", "/api/market/ingestion"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/portfolio/real"),
    ("GET", "/api/agents/pipeline"),
    ("POST", "/api/agents/broker/order"),
    ("POST", "/api/agents/alerts/test-telegram"),
    ("POST", "/api/reports/daily-dispatch"),
])
def test_login_and_operational_controls_are_not_served(method, path, monkeypatch):
    monkeypatch.setenv("ADMIN_SESSION_SECRET", "public-only-test-session-32-characters")
    monkeypatch.setenv("ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-only-password")
    def never_called(**kwargs):
        raise AssertionError("A disabled control must not reach its handler")

    for route in web.app.routes:
        if getattr(route, "path_regex", None) and route.path_regex.fullmatch(path) and getattr(route, "dependant", None):
            monkeypatch.setattr(route.dependant, "call", never_called)
    for cookies in ({}, {COOKIE_NAME: new_session()}):
        client = TestClient(web.app, cookies=cookies)
        response = client.request(method, path)
        assert response.status_code == 404
        assert "set-cookie" not in response.headers


def test_collector_route_retains_its_own_token_guard(monkeypatch):
    monkeypatch.setattr(web.Settings, "from_env", lambda: type("Settings", (), {"cron_secret": "test-only-token"})())
    client = TestClient(web.app)
    assert client.post("/api/collector/run").status_code == 401
    assert client.post("/api/collector/historical/run").status_code == 401
