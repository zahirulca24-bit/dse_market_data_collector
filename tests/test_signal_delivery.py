import datetime as dt
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dse_collector.agents import alerts, broker, reports_engine


class Storage:
    def __init__(self, captured, price=120, prev=100):
        self.quotes = [{"trade_code": "TEST", "snapshot_at": captured, "ltp": price, "yesterday_close": prev}]
    def latest_quotes(self, limit=1000):
        return self.quotes
    def daily_history_for_symbol(self, *args, **kwargs):
        return [{"trade_date": "2024-09-15", "close": 90}]


@pytest.fixture
def market(monkeypatch):
    current = [dt.datetime(2026, 12, 17, 11, tzinfo=alerts.BST_OFFSET)]
    monkeypatch.setattr(alerts, "_market_now", lambda: current[0], raising=False)
    monkeypatch.setattr(alerts, "get_dse_clock", lambda *_: {"state": "OPEN"})
    monkeypatch.setattr(alerts, "_ALERT_HISTORY", [])
    monkeypatch.setattr(alerts, "_PENDING_TELEGRAM", [], raising=False)
    monkeypatch.setattr(alerts, "_ACTIVE_RULES", [
        {"id": "r1", "symbol": "TEST", "rule_type": "PRICE_BELOW", "threshold": 100,
         "created_at": str(current[0].date()), "current_price": 90, "status": "ACTIVE"}])
    return current


@pytest.mark.parametrize("captured", [None, "2026-12-16T11:00:00+06:00", "2026-12-17T10:54:59+06:00",
    "2026-12-17T11:01:00+06:00", "2026-12-17T11:00:00", "invalid"])
def test_invalid_or_stale_quotes_do_not_fire(market, monkeypatch, captured):
    send = Mock()
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    out = alerts.check_and_evaluate_alerts(Storage(captured, 90), "fake", "fake")
    assert out["fired_alerts_count"] == 0
    send.assert_not_called()


def test_oldest_daily_price_is_not_used(market, monkeypatch):
    send = Mock()
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    out = alerts.check_and_evaluate_alerts(Storage(market[0].isoformat()), "fake", "fake")
    assert out["fired_alerts_count"] == 0
    send.assert_not_called()


def test_percentage_uses_yesterday_close_per_symbol(market, monkeypatch):
    for idx in range(2):
        alerts._ACTIVE_RULES.append({"id": str(idx), "symbol": "TEST", "rule_type": "PCT_MOVE",
            "threshold": 5, "status": "ACTIVE", "created_at": str(market[0].date())})
    send = Mock(return_value={"status": "success", "message_id": 8})
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    out = alerts.check_and_evaluate_alerts(Storage(market[0].isoformat()), "fake", "fake")
    assert out["fired_alerts_count"] == 2
    assert out["telegram_accepted_count"] == 2
    assert send.call_count == 2


def test_throttled_delivery_retries_without_regenerating_signal(market, monkeypatch):
    send = Mock(side_effect=[{"status": "retryable", "retry_after_seconds": 10}, {"status": "success", "message_id": 9}])
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    data = Storage(market[0].isoformat(), 95)
    first = alerts.check_and_evaluate_alerts(data, "fake", "fake")
    assert first["fired_alerts_count"] == 1
    assert first["telegram_accepted_count"] == 0
    assert first["telegram_pending_count"] == 1
    assert alerts.check_and_evaluate_alerts(data, "fake", "fake")["telegram_accepted_count"] == 0
    market[0] += dt.timedelta(seconds=11)
    second = alerts.check_and_evaluate_alerts(data, "fake", "fake")
    assert second["fired_alerts_count"] == 0 and second["telegram_accepted_count"] == 1
    assert len(alerts._ALERT_HISTORY) == 1 and send.call_count == 2


def test_unknown_delivery_is_not_retried(market, monkeypatch):
    send = Mock(return_value={"status": "unknown"})
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    data = Storage(market[0].isoformat(), 95)
    first = alerts.check_and_evaluate_alerts(data, "fake", "fake")
    assert first["fired_alerts_count"] == 1 and first["telegram_accepted_count"] == 0
    assert first["telegram_pending_count"] == 0
    alerts.check_and_evaluate_alerts(data, "fake", "fake")
    send.assert_called_once()


def test_stale_quote_does_not_close_paper_position(market, monkeypatch):
    account = {"positions": {"TEST": {"settlement_date": "2026-12-01", "stop_loss": 100,
               "take_profit": 160}}, "cash_balance": 0}
    monkeypatch.setattr(broker, "load_paper_account", lambda: account)
    monkeypatch.setattr(broker, "get_account_summary", lambda *_: {})
    monkeypatch.setattr(broker, "save_paper_account", Mock())
    closer = Mock(return_value={"status": "success"})
    monkeypatch.setattr(broker, "close_paper_position", closer)
    broker.evaluate_autopilot_paper_trades(Storage("2026-12-16T11:00:00+06:00", 95))
    closer.assert_not_called()


