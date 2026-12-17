from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dse_collector.config import Settings
from dse_collector.historical import fetch_historical_data
from dse_collector.storage import SupabaseStorage


def main() -> None:
    settings = Settings.from_env()
    storage = SupabaseStorage(settings.supabase_url, settings.supabase_service_role_key)

    today = date.today()
    today_iso = today.isoformat()
    phase_start = "2026-07-01"

    print(f"Checking dse_daily_history coverage ({phase_start} -> {today_iso})...")
    stats = storage.history_monitoring_stats(phase_start, today_iso)
    latest_by_symbol: dict[str, str] = {}
    for row in stats:
        sym = str(row.get("trade_code") or "").upper()
        latest = str(row.get("latest_date") or "")
        if sym and latest:
            latest_by_symbol[sym] = latest

    live_symbols = sorted(
        {
            str(row.get("trade_code") or "").upper()
            for row in storage.latest_quotes(1000)
            if row.get("trade_code")
        }
    )
    if not live_symbols:
        print("No live symbols found in dse_market_quotes.")
        sys.exit(1)

    total = len(live_symbols)
    total_saved = 0
    updated_symbols = 0
    failed_symbols: list[str] = []

    print(f"Found {total} symbols. Starting gap backfill up to {today_iso}...\n")

    for idx, symbol in enumerate(live_symbols, start=1):
        last_date_str = latest_by_symbol.get(symbol)
        if last_date_str:
            try:
                last_dt = date.fromisoformat(last_date_str[:10])
                start_dt = last_dt + timedelta(days=1)
            except ValueError:
                start_dt = date.fromisoformat(phase_start)
        else:
            start_dt = date.fromisoformat(phase_start)

        if start_dt > today:
            print(f"[{idx}/{total}] {symbol}: already up to date ({last_date_str})")
            continue

        start_iso = start_dt.isoformat()
        try:
            rows = fetch_historical_data(symbol, start_iso, today_iso)
            valid_rows = [r for r in rows if r.get("close") is not None]
            if valid_rows:
                saved = storage.upsert_daily_history(valid_rows)
                total_saved += saved
                updated_symbols += 1
                print(f"[{idx}/{total}] {symbol} ({start_iso}..{today_iso}): +{saved} rows")
            else:
                print(f"[{idx}/{total}] {symbol} ({start_iso}..{today_iso}): 0 rows")
        except Exception as exc:
            failed_symbols.append(symbol)
            print(f"[{idx}/{total}] {symbol}: ERROR - {exc}")

    print("\n" + "=" * 50)
    print(f"Done! Updated {updated_symbols}/{total} symbols, total rows saved: {total_saved}")
    if failed_symbols:
        print(f"Failed ({len(failed_symbols)}): {', '.join(failed_symbols)}")


if __name__ == "__main__":
    main()
