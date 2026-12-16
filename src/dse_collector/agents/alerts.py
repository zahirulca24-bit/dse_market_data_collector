from __future__ import annotations

import datetime
import json
import logging
import math
import threading
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ..storage import SupabaseStorage
from .budget import evaluate_budget_watchlist

logger = logging.getLogger("dse_collector.agents.alerts")

# DSE Bangladesh Calendar & Trading Session (BST = UTC+6)
BST_OFFSET = datetime.timezone(datetime.timedelta(hours=6))

DSE_HOLIDAYS_2026 = {
    "2026-02-21": "Shaheed Day & International Mother Language Day",
    "2026-03-17": "National Children's Day",
    "2026-03-26": "Independence & National Day",
    "2026-04-14": "Pahela Baishakh (Bengali New Year)",
    "2026-05-01": "May Day",
    "2026-05-31": "Buddha Purnima",
    "2026-06-28": "Eid-ul-Azha",
    "2026-08-15": "National Mourning Day",
    "2026-08-26": "Janmashtami",
    "2026-09-05": "Eid-e-Milad-un-Nabi",
    "2026-10-20": "Durga Puja (Bijoya Dashami)",
    "2026-12-16": "Victory Day",
    "2026-12-25": "Christmas Day",
}

# Trading hours BST
SESSION_PRE_OPEN = datetime.time(9, 45)
SESSION_OPEN = datetime.time(10, 0)
SESSION_CLOSE = datetime.time(14, 20)
SESSION_POST_CLOSE = datetime.time(14, 30)

# In-memory storage for active alerts and history
_ACTIVE_RULES: list[dict[str, Any]] = []
_ALERT_HISTORY: list[dict[str, Any]] = []
_PENDING_TELEGRAM: list[dict[str, Any]] = []
_TELEGRAM_LOCK = threading.Lock()
MAX_SIGNAL_QUOTE_AGE_SECONDS = 300
MAX_TELEGRAM_ATTEMPTS = 3


def _market_now() -> datetime.datetime:
    return datetime.datetime.now(BST_OFFSET)


