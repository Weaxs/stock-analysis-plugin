"""Upcoming 7-day financial calendar (A-share unlocks, earnings schedules, dividends)."""

from __future__ import annotations

import queue
import socket
import sys
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests
from _cache import cached
from _stock_codes import _canonical_symbol
from _subproc import finite_float, first_finite, http_get, json_safe

_CALENDAR_TTL = 3600
_MAX_PAGES = 5
_PAGE_SIZE = 200
_TASK_BUDGET_S = 9.0
_PAGE_TIMEOUT_S = 4.0

_EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")


def _iso_day(raw: Any) -> str | None:
    text = str(raw or "").strip()[:10]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text
    return None


def _is_timeout_error(exc: BaseException) -> bool:
    """Detect direct timeouts as well as Requests ConnectionError wrapping ReadTimeoutError/TimeoutError."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, (TimeoutError, socket.timeout, requests.exceptions.Timeout)):
            return True
        if type(cur).__name__ in ("ReadTimeoutError", "ConnectTimeoutError", "TimeoutError"):
            return True
        for nxt in (cur.__cause__, cur.__context__, *getattr(cur, "args", ())):
            if isinstance(nxt, BaseException):
                stack.append(nxt)
    return False


def _em_query(
    report_name: str,
    columns: str,
    flt: str,
    sort_cols: str,
    sort_types: str,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    on_batch: Callable[[list[dict[str, Any]]], None] | None = None,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Return `(rows, capped_by_max_pages, timed_out)` for an EastMoney datacenter query."""
    rows: list[dict[str, Any]] = []
    truncated = False
    for page in range(1, _MAX_PAGES + 1):
        if cancel is not None and cancel.is_set():
            if rows:
                return rows, False, True
            raise TimeoutError(f"eastmoney {report_name} cancelled")
        timeout = _PAGE_TIMEOUT_S
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.3:
                if rows:
                    return rows, False, True
                raise TimeoutError(f"eastmoney {report_name} timed out")
            timeout = min(timeout, remaining)

        try:
            resp = http_get(
                _EM_URL,
                params={
                    "reportName": report_name,
                    "columns": columns,
                    "filter": flt,
                    "sortColumns": sort_cols,
                    "sortTypes": sort_types,
                    "pageNumber": str(page),
                    "pageSize": str(_PAGE_SIZE),
                    "source": "WEB",
                    "client": "WEB",
                },
                headers=_HEADERS,
                timeout=timeout,
            )
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:
            if _is_timeout_error(exc):
                if rows:
                    return rows, False, True
                raise TimeoutError(f"eastmoney {report_name} timed out") from exc
            raise
        if not isinstance(body, dict):
            raise ValueError(f"eastmoney {report_name} returned invalid payload")
        result = body.get("result")
        if result is None:
            if body.get("code") == 9201:  # EastMoney "no matching rows"
                break
            raise ValueError(f"eastmoney {report_name} unavailable: {str(body.get('message'))[:80]}")
        batch = list(result.get("data") or [])
        rows.extend(batch)
        if on_batch is not None and batch:
            on_batch(batch)
        total_pages = int(result.get("pages") or 1)
        if page >= total_pages or len(batch) < _PAGE_SIZE:
            break
        if page == _MAX_PAGES and total_pages > _MAX_PAGES:
            truncated = True
    return rows, truncated, False


def _fmt_unlock_detail(share_type: str, shares_wan: float | None, cap_cny: float | None) -> str:
    parts = [share_type]
    if shares_wan is not None:
        parts.append(f"{shares_wan:,.2f}万股")
    if cap_cny is not None:
        if cap_cny >= 1e8:
            parts.append(f"约{cap_cny / 1e8:.2f}亿")
        elif cap_cny >= 1e4:
            parts.append(f"约{cap_cny / 1e4:.0f}万")
    return " · ".join(parts)


