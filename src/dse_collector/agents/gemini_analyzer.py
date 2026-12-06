import os
import json
import logging
from typing import Any
import httpx

logger = logging.getLogger("dse_collector.agents.gemini_analyzer")

GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"


def _rule_based_analysis(symbol: str, ltp: float, indicators: dict[str, Any], note: str = "") -> dict[str, Any]:
    """Deterministic technical analysis fallback when no LLM API is reachable."""
    ema20 = float(indicators.get("ema20") or 0)
    ema50 = float(indicators.get("ema50") or 0)
    rsi = float(indicators.get("rsi") or 50)
    hist = float(indicators.get("hist") or 0)
    support = float(indicators.get("support") or (ltp * 0.95 if ltp else 0))

    score = 0
    obs = []
    if ema20 and ltp > ema20:
        score += 1
        obs.append(f"Price (৳{ltp:.1f}) is trading above EMA20 (৳{ema20:.1f}), showing short-term strength.")
    elif ema20:
        score -= 1
        obs.append(f"Price (৳{ltp:.1f}) is below EMA20 (৳{ema20:.1f}), indicating short-term pressure.")

    if ema20 and ema50 and ema20 > ema50:
        score += 1
        obs.append(f"EMA20 (৳{ema20:.1f}) is above EMA50 (৳{ema50:.1f}), maintaining a bullish structure.")
    elif ema20 and ema50:
        score -= 1
        obs.append(f"EMA20 (৳{ema20:.1f}) is below EMA50 (৳{ema50:.1f}), reflecting a bearish trend.")

    if rsi < 32:
        score += 1
        obs.append(f"RSI(14) at {rsi:.1f} is in oversold territory; watch for a technical bounce.")
    elif rsi > 70:
        score -= 1
        obs.append(f"RSI(14) at {rsi:.1f} is overbought; pullback risk is elevated.")
    else:
        obs.append(f"RSI(14) is neutral at {rsi:.1f}.")

    if hist > 0:
        score += 1
    elif hist < 0:
        score -= 1

    if score >= 2:
        signal, sentiment, risk = "BUY", "Bullish", "Low"
        conf = 78
    elif score <= -2:
        signal, sentiment, risk = "SELL", "Bearish", "High"
        conf = 75
    else:
        signal, sentiment, risk = "NEUTRAL / HOLD", "Neutral", "Medium"
        conf = 65

    entry_low = round(ltp * 0.99, 1) if ltp else 0
    entry_high = round(ltp * 1.01, 1) if ltp else 0
    target = round(ltp * 1.08, 1) if ltp else 0
    sl = round(max(support * 0.98, ltp * 0.95), 1) if ltp else 0

    summary_bn = (
        f"{symbol}-এর বর্তমান মূল্য ৳{ltp:.1f} এবং RSI {rsi:.1f}। "
        f"টেকনিক্যাল ইন্ডিকেটর অনুযায়ী সিগন্যাল '{signal}' ({sentiment})।"
    )
    if note:
        obs.append(f"Note: {note}")

    return {
        "status": "success",
        "symbol": symbol,
        "analysis": {
            "signal": signal,
            "sentiment": sentiment,
            "confidence_pct": conf,
            "entry_range": f"৳{entry_low} - ৳{entry_high}",
            "target_price": f"৳{target} (+8.0%)",
            "stop_loss": f"৳{sl} (-5.0%)",
            "holding_period": "5 - 10 Trading Days",
            "summary_bengali": summary_bn,
            "key_observations": obs[:4],
            "risk_level": risk,
        },
    }