def positive_price(value: Any) -> float | None:
    try:
        price = float(value)
    except (ValueError, TypeError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def fresh_live_quotes(storage: SupabaseStorage, now: datetime.datetime) -> dict[str, dict[str, Any]]:
    """Only same-session, recent collector observations; never substitute OHLCV."""
    result = {}
    for row in storage.latest_quotes(1000):
        symbol, ltp = row.get("trade_code"), positive_price(row.get("ltp"))
        if not symbol or ltp is None:
            continue
        try:
            captured = datetime.datetime.fromisoformat(str(row.get("snapshot_at")).replace("Z", "+00:00"))
            if captured.tzinfo is None:
                continue
            captured = captured.astimezone(BST_OFFSET)
            age = (now - captured).total_seconds()
        except (TypeError, ValueError, OverflowError):
            continue
        if (captured.date() == now.date() and SESSION_OPEN <= captured.time() < SESSION_CLOSE
                and 0 <= age <= MAX_SIGNAL_QUOTE_AGE_SECONDS):
            result[str(symbol).upper()] = {**row, "ltp": ltp, "captured_at": captured}
    return result


def previous_market_date(now: datetime.datetime) -> str:
    date = now.date() - datetime.timedelta(days=1)
    while date.weekday() in (4, 5) or date.isoformat() in DSE_HOLIDAYS_2026:
        date -= datetime.timedelta(days=1)
    return date.isoformat()


def telegram_accepted(result: dict[str, Any]) -> bool:
    return result.get("status") == "success" and isinstance(result.get("message_id"), int)


def _attempt_telegram(token: str, chat_id: str, item: dict[str, Any], now: datetime.datetime) -> bool:
    item["attempts"] += 1
    reply = send_telegram_alert(token, chat_id, item["text"])
    receipt = item["receipt"]
    receipt.update(reply, attempts=item["attempts"])
    if telegram_accepted(reply):
        logger.info("Telegram accepted message_id=%s", reply["message_id"])
        return True
    if reply.get("status") == "retryable" and item["attempts"] < MAX_TELEGRAM_ATTEMPTS:
        delay = max(1, reply.get("retry_after_seconds", 60))
        item["next_attempt"] = now + datetime.timedelta(seconds=delay)
        if item["next_attempt"] <= item["expires"]:
            receipt["status"] = "pending"
            return False
    receipt["status"] = "failed" if reply.get("status") == "retryable" else reply.get("status", "unknown")
    logger.warning("Telegram delivery not confirmed; status=%s", receipt["status"])
    return False


def dispatch_telegram_signal(
    token: str, chat_id: str, text: str, now: datetime.datetime,
    *, observed_at: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Retry explicitly rejected throttled sends; never blindly resend an ambiguous response."""
    receipt: dict[str, Any] = {}
    item = {"text": text, "receipt": receipt, "attempts": 0, "destination": chat_id,
            "expires": (observed_at or now) + datetime.timedelta(seconds=MAX_SIGNAL_QUOTE_AGE_SECONDS)}
    with _TELEGRAM_LOCK:
        _attempt_telegram(token, chat_id, item, now)
        if receipt.get("status") == "pending":
            _PENDING_TELEGRAM.append(item)
    return receipt


def retry_pending_telegram(token: str, chat_id: str, now: datetime.datetime) -> int:
    accepted = 0
    with _TELEGRAM_LOCK:
        for item in _PENDING_TELEGRAM[:]:
            if item["expires"] < now or item["expires"].date() != now.date():
                item["receipt"]["status"] = "expired"
                _PENDING_TELEGRAM.remove(item)
            elif item["destination"] == chat_id and item["next_attempt"] <= now:
                accepted += int(_attempt_telegram(token, chat_id, item, now))
                if item["receipt"].get("status") != "pending":
                    _PENDING_TELEGRAM.remove(item)
    return accepted



def get_dse_clock(custom_dt: datetime.datetime | None = None) -> dict[str, Any]:
    """
    Returns the real-time status of the Dhaka Stock Exchange (DSE) market session.
    DSE operates Sunday to Thursday from 10:00 AM to 02:20 PM BST (UTC+6).
    """
    now = custom_dt or datetime.datetime.now(BST_OFFSET)
    today_str = now.strftime("%Y-%m-%d")
    current_time = now.time()
    weekday = now.weekday()  # Monday is 0, Sunday is 6, Friday is 4, Saturday is 5

    is_weekend = weekday in (4, 5)  # Friday & Saturday are weekends in Bangladesh
    holiday_name = DSE_HOLIDAYS_2026.get(today_str)
    is_holiday = bool(holiday_name)

    is_trading_day = (not is_weekend) and (not is_holiday)

    if not is_trading_day:
        state = "WEEKEND" if is_weekend else "HOLIDAY"
        status_text = f"Market Closed ({'Weekend' if is_weekend else holiday_name})"
    elif current_time < SESSION_PRE_OPEN:
        state = "PRE_MARKET"
        status_text = "Pre-market (Opening at 10:00 AM BST)"
    elif SESSION_PRE_OPEN <= current_time < SESSION_OPEN:
        state = "PRE_OPEN"
        status_text = "Order Entry / Pre-Opening Session (9:45 - 10:00 AM BST)"
    elif SESSION_OPEN <= current_time < SESSION_CLOSE:
        state = "OPEN"
        status_text = "Live Trading Session Open (10:00 AM - 2:20 PM BST)"
    elif SESSION_CLOSE <= current_time < SESSION_POST_CLOSE:
        state = "POST_CLOSE"
        status_text = "Post-Closing / Trade Adjustment (2:20 - 2:30 PM BST)"
    else:
        state = "CLOSED"
        status_text = "Market Closed for the Day (Closes at 2:20 PM BST)"

    # Calculate time to next open / close
    target_dt = now
    seconds_to_event = 0
    event_label = ""

    if state == "OPEN":
        close_dt = now.replace(hour=SESSION_CLOSE.hour, minute=SESSION_CLOSE.minute, second=0, microsecond=0)
        seconds_to_event = max(0, int((close_dt - now).total_seconds()))
        event_label = "Time until Market Close (02:20 PM BST)"
    else:
        # Next open
        days_ahead = 1
        if weekday == 3:  # Thursday -> Sunday (+3)
            days_ahead = 3
        elif weekday == 4:  # Friday -> Sunday (+2)
            days_ahead = 2
        elif weekday == 5:  # Saturday -> Sunday (+1)
            days_ahead = 1
        elif current_time < SESSION_OPEN and is_trading_day:
            days_ahead = 0

        next_open_date = now.date() + datetime.timedelta(days=days_ahead)
        open_dt = datetime.datetime.combine(next_open_date, SESSION_OPEN, tzinfo=BST_OFFSET)
        seconds_to_event = max(0, int((open_dt - now).total_seconds()))
        event_label = "Time until Next Market Open (10:00 AM BST)"

    return {
        "status": state,
        "state": state,
        "status_text": status_text,
        "is_trading_day": is_trading_day,
        "current_time_bst": now.strftime("%Y-%m-%d %H:%M:%S BST"),
        "timezone": "BST (UTC+6)",
        "trading_session": {
            "pre_open": "09:45 AM",
            "open": "10:00 AM",
            "close": "02:20 PM",
            "post_close": "02:30 PM",
            "trading_days": "Sunday through Thursday",
        },
        "seconds_to_event": seconds_to_event,
        "event_label": event_label,
        "holiday": holiday_name,
    }


def _telegram_reply(body: dict[str, Any], default_code: int | None = None) -> dict[str, Any]:
    result = body.get("result")
    if body.get("ok") is True and isinstance(result, dict) and isinstance(result.get("message_id"), int):
        return {"status": "success", "message_id": result["message_id"]}
    code = body.get("error_code", default_code)
    if code == 429:
        parameters = body.get("parameters") or {}
        retry_after = parameters.get("retry_after", 60)
        return {"status": "retryable", "retry_after_seconds": retry_after if isinstance(retry_after, int) else 60}
    return {"status": "error" if body.get("ok") is False else "unknown", "http_code": code}


def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    message: str,
    parse_mode: str = "HTML",
) -> dict[str, Any]:
    """
    Sends an instant alert message to a Telegram chat or channel via the Telegram Bot API.
    """
    if not bot_token or not chat_id:
        return {
            "status": "error",
            "message": "Bot token or Chat ID is missing.",
        }

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "DSEMarketCollector/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp_body = resp.read().decode("utf-8")
            result = json.loads(resp_body)
            return _telegram_reply(result)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            try:
                data = json.loads(exc.read())
                return _telegram_reply(data, default_code=429)
            except (ValueError, OSError):
                return {"status": "retryable", "retry_after_seconds": 60}
        logger.warning("Telegram rejected request: HTTP %s", exc.code)
        return {"status": "unknown" if exc.code >= 500 else "error", "http_code": exc.code}
    except Exception as exc:
        logger.warning("Telegram outcome unknown: %s", type(exc).__name__)
        return {"status": "unknown", "error_type": type(exc).__name__}


def send_webhook_alert(
    webhook_url: str,
    payload: dict[str, Any],
    secret_token: str | None = None,
) -> dict[str, Any]:
    """
    Dispatches a standardized JSON event webhook to any external subscriber (Slack, Discord, custom API).
    """
    if not webhook_url:
        return {"status": "error", "message": "Webhook URL is missing."}

    try:
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "DSEMarketCollector/1.0",
        }
        if secret_token:
            headers["X-DSE-Alert-Token"] = secret_token

        req = urllib.request.Request(webhook_url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {
                "status": "success",
                "http_status": resp.status,
                "response": resp.read().decode("utf-8", errors="ignore")[:500],
            }
    except Exception as exc:
        logger.warning("Webhook dispatch failed to %s: %s", webhook_url, exc)
        return {"status": "error", "message": str(exc)}


def format_telegram_alert(
    symbol: str,
    alert_type: str,
    price: float,
    threshold: float,
    message: str,
    extra: dict[str, Any] | None = None,
) -> str:
    """
    Formats a high-impact alert notification for Telegram in clean HTML.
    """
    emoji = "🔔"
    if "STOP" in alert_type.upper() or "BELOW" in alert_type.upper():
        emoji = "🛑"
    elif "TARGET" in alert_type.upper() or "PROFIT" in alert_type.upper():
        emoji = "🎯"
    elif "BREAKOUT" in alert_type.upper():
        emoji = "🚀"

    lines = [
        f"<b>{emoji} DSE ALERT: {symbol}</b>",
        f"<b>Trigger:</b> <code>{alert_type}</code>",
        f"<b>Current Price:</b> ৳{price:.2f}",
        f"<b>Trigger Level:</b> ৳{threshold:.2f}",
        f"<b>Note:</b> {message}",
        f"<b>Time:</b> <i>{datetime.datetime.now(BST_OFFSET).strftime('%I:%M:%S %p BST')}</i>",
    ]

    if extra:
        if "shares" in extra:
            lines.append(f"<b>Suggested Sized Shares:</b> <code>{extra['shares']}</code>")
        if "reward_risk" in extra:
            lines.append(f"<b>R:R:</b> <code>{extra['reward_risk']}:1</code>")

    lines.append("\n<i>⚡ DSE Autonomous Day-Trading Pipeline</i>")
    return "\n".join(lines)


def auto_populate_pipeline_alerts(storage: SupabaseStorage) -> list[dict[str, Any]]:
    """
    Reads approved setups from Agent 6 (Budget) and auto-generates monitoring rules:
    - Target Profit Alert (TP)
    - Hard Stop Loss Alert (SL)
    - Breakout Trigger Alert
    """
    global _ACTIVE_RULES
    sized_data = evaluate_budget_watchlist(storage)
    orders = sized_data.get("orders", [])

    created_rules: list[dict[str, Any]] = []

    now = _market_now()
    today = now.date().isoformat()
    required_history_date = previous_market_date(now)
    triggered_today = {
        r["id"]: r["last_triggered_at"] for r in _ACTIVE_RULES
        if str(r.get("last_triggered_at", ""))[:10] == today and r.get("status") == "TRIGGERED"
    }
    for o in orders:
        if o.get("history_date") != required_history_date:
            continue
        sym = o["symbol"]
        entry = float(o["entry_price"])
        stop = float(o["stop_loss"])
        target = float(o["target_price"])
        shares = int(o.get("final_shares", 100))
        rr = float(o.get("reward_risk", 2.0))

        # 1. Take Profit Rule
        tp_rule = {
            "id": f"{sym.lower()}-tp-target",
            "symbol": sym,
            "rule_type": "PRICE_ABOVE",
            "threshold": target,
            "current_price": entry,
            "label": f"Take Profit Target (TP) reached at ৳{target}",
            "severity": "PROFIT",
            "status": "ACTIVE",
            "shares": shares,
            "reward_risk": rr,
            "channels": ["telegram", "webhook", "in_app"],
            "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        created_rules.append(tp_rule)

        # 2. Stop Loss Rule
        sl_rule = {
            "id": f"{sym.lower()}-sl-stop",
            "symbol": sym,
            "rule_type": "PRICE_BELOW",
            "threshold": stop,
            "current_price": entry,
            "label": f"Hard Stop Loss Floor touched at ৳{stop}",
            "severity": "DANGER",
            "status": "ACTIVE",
            "shares": shares,
            "reward_risk": rr,
            "channels": ["telegram", "webhook", "in_app"],
            "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        created_rules.append(sl_rule)

    for rule in created_rules:
        if rule["id"] in triggered_today:
            rule.update(status="TRIGGERED", last_triggered_at=triggered_today[rule["id"]])
    _ACTIVE_RULES = created_rules
    return created_rules


def check_and_evaluate_alerts(
    storage: SupabaseStorage,
    telegram_bot_token: str | None = None,
    telegram_chat_id: str | None = None,
    webhook_url: str | None = None,
) -> dict[str, Any]:
    """
    Evaluates all active rules against real-time quotes, records fired alerts, and
    dispatches notifications if channels are configured.
    """
    global _ACTIVE_RULES, _ALERT_HISTORY

    now = _market_now()
    clock = get_dse_clock(now)
    fired_alerts: list[dict[str, Any]] = []
    accepted = 0
    quotes = fresh_live_quotes(storage, now) if clock.get("state") == "OPEN" else {}
    if clock.get("state") == "OPEN" and telegram_bot_token and telegram_chat_id:
        accepted += retry_pending_telegram(telegram_bot_token, telegram_chat_id, now)

    if quotes:
        # Do not carry yesterday's rule state into a new trading day.
        today = now.date().isoformat()
        if not _ACTIVE_RULES or any(str(r.get("created_at", ""))[:10] != today for r in _ACTIVE_RULES):
            auto_populate_pipeline_alerts(storage)

    for rule in _ACTIVE_RULES:
        if rule.get("status") != "ACTIVE":
            continue

        sym = rule["symbol"]
        thresh = float(rule["threshold"])
        rule_type = rule["rule_type"]

        quote = quotes.get(sym.upper())
        if quote is None:
            continue
        ltp = quote["ltp"]

        rule["current_price"] = ltp

        triggered = False
        trigger_reason = ""

        if rule_type == "PRICE_ABOVE" and ltp >= thresh:
            triggered = True
            trigger_reason = f"LTP ৳{ltp:.2f} reached or crossed target price ৳{thresh:.2f}"
        elif rule_type == "PRICE_BELOW" and ltp <= thresh:
            triggered = True
            trigger_reason = f"LTP ৳{ltp:.2f} breached stop loss floor ৳{thresh:.2f}"
        elif rule_type == "PCT_MOVE":
            prev_close = positive_price(quote.get("yesterday_close"))
            if prev_close is not None:
                pct = ((ltp - prev_close) / prev_close) * 100.0
                if abs(pct) >= thresh:
                    triggered = True
                    trigger_reason = f"Intraday move {pct:+.2f}% reached threshold ±{thresh:.1f}%"

        if triggered:
            rule["status"] = "TRIGGERED"
            rule["last_triggered_at"] = now.strftime("%Y-%m-%d %H:%M:%S")

            alert_event = {
                "alert_id": rule["id"],
                "symbol": sym,
                "rule_type": rule_type,
                "trigger_price": ltp,
                "threshold": thresh,
                "message": trigger_reason,
                "severity": rule.get("severity", "INFO"),
                "triggered_at": rule["last_triggered_at"],
                "dispatch_results": {},
            }

            # Optional dispatch to Telegram
            if telegram_bot_token and telegram_chat_id:
                formatted_msg = format_telegram_alert(
                    symbol=sym,
                    alert_type=rule_type,
                    price=ltp,
                    threshold=thresh,
                    message=trigger_reason,
                    extra={"shares": rule.get("shares"), "reward_risk": rule.get("reward_risk")},
                )
                tg_res = dispatch_telegram_signal(
                    telegram_bot_token, telegram_chat_id, formatted_msg, now, observed_at=quote["captured_at"])
                accepted += int(telegram_accepted(tg_res))
                alert_event["dispatch_results"]["telegram"] = tg_res

            # Optional dispatch to Webhook
            if webhook_url:
                wh_res = send_webhook_alert(webhook_url, alert_event)
                alert_event["dispatch_results"]["webhook"] = wh_res

            fired_alerts.append(alert_event)
            _ALERT_HISTORY.insert(0, alert_event)

    return {
        "status": "success",
        "clock": clock,
        "total_rules": len(_ACTIVE_RULES),
        "active_rules_count": sum(1 for r in _ACTIVE_RULES if r.get("status") == "ACTIVE"),
        "fired_alerts_count": len(fired_alerts),
        "fresh_quote_count": len(quotes),
        "telegram_accepted_count": accepted,
        "telegram_pending_count": len(_PENDING_TELEGRAM),
        "fired_alerts": fired_alerts,
        "recent_history": _ALERT_HISTORY[:15],
        "rules": _ACTIVE_RULES,
    }