def normalize_unlock_row(row: dict[str, Any]) -> dict[str, Any] | None:
    day = _iso_day(row.get("FREE_DATE"))
    code = str(row.get("SECURITY_CODE") or "").strip()
    if not day or not code:
        return None
    name = str(row.get("SECURITY_NAME_ABBR") or code).strip()
    share_type = str(row.get("FREE_SHARES_TYPE") or "限售股解禁").strip()
    shares_wan = first_finite(row.get("CURRENT_FREE_SHARES"), row.get("ABLE_FREE_SHARES"))
    cap_wan = finite_float(row.get("LIFT_MARKET_CAP"))
    cap_cny = round(cap_wan * 10_000.0, 2) if cap_wan is not None else None
    # Strictly use TOTAL_RATIO (share of total equity); never substitute float-only FREE_RATIO.
    total_ratio = finite_float(row.get("TOTAL_RATIO"))
    ratio_pct = round(total_ratio * 100.0, 2) if total_ratio is not None else None
    return json_safe(
        {
            "date": day,
            "category": "unlock",
            "symbol": code,
            "name": name,
            "title": share_type,
            "detail": _fmt_unlock_detail(share_type, shares_wan, cap_cny),
            "shares_wan": round(shares_wan, 2) if shares_wan is not None else None,
            "market_cap_cny": cap_cny,
            "total_ratio_pct": ratio_pct,
            "status": "解禁",
            "source": "东方财富",
        }
    )


def normalize_earnings_row(row: dict[str, Any]) -> dict[str, Any] | None:
    actual = _iso_day(row.get("ACTUAL_PUBLISH_DATE"))
    # Prefer the latest revised appointment date over the initial booking date.
    scheduled = next(
        (
            d
            for col in (
                "THIRD_CHANGE_DATE",
                "SECOND_CHANGE_DATE",
                "FIRST_CHANGE_DATE",
                "APPOINT_PUBLISH_DATE",
                "FIRST_APPOINT_DATE",
            )
            if (d := _iso_day(row.get(col))) is not None
        ),
        None,
    )
    day = actual or scheduled
    code = str(row.get("SECURITY_CODE") or "").strip()
    if not day or not code:
        return None
    name = str(row.get("SECURITY_NAME_ABBR") or code).strip()
    report_period = _iso_day(row.get("REPORT_DATE")) or ""
    status = "已披露" if actual else "预约披露"
    detail = f"报告期 {report_period}" if report_period else "财报披露"
    return json_safe(
        {
            "date": day,
            "category": "earnings",
            "symbol": code,
            "name": name,
            "title": "财报披露",
            "detail": detail,
            "report_date": report_period or None,
            "status": status,
            "source": "东方财富",
        }
    )


def normalize_dividend_row(row: dict[str, Any]) -> dict[str, Any] | None:
    day = _iso_day(row.get("EX_DIVIDEND_DATE"))
    code = str(row.get("SECURITY_CODE") or "").strip()
    if not day or not code:
        return None
    name = str(row.get("SECURITY_NAME_ABBR") or code).strip()
    plan = str(row.get("IMPL_PLAN_PROFILE") or "分红除权除息").strip()
    report_period = _iso_day(row.get("REPORT_DATE")) or ""
    return json_safe(
        {
            "date": day,
            "category": "dividend",
            "symbol": code,
            "name": name,
            "title": "除权除息",
            "detail": plan,
            "report_date": report_period or None,
            "status": "除权除息",
            "source": "东方财富",
        }
    )


