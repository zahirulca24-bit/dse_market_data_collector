from __future__ import annotations

import json
import logging
import uuid

from .config import Settings
from .historical import fetch_historical_data
from .phases import PHASES, available_phases
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from .storage import SupabaseStorage

logger = logging.getLogger("dse_collector.backfill")
BATCH_SIZE = 3
MAX_ATTEMPTS = 3
ARCHIVE_URL = "https://old.dsebd.org/day_end_archive.php"


def _parse_run_results(run: dict) -> list[dict]:
    raw = run.get("error_message")
    if not raw: return []
    try: payload = json.loads(raw)
    except Exception: return []
    results = payload.get("results")
    return results if isinstance(results, list) else []


def _progress(storage: SupabaseStorage, phase_ends: dict[str, str], retry_day: str) -> dict[str, dict[str, dict]]:
    state = {phase.id: {} for phase in PHASES}
    for run in storage.historical_runs():
        trigger = str(run.get("trigger") or ""); parts = trigger.split(":", 2)
        if len(parts) < 2 or parts[0] != "historical" or parts[1] not in state: continue
        phase_id = parts[1]
        for item in _parse_run_results(run):
            symbol = str(item.get("symbol") or "").upper()
            if not symbol: continue
            target_end = phase_ends.get(phase_id)
            recorded_end = item.get("end_date")
            # Legacy current-phase completions have no coverage date.
            if phase_id == "current" and recorded_end != target_end:
                continue
            if recorded_end and recorded_end != target_end:
                continue
            current = state[phase_id].setdefault(symbol, {"attempts": 0, "complete": False, "unavailable": False, "rows": 0})
            if item.get("status") == "complete" and int(item.get("rows") or 0) > 0:
                current["complete"] = True
                current["rows"] = int(item["rows"])
            elif item.get("attempted_on", recorded_end) == retry_day:
                current["attempts"] += 1
                current["unavailable"] = current["attempts"] >= MAX_ATTEMPTS
    return state


def _archive_target_day(now: datetime | None = None) -> date:
    # Avoid recording today's coverage before the day-end archive is expected.
    local = now.astimezone(ZoneInfo("Asia/Dhaka")) if now else datetime.now(ZoneInfo("Asia/Dhaka"))
    day = local.date() if local.hour >= 18 else local.date() - timedelta(days=1)
    while day.weekday() in (4, 5):
        day -= timedelta(days=1)
    return day


def _select_batch(storage: SupabaseStorage) -> tuple[str, str, str, list[str]] | None:
    live_symbols = sorted({str(row.get("trade_code") or "").upper() for row in storage.latest_quotes() if row.get("trade_code")})
    if not live_symbols: raise RuntimeError("No live symbol universe is available yet")
    phases = available_phases(_archive_target_day())
    phase_ends = {phase.id: end.isoformat() for phase, _, end in phases}
    retry_day = datetime.now(ZoneInfo("Asia/Dhaka")).date().isoformat()
    progress = _progress(storage, phase_ends, retry_day)

    # Only phases that the source can currently serve are candidates. This keeps
    # unavailable periods out of both collection attempts and the app's phase model.
    for phase, start, end in phases:
        phase_state = progress[phase.id]
        remaining = []
        for symbol in live_symbols:
            item = phase_state.get(symbol, {})
            if item.get("complete") or item.get("unavailable"): continue
            remaining.append((int(item.get("attempts") or 0), symbol))
        if not remaining: continue
        remaining.sort(key=lambda item: (item[0], item[1]))
        selected = [symbol for _, symbol in remaining[:BATCH_SIZE]]
        return phase.id, start.isoformat(), end.isoformat(), selected
    return None


def run_historical_batch(trigger: str = "scheduler") -> dict:
    settings = Settings.from_env(); storage = SupabaseStorage(settings.supabase_url, settings.supabase_service_role_key); owner = f"historical-{uuid.uuid4()}"
    if not storage.acquire_lock(owner, settings.lock_ttl_seconds):
        return {"status":"locked","rows_collected":0,"message":"another collector run is active"}
    run_id: str | None = None
    try:
        selection = _select_batch(storage)
        if selection is None: return {"status":"complete","rows_collected":0,"message":"all currently available historical phases have been processed"}
        phase_id, start_date, end_date, symbols = selection; run_trigger = f"historical:{phase_id}:{','.join(symbols)}"; run_id = storage.start_run(ARCHIVE_URL, trigger=run_trigger)
        results = []; total_rows = 0
        for symbol in symbols:
            try:
                rows = fetch_historical_data(symbol, start_date, end_date); valid_rows = [row for row in rows if row.get("close") is not None]
                if valid_rows:
                    saved = storage.upsert_daily_history(valid_rows)
                    total_rows += saved
                    covered = phase_id != "current" or any(row.get("trade_date") == end_date for row in valid_rows)
                    results.append({"symbol":symbol,"status":"complete" if covered else "failed","rows":saved,"phase":phase_id})
                else:
                    results.append({"symbol":symbol,"status":"failed","rows":0,"phase":phase_id,"error":"no valid historical rows returned"})
            except Exception as exc:
                logger.exception("Historical fetch failed for %s", symbol); results.append({"symbol":symbol,"status":"failed","rows":0,"phase":phase_id,"error":str(exc)[:300] or exc.__class__.__name__})
        attempted_on = datetime.now(ZoneInfo("Asia/Dhaka")).date().isoformat()
        for result in results:
            result.update(end_date=end_date, attempted_on=attempted_on)
        storage.finish_historical_run(run_id, total_rows, results)
        logger.info("Historical batch %s collected %s rows for %s", phase_id, total_rows, ",".join(symbols))
        return {"status":"success" if all(r["status"] == "complete" for r in results) else "failed","phase":phase_id,"symbols":symbols,"rows_collected":total_rows,"results":results,"run_id":run_id,"triggered_by":trigger}
    except Exception as exc:
        logger.exception("Historical batch failed")
        if run_id:
            try: storage.fail_run(run_id, str(exc) or exc.__class__.__name__)
            except Exception: logger.exception("Failed to persist historical batch failure")
        raise
    finally:
        try: storage.release_lock(owner)
        except Exception: logger.exception("Failed to release historical batch lock")