@pytest.mark.parametrize("delivery_status", ["error", "unknown", "retryable"])
def test_failed_daily_report_not_marked_sent(monkeypatch, delivery_status):
    monkeypatch.setattr(reports_engine, "_load_reports_state", lambda: {"last_dispatched_date": None})
    monkeypatch.setattr(reports_engine, "get_daily_statement", lambda *_: {})
    save = Mock()
    monkeypatch.setattr(reports_engine, "_save_reports_state", save)
    monkeypatch.setattr(reports_engine, "send_telegram_alert", lambda *_: {"status": delivery_status})
    result = reports_engine.dispatch_market_close_daily_report(None, "fake", "fake")
    assert result["status"] != "success"
    save.assert_not_called()


def test_stale_history_cannot_create_a_new_rule(market, monkeypatch):
    monkeypatch.setattr(alerts, "evaluate_budget_watchlist", lambda *_: {"orders": [
        {"symbol": "TEST", "history_date": "2026-12-06", "entry_price": 100, "stop_loss": 95, "target_price": 110}
    ]})
    assert alerts.auto_populate_pipeline_alerts(object()) == []


def test_stale_history_cannot_create_a_paper_buy(market, monkeypatch):
    from dse_collector.agents import scanner, entry
    account = {"positions": {}, "cash_balance": 90000}
    monkeypatch.setattr(broker, "load_paper_account", lambda: account)
    monkeypatch.setattr(broker, "get_account_summary", lambda *_: {})
    monkeypatch.setattr(broker, "save_paper_account", Mock())
    monkeypatch.setattr(scanner, "run_scanner", lambda *_a, **_k: {"candidates": [
        {"symbol": "TEST", "date": "2026-12-06"}
    ]})
    entry_eval = Mock()
    order = Mock()
    monkeypatch.setattr(entry, "evaluate_all_candidates", entry_eval)
    monkeypatch.setattr(broker, "place_paper_order", order)
    broker.evaluate_autopilot_paper_trades(Storage(market[0].isoformat(), 120))
    entry_eval.assert_not_called()
    order.assert_not_called()


def test_telegram_429_and_receipt_are_distinct():
    assert alerts._telegram_reply({"ok": False, "error_code": 429,
                                    "parameters": {"retry_after": 11}}) == {
        "status": "retryable", "retry_after_seconds": 11}
    assert not alerts.telegram_accepted(alerts._telegram_reply({"ok": True, "result": {}}))
    assert alerts.telegram_accepted(alerts._telegram_reply({"ok": True, "result": {"message_id": 46}}))


def test_retry_expires_instead_of_sending_an_old_signal(market, monkeypatch):
    send = Mock(return_value={"status": "retryable", "retry_after_seconds": 1})
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    receipt = alerts.dispatch_telegram_signal("fake", "fake", "synthetic", market[0])
    market[0] += dt.timedelta(seconds=301)
    assert alerts.retry_pending_telegram("fake", "fake", market[0]) == 0
    assert receipt["status"] == "expired"
    send.assert_called_once()


@pytest.mark.parametrize("status,rows", [("skipped", 0), ("locked", 0), ("success", 0)])
def test_scheduler_skips_signal_evaluation_if_collection_did_not_save_rows(monkeypatch, status, rows):
    import asyncio
    from dse_collector import web
    settings = SimpleNamespace(collector_interval_seconds=120, supabase_url="fake", supabase_service_role_key="fake")
    monkeypatch.setattr(web.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(web, "SupabaseStorage", lambda *_: object())
    monkeypatch.setattr(web, "run_historical_batch", lambda *_: {})
    monkeypatch.setattr(web, "collect_once", lambda *_: {"status": status, "rows_collected": rows})
    monkeypatch.setattr(web, "get_dse_clock", lambda: {"state": "OPEN"})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake")
    alert = Mock()
    auto = Mock()
    monkeypatch.setattr(web, "check_and_evaluate_alerts", alert)
    monkeypatch.setattr(web, "evaluate_autopilot_paper_trades", auto)
    ticks = iter((None,))
    async def sleep(_):
        if next(ticks, False) is False:
            raise asyncio.CancelledError
    monkeypatch.setattr(web.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(web._historical_scheduler_loop())
    alert.assert_not_called()
    auto.assert_not_called()


def test_retry_deadline_is_based_on_quote_age_not_on_first_send(market, monkeypatch):
    send = Mock(return_value={"status": "retryable", "retry_after_seconds": 11})
    monkeypatch.setattr(alerts, "send_telegram_alert", send)
    observation = market[0] - dt.timedelta(seconds=290)
    receipt = alerts.dispatch_telegram_signal("fake", "fake", "synthetic", market[0], observed_at=observation)
    assert receipt["status"] == "failed"  # Retry would run after quote expiry.
    assert not alerts._PENDING_TELEGRAM
    send.assert_called_once()
