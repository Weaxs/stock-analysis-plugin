"""Tests for 7-day market events calendar (tools/_market_calendar.py) and CLI contract."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"


class _FakeResp:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


def test_normalize_unlock_row_converts_units_and_formats_detail():
    from _market_calendar import normalize_unlock_row

    row = {
        "SECURITY_CODE": "301526",
        "SECURITY_NAME_ABBR": "国际复材",
        "FREE_DATE": "2026-12-28 00:00:00",
        "FREE_SHARES_TYPE": "首发原股东限售股份",
        "CURRENT_FREE_SHARES": 236648.5125,
        "LIFT_MARKET_CAP": 3689350.309875,  # EastMoney reports LIFT_MARKET_CAP in 万元
        "TOTAL_RATIO": 0.627568724015,
    }
    ev = normalize_unlock_row(row)
    assert ev is not None
    assert ev["date"] == "2026-12-28"
    assert ev["category"] == "unlock"
    assert ev["symbol"] == "301526"
    assert ev["name"] == "国际复材"
    assert ev["shares_wan"] == pytest.approx(236648.51, rel=1e-4)
    assert ev["market_cap_cny"] == pytest.approx(36_893_503_098.75, rel=1e-4)
    assert ev["total_ratio_pct"] == pytest.approx(62.76, rel=1e-3)
    assert "万股" in ev["detail"] and "亿" in ev["detail"]


def test_normalize_unlock_row_does_not_substitute_free_ratio_for_total_ratio():
    from _market_calendar import normalize_unlock_row

    zero_row = normalize_unlock_row(
        {
            "SECURITY_CODE": "600000",
            "SECURITY_NAME_ABBR": "浦发银行",
            "FREE_DATE": "2026-12-28 00:00:00",
            "FREE_SHARES_TYPE": "股权激励限售股份",
            "CURRENT_FREE_SHARES": 0.0,
            "ABLE_FREE_SHARES": 50.0,
            "TOTAL_RATIO": 0.0,
            "FREE_RATIO": 0.25,
        }
    )
    assert zero_row is not None
    assert zero_row["shares_wan"] == 0.0
    assert zero_row["total_ratio_pct"] == 0.0

    missing_total = normalize_unlock_row(
        {
            "SECURITY_CODE": "600001",
            "SECURITY_NAME_ABBR": "测试股",
            "FREE_DATE": "2026-12-28 00:00:00",
            "FREE_SHARES_TYPE": "定增限售股",
            "TOTAL_RATIO": None,
            "FREE_RATIO": 0.45,
        }
    )
    assert missing_total is not None
    assert missing_total["total_ratio_pct"] is None


def test_normalize_dividend_and_revised_earnings_rows():
    from _market_calendar import normalize_dividend_row, normalize_earnings_row

    div = normalize_dividend_row(
        {
            "SECURITY_CODE": "600278",
            "SECURITY_NAME_ABBR": "东方创业",
            "EX_DIVIDEND_DATE": "2026-12-28 00:00:00",
            "IMPL_PLAN_PROFILE": "10派0.24元(含税)",
            "REPORT_DATE": "2026-09-30 00:00:00",
        }
    )
    assert div is not None
    assert div["category"] == "dividend"
    assert div["date"] == "2026-12-28"
    assert "10派0.24元" in div["detail"]

    # Revised appointment date overrides stale FIRST_APPOINT_DATE
    earn = normalize_earnings_row(
        {
            "SECURITY_CODE": "600519",
            "SECURITY_NAME_ABBR": "贵州茅台",
            "REPORT_DATE": "2026-12-31 00:00:00",
            "FIRST_APPOINT_DATE": "2027-04-02 00:00:00",
            "FIRST_CHANGE_DATE": "2027-04-10 00:00:00",
            "SECOND_CHANGE_DATE": "2027-04-18 00:00:00",
            "APPOINT_PUBLISH_DATE": "2027-04-18 00:00:00",
            "ACTUAL_PUBLISH_DATE": None,
        }
    )
    assert earn is not None
    assert earn["category"] == "earnings"
    assert earn["date"] == "2027-04-18"
    assert earn["status"] == "预约披露"


def test_build_calendar_payload_keeps_indices_and_korean_tickers_distinct():
    from _market_calendar import build_calendar_payload

    events = [
        {
            "date": "2026-12-28",
            "category": "unlock",
            "symbol": "301526",
            "name": "国际复材",
            "title": "解禁",
            "detail": "解禁",
            "source": "东方财富",
        },
        {
            "date": "2026-12-28",
            "category": "dividend",
            "symbol": "000001",
            "name": "平安银行",
            "title": "除权除息",
            "detail": "分红",
            "source": "东方财富",
        },
        {
            "date": "2026-12-28",
            "category": "earnings",
            "symbol": "005930",
            "name": "测试股",
            "title": "财报披露",
            "detail": "年报",
            "source": "东方财富",
        },
    ]
    events.append(dict(events[-1], symbol="BRK-B"))
    payload = build_calendar_payload(
        start=date(2026, 12, 28),
        days=7,
        events=events,
        warnings=[],
        # sh000001 is SSE index (must NOT match 000001 平安银行); 005930.KS is Samsung (must NOT match A-share 005930)
        watchlist=["SZ301526", "sh000001", "005930.KS", "BRK.B"],
    )
    by_sym = {ev["symbol"]: ev for ev in payload["events"]}
    assert by_sym["BRK-B"]["in_watchlist"] is True
    assert by_sym["301526"]["in_watchlist"] is True
    assert by_sym["000001"]["in_watchlist"] is False
    assert by_sym["005930"]["in_watchlist"] is False


def test_em_query_distinguishes_9201_empty_from_api_error(monkeypatch):
    import _market_calendar

    monkeypatch.setattr(_market_calendar, "http_get", lambda *a, **kw: _FakeResp({"code": 9201, "result": None}))
    rows, capped, timed_out = _market_calendar._em_query("RPT_LIFT_STAGE", "ALL", "", "FREE_DATE", "1")
    assert rows == []
    assert capped is False
    assert timed_out is False

    monkeypatch.setattr(
        _market_calendar,
        "http_get",
        lambda *a, **kw: _FakeResp({"code": 9501, "result": None, "message": "rate limit"}),
    )
    with pytest.raises(ValueError, match="unavailable"):
        _market_calendar._em_query("RPT_LIFT_STAGE", "ALL", "", "FREE_DATE", "1")


def test_mid_pagination_timeout_returns_partial_rows_without_caching(tmp_path, monkeypatch):
    import _cache
    import _market_calendar

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(_market_calendar, "_MAX_PAGES", 3)
    monkeypatch.setattr(_market_calendar, "_PAGE_SIZE", 1)
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()

    # Advance monotonic clock past deadline right after page 1 returns
    clock = {"t": 100.0}
    monkeypatch.setattr(_market_calendar.time, "monotonic", lambda: clock["t"])

    def fake_slow_pages(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        if rpt == "RPT_PUBLIC_BS_APPOIN":
            clock["t"] += 10.0  # Exceed _TASK_BUDGET_S before page 2 starts
            return _FakeResp(
                {
                    "result": {
                        "pages": 3,
                        "data": [
                            {
                                "SECURITY_CODE": "600519",
                                "SECURITY_NAME_ABBR": "贵州茅台",
                                "REPORT_DATE": "2026-12-31 00:00:00",
                                "APPOINT_PUBLISH_DATE": f"{today_iso} 00:00:00",
                            }
                        ],
                    }
                }
            )
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_slow_pages)
    res = _market_calendar.get_upcoming_events(days=7)
    assert res["total_events"] == 1
    assert any("超时" in w for w in res["warnings"])
    assert list(tmp_path.glob("*.json")) == []


def test_mid_pagination_read_timeout_preserves_page1_without_caching(tmp_path, monkeypatch):
    import _cache
    import _market_calendar
    import requests

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(_market_calendar, "_MAX_PAGES", 3)
    monkeypatch.setattr(_market_calendar, "_PAGE_SIZE", 1)
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()

    def fake_page2_read_timeout(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        page = (params or {}).get("pageNumber")
        if rpt == "RPT_PUBLIC_BS_APPOIN":
            if page == "1":
                return _FakeResp(
                    {
                        "result": {
                            "pages": 3,
                            "data": [
                                {
                                    "SECURITY_CODE": "600519",
                                    "SECURITY_NAME_ABBR": "贵州茅台",
                                    "REPORT_DATE": "2026-12-31 00:00:00",
                                    "APPOINT_PUBLISH_DATE": f"{today_iso} 00:00:00",
                                }
                            ],
                        }
                    }
                )
            raise requests.exceptions.ReadTimeout("page 2 timed out")
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_page2_read_timeout)
    res = _market_calendar.get_upcoming_events(days=7)
    assert res["total_events"] == 1
    assert any("超时" in w for w in res["warnings"])
    assert list(tmp_path.glob("*.json")) == []


def test_get_upcoming_events_skips_cache_on_partial_failure_and_caches_truncation(tmp_path, monkeypatch):
    import _cache
    import _market_calendar

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    calls = {"unlock": 0, "earnings": 0, "dividend": 0}
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()

    # 1. Partial failure (unlock errors, others empty) -> returns partial + warning and does NOT cache
    def fake_partial(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        if rpt == "RPT_LIFT_STAGE":
            calls["unlock"] += 1
            return _FakeResp({"code": 9501, "result": None, "message": "err"})
        if rpt == "RPT_PUBLIC_BS_APPOIN":
            calls["earnings"] += 1
            return _FakeResp({"code": 9201, "result": None})
        calls["dividend"] += 1
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_partial)
    res1 = _market_calendar.get_upcoming_events(days=7)
    assert any("限售解禁" in w for w in res1["warnings"])
    assert list(tmp_path.glob("*.json")) == []

    # 2. All 3 succeed, earnings truncated across _MAX_PAGES -> cached on 1st call, served from cache on 2nd call
    fetch_count = {"n": 0}
    monkeypatch.setattr(_market_calendar, "_MAX_PAGES", 1)
    monkeypatch.setattr(_market_calendar, "_PAGE_SIZE", 1)

    def fake_truncated(url, params=None, **kwargs):
        fetch_count["n"] += 1
        rpt = (params or {}).get("reportName")
        if rpt == "RPT_PUBLIC_BS_APPOIN":
            return _FakeResp(
                {
                    "result": {
                        "pages": 3,
                        "data": [
                            {
                                "SECURITY_CODE": "600519",
                                "SECURITY_NAME_ABBR": "贵州茅台",
                                "REPORT_DATE": "2026-12-31 00:00:00",
                                "APPOINT_PUBLISH_DATE": f"{today_iso} 00:00:00",
                            }
                        ],
                    }
                }
            )
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_truncated)
    first = _market_calendar.get_upcoming_events(days=7, watchlist=["sh600519"])
    assert fetch_count["n"] == 3
    assert first["total_events"] == 1
    assert first["events"][0]["in_watchlist"] is True
    assert any("仅展示前" in w for w in first["warnings"])
    assert len(list(tmp_path.glob("*.json"))) == 1

    # Second call hits cache with zero extra HTTP requests while still honoring new watchlist
    second = _market_calendar.get_upcoming_events(days=7, watchlist=[])
    assert fetch_count["n"] == 3
    assert second["events"][0]["in_watchlist"] is False
    assert any("仅展示前" in w for w in second["warnings"])


def test_trading_calendar_events_cli_success_and_failure(tmp_path):
    cache_a = tmp_path / "fail_cache"
    cache_b = tmp_path / "ok_cache"
    fail_code = "\n".join(
        [
            "import sys",
            "from pathlib import Path",
            f"sys.path.insert(0, {str(TOOLS_DIR)!r})",
            "import _cache, _market_calendar as mc, trading_calendar as tc",
            f"_cache.CACHE_DIR = Path({str(cache_a)!r})",
            "mc.http_get = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('offline'))",
            "sys.argv = ['trading_calendar.py', 'events', '--days', '3']",
            "tc.main()",
        ]
    )
    fail = subprocess.run([sys.executable, "-c", fail_code], capture_output=True, text=True, check=False)
    assert fail.returncode == 1
    assert "error" in json.loads(fail.stdout)

    ok_code = "\n".join(
        [
            "import sys",
            "from pathlib import Path",
            f"sys.path.insert(0, {str(TOOLS_DIR)!r})",
            "import _cache, _market_calendar as mc, trading_calendar as tc",
            f"_cache.CACHE_DIR = Path({str(cache_b)!r})",
            "class R:",
            "    def raise_for_status(self): pass",
            "    def json(self): return {'code': 9201, 'result': None}",
            "mc.http_get = lambda *a, **kw: R()",
            "sys.argv = ['trading_calendar.py', 'events', '--days', '5', '--watchlist', 'sh600519']",
            "tc.main()",
        ]
    )
    ok = subprocess.run([sys.executable, "-c", ok_code], capture_output=True, text=True, check=False)
    assert ok.returncode == 0
    payload = json.loads(ok.stdout)
    assert len(payload["days"]) == 5
    assert payload["total_events"] == 0


def test_pagination_wrapped_body_timeout_preserves_page1_and_skips_cache(monkeypatch, tmp_path):
    import _cache
    import _market_calendar
    import requests
    from urllib3.exceptions import ReadTimeoutError

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()
    monkeypatch.setattr(_market_calendar, "_PAGE_SIZE", 1)
    monkeypatch.setattr(_market_calendar, "_MAX_PAGES", 3)

    def fake_body_timeout(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        page = int((params or {}).get("pageNumber", "1"))
        if rpt == "RPT_LIFT_STAGE":
            if page == 1:
                return _FakeResp(
                    {
                        "result": {
                            "pages": 2,
                            "data": [
                                {
                                    "SECURITY_CODE": "301526",
                                    "SECURITY_NAME_ABBR": "国际复材",
                                    "FREE_DATE": f"{today_iso} 00:00:00",
                                    "FREE_SHARES_TYPE": "首发原股东限售股份",
                                    "CURRENT_FREE_SHARES": 100.0,
                                    "LIFT_MARKET_CAP": 5000.0,
                                    "TOTAL_RATIO": 0.1,
                                }
                            ],
                        }
                    }
                )
            # Requests 2.32 wraps response-body read timeouts in ConnectionError(ReadTimeoutError)
            raise requests.exceptions.ConnectionError(ReadTimeoutError(None, url, "Read timed out."))
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_body_timeout)
    res = _market_calendar.get_upcoming_events(days=7)
    assert res["total_events"] == 1
    assert res["events"][0]["symbol"] == "301526"
    assert any("超时" in w for w in res["warnings"])
    assert list(tmp_path.glob("*.json")) == []


def test_get_upcoming_events_enforces_deadline_on_hung_source(monkeypatch, tmp_path):
    import threading
    import time

    import _cache
    import _market_calendar

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(_market_calendar, "_TASK_BUDGET_S", 0.45)
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()
    release = threading.Event()

    def fake_slow(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        if rpt == "RPT_LIFT_STAGE":
            release.wait(timeout=5.0)
            return _FakeResp({"code": 9201, "result": None})
        if rpt == "RPT_SHAREBONUS_DET":
            return _FakeResp(
                {
                    "result": {
                        "pages": 1,
                        "data": [
                            {
                                "SECURITY_CODE": "600519",
                                "SECURITY_NAME_ABBR": "贵州茅台",
                                "EX_DIVIDEND_DATE": f"{today_iso} 00:00:00",
                                "IMPL_PLAN_PROFILE": "10派238元",
                            }
                        ],
                    }
                }
            )
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_slow)
    t0 = time.monotonic()
    try:
        res = _market_calendar.get_upcoming_events(days=7)
    finally:
        release.set()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.8, f"hung source must not stall past task deadline (elapsed={elapsed:.2f}s)"
    assert res["total_events"] == 1
    assert res["events"][0]["symbol"] == "600519"
    assert any("限售解禁日历加载超时" in w for w in res["warnings"])
    assert list(tmp_path.glob("*.json")) == []


def test_page2_hung_past_deadline_preserves_page1_and_retires_worker(monkeypatch, tmp_path):
    import threading
    import time

    import _cache
    import _market_calendar
    import _worker

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(_market_calendar, "_TASK_BUDGET_S", 0.45)
    monkeypatch.setattr(_market_calendar, "_PAGE_SIZE", 1)
    monkeypatch.setattr(_market_calendar, "_MAX_PAGES", 3)
    today_iso = _market_calendar.datetime.now(_market_calendar.ZoneInfo("Asia/Shanghai")).date().isoformat()
    release = threading.Event()

    def fake_page2_hung(url, params=None, **kwargs):
        rpt = (params or {}).get("reportName")
        page = int((params or {}).get("pageNumber", "1"))
        if rpt == "RPT_LIFT_STAGE":
            if page == 1:
                return _FakeResp(
                    {
                        "result": {
                            "pages": 2,
                            "data": [
                                {
                                    "SECURITY_CODE": "301526",
                                    "SECURITY_NAME_ABBR": "国际复材",
                                    "FREE_DATE": f"{today_iso} 00:00:00",
                                    "FREE_SHARES_TYPE": "首发原股东限售股份",
                                    "CURRENT_FREE_SHARES": 100.0,
                                    "LIFT_MARKET_CAP": 5000.0,
                                    "TOTAL_RATIO": 0.1,
                                }
                            ],
                        }
                    }
                )
            release.wait(timeout=5.0)
            return _FakeResp({"code": 9201, "result": None})
        return _FakeResp({"code": 9201, "result": None})

    monkeypatch.setattr(_market_calendar, "http_get", fake_page2_hung)
    t0 = time.monotonic()
    try:
        res = _worker._execute("trading_calendar.py", ["events", "--days", "7"])
    finally:
        release.set()
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0, f"worker execution must bound past-deadline page-2 hang (elapsed={elapsed:.2f}s)"
    assert res["returncode"] == 0
    assert res["retire"] is True, "pooled worker must request retirement when a blocked thread remains alive"
    payload = json.loads(res["stdout"])
    assert payload["total_events"] == 1
    assert payload["events"][0]["symbol"] == "301526"
    assert any("限售解禁日历加载超时，仅展示部分条目" in w for w in payload["warnings"])
    assert list(tmp_path.glob("*.json")) == []

    # Fast clean control does not retire the pooled worker
    monkeypatch.setattr(_market_calendar, "http_get", lambda *a, **kw: _FakeResp({"code": 9201, "result": None}))
    fast = _worker._execute("trading_calendar.py", ["events", "--days", "7"])
    assert fast["returncode"] == 0
    assert fast["retire"] is False
