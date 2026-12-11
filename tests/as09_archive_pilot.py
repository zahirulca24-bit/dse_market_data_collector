from dse_collector.historical import fetch_historical_data
import math
expected = {"2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}
failed = []
for symbol in ("GP", "BRACBANK", "SQURPHARMA"):
    try:
        rows = fetch_historical_data(symbol, "2026-12-07", "2026-12-10")
        assert len(rows) == 4, f"expected 4 rows, got {len(rows)}"
        assert {r["trade_date"] for r in rows} == expected
        for r in rows:
            assert r["trade_code"] == symbol
            assert all(isinstance(r[k], (float, int)) and math.isfinite(r[k]) and r[k] > 0 for k in ("open", "high", "low", "close"))
            assert r["low"] <= min(r["open"], r["close"]) <= max(r["open"], r["close"]) <= r["high"]
            assert r["volume"] >= 0
        print(f"{symbol}: PASS {len(rows)} rows")
    except Exception as exc:
        failed.append(symbol)
        print(f"{symbol}: FAIL {type(exc).__name__}: {exc}")
assert not failed, f"Failed stocks: {failed}"