def build_calendar_payload(
    *,
    start: date,
    days: int,
    events: list[dict[str, Any]],
    warnings: list[str],
    watchlist: list[str] | None = None,
) -> dict[str, Any]:
    # _canonical_symbol keeps explicit indices (sh000001) and non-A tickers (005930.KS) distinct from bare A-share stocks.
    watch_set = {_canonical_symbol(s) for s in (watchlist or []) if str(s).strip()}
    day_list: list[dict[str, Any]] = []
    valid_dates: set[str] = set()
    for offset in range(days):
        d = start + timedelta(days=offset)
        iso = d.isoformat()
        valid_dates.add(iso)
        day_list.append(
            {
                "date": iso,
                "day": d.day,
                "weekday": _WEEKDAYS[d.weekday()],
                "is_today": offset == 0,
                "count": 0,
            }
        )

    day_index = {item["date"]: item for item in day_list}
    filtered: list[dict[str, Any]] = []
    for ev in events:
        d = ev.get("date")
        if d not in valid_dates:
            continue
        sym_norm = _canonical_symbol(str(ev.get("symbol") or ""))
        tagged = dict(ev)
        tagged["in_watchlist"] = sym_norm in watch_set
        filtered.append(tagged)
        day_index[d]["count"] += 1

    # Sort by date asc, watchlist first, then market cap desc for unlocks
    filtered.sort(
        key=lambda e: (
            e.get("date", ""),
            0 if e.get("in_watchlist") else 1,
            -(e.get("market_cap_cny") or 0.0),
            e.get("symbol", ""),
        )
    )

    return json_safe(
        {
            "start_date": start.isoformat(),
            "end_date": (start + timedelta(days=days - 1)).isoformat(),
            "total_events": len(filtered),
            "days": day_list,
            "events": filtered,
            "warnings": warnings,
        }
    )