def analyze_stock_with_gemini(
    symbol: str,
    stock_info: dict[str, Any],
    history_slice: list[dict[str, Any]],
    indicators: dict[str, Any],
    custom_api_key: str | None = None,
) -> dict[str, Any]:
    """
    Analyzes the technical structure and momentum of a DSE stock using Google Gemini API.
    Provides actionable swing trading signal, entry zone, target, stop loss, and risk-reward commentary.
    """
    api_key = (custom_api_key or os.getenv("GEMINI_API_KEY", "")).strip()

    # Clean technical snapshot for Gemini prompt
    ltp = stock_info.get("ltp") or 0.0
    change = stock_info.get("change") or 0.0
    volume = stock_info.get("volume") or 0

    recent_candles = history_slice[-15:] if history_slice else []
    candles_summary = [
        f"Date: {c.get('time')} | O: {c.get('open')} | H: {c.get('high')} | L: {c.get('low')} | C: {c.get('close')} | Vol: {c.get('volume')}"
        for c in recent_candles
    ]

    prompt_text = f"""You are a senior quantitative stock market technical analyst specializing in the Dhaka Stock Exchange (DSE), Bangladesh.
Analyze the following technical setup for stock: {symbol}

[CURRENT MARKET DATA]
- Symbol: {symbol}
- Current LTP: ৳{ltp}
- Change: {change:+}
- Today's Volume: {volume:,}

[KEY TECHNICAL INDICATORS]
- EMA 20: ৳{indicators.get('ema20', 'N/A')}
- EMA 50: ৳{indicators.get('ema50', 'N/A')}
- RSI (14): {indicators.get('rsi', 'N/A')}
- MACD Line: {indicators.get('macd', 'N/A')}
- Signal Line: {indicators.get('signal', 'N/A')}
- MACD Histogram: {indicators.get('hist', 'N/A')}
- Support Level: ৳{indicators.get('support', 'N/A')}

[RECENT 15 DAILY CANDLES]
{chr(10).join(candles_summary)}

[DSE RULES CONSTRAINTS]
- DSE operates on T+2 settlement for delivery shares (no intraday shorting).
- All setups must be swing trading oriented (holding period 3 to 10 trading days).

Please return a structured JSON response with the following exact keys:
1. "signal": "STRONG BUY" | "BUY" | "NEUTRAL / HOLD" | "SELL" | "STRONG SELL"
2. "sentiment": "Bullish" | "Neutral" | "Bearish"
3. "confidence_pct": integer 50 to 95
4. "entry_range": string (e.g. "৳234 - ৳237")
5. "target_price": string (e.g. "৳255 (+8.5%)")
6. "stop_loss": string (e.g. "৳226 (-4.2%)")
7. "holding_period": string (e.g. "5 - 10 Trading Days")
8. "summary_bengali": 2-3 sentences concise technical verdict in clear Bengali language.
9. "key_observations": list of 3-4 bullet points in English regarding EMA trend, RSI momentum, and volume activity.
10. "risk_level": "Low" | "Medium" | "High"

Return ONLY valid JSON matching this schema."""

    custom = (custom_api_key or "").strip()
    groq_key = custom if custom.startswith("gsk_") else os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = "" if custom.startswith("gsk_") else (custom or os.getenv("GEMINI_API_KEY", "").strip())

    # 1. Try Groq API first (no geo-restrictions on Render)
    if groq_key:
        try:
            with httpx.Client(timeout=25.0) as client:
                resp = client.post(
                    GROQ_API_URL,
                    headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                    json={
                        "model": GROQ_MODEL,
                        "messages": [{"role": "user", "content": prompt_text}],
                        "temperature": 0.2,
                        "response_format": {"type": "json_object"},
                    },
                )
            if resp.status_code == 200:
                raw_text = resp.json()["choices"][0]["message"]["content"]
                return {"status": "success", "symbol": symbol, "analysis": json.loads(raw_text)}
            logger.warning("Groq API error (%s): %s", resp.status_code, resp.text[:200])
        except Exception:
            logger.exception("Groq analysis invocation failed")

    # 2. Try Gemini API
    if gemini_key:
        try:
            url = f"{GEMINI_API_URL}?key={gemini_key}"
            payload = {
                "contents": [{"parts": [{"text": prompt_text}]}],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
            }
            with httpx.Client(timeout=25.0) as client:
                resp = client.post(url, json=payload)
            if resp.status_code == 200:
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return {"status": "success", "symbol": symbol, "analysis": json.loads(raw_text)}
            logger.warning("Gemini API error (%s): %s", resp.status_code, resp.text[:200])
        except Exception:
            logger.exception("Gemini analysis invocation failed")

    # 3. Deterministic rule-based fallback (works without any API key or when geo-blocked)
    return _rule_based_analysis(symbol, float(ltp), indicators)
