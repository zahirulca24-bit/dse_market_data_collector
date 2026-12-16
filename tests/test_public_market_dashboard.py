from fastapi.testclient import TestClient

from dse_collector import web
from dse_collector.dashboard import daily_history


class PublicMarketData:
    def latest_quotes(self):
        return [{"trade_code": "GP", "ltp": 232.6, "snapshot_at": "2026-12-15T08:10:00Z"}]

    def daily_history_for_symbol(self, symbol):
        assert symbol == "GP"
        return [
            {"trade_date": "2026-12-14", "close": 233.1, "source": "dse_archive_day_end"},
            {"trade_date": "2026-12-15", "close": 232.6, "source": "dse_archive_day_end"},
            {"trade_date": "2026-12-16", "close": 220, "source": "live_tape"},
        ]

    def quote_history(self, *args, **kwargs):
        raise AssertionError("Archive-only chart must not read or blend the live tape")


def test_public_stored_daily_chart_is_not_blended():
    result = daily_history(PublicMarketData(), "GP", archive_only=True)
    assert [(bar["time"], bar["close"]) for bar in result] == [
        ("2026-12-14", 233.1), ("2026-12-15", 232.6),
    ]


def test_public_quote_and_chart_do_not_need_credentials(monkeypatch):
    monkeypatch.setattr(web, "_storage", PublicMarketData)
    client = TestClient(web.app)
    quotes = client.get("/api/market/stocks")
    assert quotes.status_code == 200 and quotes.json()[0]["symbol"] == "GP"
    chart = client.get("/api/market/stocks/GP/daily-history?archive_only=true")
    assert chart.status_code == 200 and len(chart.json()) == 2


def test_sensitive_routes_still_require_admin():
    client = TestClient(web.app)
    assert client.get("/api/portfolio/real").status_code == 401
    assert client.post("/api/agents/broker/autopilot/run").status_code == 401
    assert client.post("/api/agents/alerts/test-telegram").status_code == 401
    assert client.post("/api/reports/daily-dispatch").status_code == 401
