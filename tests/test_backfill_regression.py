import json
from datetime import date, datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch
from dse_collector import backfill
from dse_collector.phases import available_phases

class FakeStorage:
    def __init__(self, results):
        self.results = results
    def latest_quotes(self):
        return [{"trade_code": "AAA"}]
    def historical_runs(self):
        return [{"trigger": "historical:current:AAA", "error_message": json.dumps({"results": [r]})} for r in self.results]

def select(results, day=date(2026,12,11)):
    with patch.object(backfill, "available_phases", lambda *_: available_phases(day)), patch.object(backfill, "datetime") as clock:
        clock.now.return_value = datetime(day.year,day.month,day.day,19,tzinfo=ZoneInfo("Asia/Dhaka"))
        return backfill._select_batch(FakeStorage(results))

def result(status, end=None):
    r = {"symbol":"AAA", "status":status,"rows":10 if status=="complete" else 0}
    if end: r["end_date"]=end
    return r

def test_legacy_completion_is_not_permanent():
    assert select([result("complete")])[0]=="current"

def test_new_date_reopens_completed_phase():
    assert select([result("complete","2026-12-10")])[0]=="current"

def test_same_date_completion_does_not_repeat():
    assert select([result("complete","2026-12-11")])[0]=="phase1"

def test_retry_resumes_next_date():
    assert select([result("failed","2026-12-10")]*3)[0]=="current"

def test_same_date_retry_is_bounded():
    assert select([result("failed","2026-12-11")]*3)[0]=="phase1"

def test_failed_batch_is_not_reported_success():
    from types import SimpleNamespace
    from unittest.mock import Mock
    db = Mock()
    db.acquire_lock.return_value = True
    db.start_run.return_value = "local"
    with patch.object(backfill, "Settings", SimpleNamespace(from_env=lambda: SimpleNamespace(supabase_url="fake",supabase_service_role_key="fake",lock_ttl_seconds=240))), patch.object(backfill,"SupabaseStorage",return_value=db), patch.object(backfill,"_select_batch",return_value=("current","2026-07-01","2026-12-11",["AAA"])), patch.object(backfill,"fetch_historical_data",return_value=[]):
        r=backfill.run_historical_batch("test")
    assert r["status"]=="failed" and r["rows_collected"]==0
    assert db.finish_historical_run.call_args.args[2][0]["end_date"]=="2026-12-11"
    db.upsert_daily_history.assert_not_called()
    db.release_lock.assert_called_once()

def test_archive_target_avoids_intraday_and_weekend():
    tz = ZoneInfo("Asia/Dhaka")
    assert backfill._archive_target_day(datetime(2026,12,10,10,tzinfo=tz)) == date(2026,12,9)
    assert backfill._archive_target_day(datetime(2026,12,10,19,tzinfo=tz)) == date(2026,12,10)
    assert backfill._archive_target_day(datetime(2026,12,12,19,tzinfo=tz)) == date(2026,12,10)

def test_old_rows_do_not_certify_new_date():
    from types import SimpleNamespace
    from unittest.mock import Mock
    db = Mock()
    db.acquire_lock.return_value = True
    db.upsert_daily_history.return_value = 1
    with patch.object(backfill, "Settings", SimpleNamespace(from_env=lambda: SimpleNamespace(supabase_url="fake",supabase_service_role_key="fake",lock_ttl_seconds=240))), patch.object(backfill,"SupabaseStorage",return_value=db), patch.object(backfill,"_select_batch",return_value=("current","2026-07-01","2026-12-11",["AAA"])), patch.object(backfill,"fetch_historical_data",return_value=[{"trade_date":"2026-12-10","close":20}]):
        r=backfill.run_historical_batch("test")
    assert r["status"]=="failed"
    assert r["rows_collected"]==1