def get_upcoming_events(days: int = 7, watchlist: list[str] | None = None) -> dict[str, Any]:
    clean_days = max(1, min(int(days), 14))
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    end = today + timedelta(days=clean_days - 1)
    s_str, e_str = today.isoformat(), end.isoformat()
    cache_key = f"market-calendar:v3:{s_str}:{clean_days}"

    def fetch_raw() -> dict[str, Any]:
        deadline = time.monotonic() + _TASK_BUDGET_S
        tasks = {
            "unlock": (
                "RPT_LIFT_STAGE",
                "SECURITY_CODE,SECURITY_NAME_ABBR,FREE_DATE,FREE_SHARES_TYPE,CURRENT_FREE_SHARES,ABLE_FREE_SHARES,LIFT_MARKET_CAP,TOTAL_RATIO",
                f"(FREE_DATE>='{s_str}')(FREE_DATE<='{e_str}')",
                "FREE_DATE,LIFT_MARKET_CAP",
                "1,-1",
                normalize_unlock_row,
                "限售解禁",
            ),
            "earnings": (
                "RPT_PUBLIC_BS_APPOIN",
                "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,APPOINT_PUBLISH_DATE,FIRST_APPOINT_DATE,FIRST_CHANGE_DATE,SECOND_CHANGE_DATE,THIRD_CHANGE_DATE,ACTUAL_PUBLISH_DATE",
                f"(APPOINT_PUBLISH_DATE>='{s_str}')(APPOINT_PUBLISH_DATE<='{e_str}')",
                "APPOINT_PUBLISH_DATE,SECURITY_CODE",
                "1,1",
                normalize_earnings_row,
                "财报预约",
            ),
            "dividend": (
                "RPT_SHAREBONUS_DET",
                "SECURITY_CODE,SECURITY_NAME_ABBR,EX_DIVIDEND_DATE,IMPL_PLAN_PROFILE,REPORT_DATE",
                f"(EX_DIVIDEND_DATE>='{s_str}')(EX_DIVIDEND_DATE<='{e_str}')",
                "EX_DIVIDEND_DATE",
                "1",
                normalize_dividend_row,
                "分红除息",
            ),
        }

        events: list[dict[str, Any]] = []
        error_warnings: list[str] = []
        trunc_notes: list[str] = []
        succeeded = 0

        cancel = threading.Event()
        partial_lock = threading.Lock()
        partial_events: dict[str, list[dict[str, Any]]] = {key: [] for key in tasks}
        done_q: queue.Queue[tuple[str, list[dict[str, Any]], str | None, str | None, bool]] = queue.Queue()

        def run_one(key: str, spec: tuple[Any, ...]) -> None:
            report, cols, flt, sort_cols, sort_types, normalizer, label = spec

            def record_batch(batch: list[dict[str, Any]]) -> None:
                normalized = [ev for r in batch if (ev := normalizer(r)) is not None]
                if normalized:
                    with partial_lock:
                        partial_events[key].extend(normalized)

            try:
                rows, capped, timed_out = _em_query(
                    report,
                    cols,
                    flt,
                    sort_cols,
                    sort_types,
                    deadline=deadline,
                    cancel=cancel,
                    on_batch=record_batch,
                )
                with partial_lock:
                    out = (
                        list(partial_events[key])
                        if partial_events[key]
                        else [ev for r in rows if (ev := normalizer(r)) is not None]
                    )
                if timed_out:
                    # Keep already-fetched rows for this reply, but record as error warning so it is NOT cached.
                    done_q.put((key, out, f"{label}日历加载超时，仅展示部分条目", None, True))
                    return
                note = f"{label}日历条目较多，仅展示前 {len(out)} 条" if capped else None
                done_q.put((key, out, None, note, True))
            except Exception as exc:
                msg = f"{label}日历加载超时，已跳过" if _is_timeout_error(exc) else f"{label}日历暂不可用"
                done_q.put((key, [], msg, None, False))

        # Use daemon threads instead of ThreadPoolExecutor so a trickle-sending upstream cannot
        # block shutdown() or interpreter exit past the task deadline.
        pending = set(tasks.keys())
        threads: dict[str, threading.Thread] = {}
        for key, spec in tasks.items():
            t = threading.Thread(target=run_one, args=(key, spec), daemon=True)
            threads[key] = t
            t.start()

        def consume(item: tuple[str, list[dict[str, Any]], str | None, str | None, bool]) -> None:
            nonlocal succeeded
            key, out, err_warn, note, has_data = item
            if key not in pending:
                return
            pending.remove(key)
            if has_data:
                succeeded += 1
                events.extend(out)
            if err_warn:
                error_warnings.append(err_warn)
            if note:
                trunc_notes.append(note)

        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                consume(done_q.get(timeout=remaining))
            except queue.Empty:
                break

        if pending:
            cancel.set()
            # Brief 50ms grace window so workers already normalizing partial rows can enqueue before cutoff.
            for key in list(pending):
                threads[key].join(timeout=0.05)
                while True:
                    try:
                        consume(done_q.get_nowait())
                    except queue.Empty:
                        break
            for key in tasks:
                if key in pending:
                    label = tasks[key][6]
                    with partial_lock:
                        already_fetched = list(partial_events[key])
                    if already_fetched:
                        succeeded += 1
                        events.extend(already_fetched)
                        error_warnings.append(f"{label}日历加载超时，仅展示部分条目")
                    else:
                        error_warnings.append(f"{label}日历加载超时，已跳过")
            # Retire persistent Python workers when a blocked HTTP thread remains alive past cutoff
            # so repeated slow calendar requests cannot accumulate orphaned threads.
            if any(t.is_alive() for t in threads.values()):
                worker = sys.modules.get("_worker") or sys.modules.get("tools._worker")
                if worker is not None and getattr(worker, "is_active", lambda: False)():
                    worker.request_retire()

        if succeeded == 0:
            raise RuntimeError("所有财经日历数据源均不可用")
        # Only populate `warnings` on actual failure or mid-pagination timeout so `_cache.cached()` skips
        # incomplete/failed fetches while still caching complete (including 5-page-cap) payloads.
        payload: dict[str, Any] = {"events": events, "notes": trunc_notes}
        if error_warnings:
            payload["warnings"] = error_warnings
        return payload

    raw = cached(cache_key, _CALENDAR_TTL, fetch_raw)
    all_warnings = [*(raw.get("notes") or []), *(raw.get("warnings") or [])]
    return build_calendar_payload(
        start=today,
        days=clean_days,
        events=raw.get("events") or [],
        warnings=all_warnings,
        watchlist=watchlist,
    )
