#!/usr/bin/env python3
"""Trading calendar — determine trading days for CN/HK/US/JP/KR/TW markets."""

import argparse
import json
import sys
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as wall_time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _cache
from _cache import DAY, WEEK, cached
from _subproc import error_message, json_safe, socket_timeout, utf8_stdio

# Supported markets. argparse uses type=str.upper so lowercase input is accepted too.
MARKETS = ["CN", "HK", "US", "JP", "KR", "TW"]
_MARKET_TZ = {
    "CN": "Asia/Shanghai",
    "HK": "Asia/Hong_Kong",
    "US": "America/New_York",
    "JP": "Asia/Tokyo",
    "KR": "Asia/Seoul",
    "TW": "Asia/Taipei",
}


def market_now(market: str) -> datetime:
    """Naive market-local wall clock; "today" must not follow the host timezone (often UTC)."""
    return datetime.now(ZoneInfo(_MARKET_TZ.get(market.upper(), "Asia/Shanghai"))).replace(tzinfo=None)


def _is_weekend(d: datetime) -> bool:
    return d.weekday() >= 5


# Year views reuse a daily cached full calendar across CLI processes.
_CN_TRADE_DATES: dict[tuple[str, int], set[str]] = {}


def cn_trade_dates(year: int) -> set[str]:
    """CN trading dates (YYYY-MM-DD) for `year` from the sina trade-date history.

    Empty set when the calendar can't be fetched (failures are not cached — the
    next call retries); callers treat empty as "weekends are the only non-trading
    days"."""
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    memo = _CN_TRADE_DATES.get((stamp, year))
    if memo is not None:
        return memo
    try:

        def fetch():
            import akshare as ak

            with socket_timeout(25):
                # akshare 1.20.45 renamed it; py3.10 stays below 1.20.40 with the old name.
                df = (getattr(ak, "calendar_trade_date_hist_sina", None) or ak.tool_trade_date_hist_sina)()
            if df is None or df.empty:
                return []
            return sorted({date.fromisoformat(str(value)[:10]).isoformat() for value in df.iloc[:, 0]})

        dates = cached(f"cn-trade-calendar:v1:{stamp}", DAY, fetch)
        grouped = {}
        for day in dates:
            parsed = date.fromisoformat(day).isoformat()
            grouped.setdefault((stamp, int(parsed[:4])), set()).add(parsed)
        _CN_TRADE_DATES.update(grouped)
    except Exception:
        return set()
    return _CN_TRADE_DATES.get((stamp, year), set())


_EXCHANGE_SESSIONS: dict[tuple[str, str, str, int], tuple[float, tuple[str, str, dict[str, list]]]] = {}
_MARKET_SESSIONS: dict[tuple[str, str, str], tuple[float, tuple[ZoneInfo, list[tuple[str, str]]]]] = {}
_XCALS_VERSION: str | None = None


def _xcals_version() -> str:
    """Installed exchange-calendars version from dist metadata without importing pandas/xcals."""
    global _XCALS_VERSION
    if _XCALS_VERSION is None:
        from importlib.metadata import PackageNotFoundError, version

        try:
            _XCALS_VERSION = version("exchange-calendars")
        except PackageNotFoundError:
            _XCALS_VERSION = "missing"
    return _XCALS_VERSION


def _exchange_day_sessions(exchange_code: str, day: date) -> list[tuple[str, str]]:
    """Return market-local hours, empty on a covered holiday; raise outside coverage."""
    date_str = day.isoformat()
    year = day.year
    ver = _xcals_version()
    cache_key = (str(_cache.CACHE_DIR), ver, exchange_code, year)
    now = time.monotonic()
    cached_memo = _EXCHANGE_SESSIONS.get(cache_key)
    if cached_memo is not None and now < cached_memo[0]:
        memo = cached_memo[1]
    else:

        def fetch():
            import exchange_calendars as xcals

            cal = xcals.get_calendar(exchange_code)
            first = cal.first_session.date().isoformat()
            last = cal.last_session.date().isoformat()
            start = max(f"{year}-01-01", first)
            end = min(f"{year}-12-31", last)
            if start > end:
                raise ValueError(f"{date_str} outside {exchange_code} bounds [{first}, {last}]")
            schedule = cal.schedule.loc[start:end, ["open", "break_start", "break_end", "close"]]
            hours = [schedule[col].dt.tz_convert(cal.tz).dt.strftime("%H:%M").fillna("") for col in schedule]
            sessions = {
                d.date().isoformat(): [(opening, pause), (resume, closing)] if pause else [(opening, closing)]
                for d, opening, pause, resume, closing in zip(schedule.index, *hours)
            }
            return {"first": first, "last": last, "sessions": sessions, "fetched_at": time.time()}

        data = cached(f"exchange-sessions:v2:{ver}:{exchange_code}:{year}", WEEK, fetch)
        memo = (data["first"], data["last"], data["sessions"])
        remaining = max(0.0, WEEK - max(0.0, time.time() - float(data.get("fetched_at", 0.0))))
        if remaining > 0:
            _EXCHANGE_SESSIONS[cache_key] = (now + remaining, memo)
    first, last, sessions = memo
    if date_str < first or date_str > last:
        raise ValueError(f"{date_str} outside {exchange_code} bounds [{first}, {last}]")
    return [tuple(pair) for pair in sessions.get(date_str, [])]


def _is_exchange_trading_day(exchange_code: str, date_str: str) -> bool:
    return bool(_exchange_day_sessions(exchange_code, datetime.strptime(date_str, "%Y-%m-%d").date()))


# --------------- US holiday rules (fallback when exchange-calendars is unavailable) ---------------


def _easter_sunday(year: int) -> datetime:
    """Easter Sunday via the Anonymous Gregorian algorithm (valid for any year ≥ 1583)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return datetime(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> datetime:
    """The n-th `weekday` (Mon=0) of the month, e.g. MLK = _nth_weekday(y, 1, 0, 3)."""
    d = datetime(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> datetime:
    """The last `weekday` of the month, e.g. Memorial Day = _last_weekday(y, 5, 0)."""
    d = datetime(year, month + 1, 1) - timedelta(days=1) if month < 12 else datetime(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: datetime) -> datetime:
    """NYSE observed-date rule: a Saturday holiday is observed the Friday before,
    a Sunday holiday the Monday after."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _us_holidays(year: int) -> set[tuple[int, int]]:
    """US (XNYS) full-day closure dates for `year` as observed (month, day) pairs —
    rule-computed so every year is correct, not just one hardcoded calendar.

    Fixed-date holidays shift per _observed, except New Year's Day: NYSE stays open
    on Dec 31 when Jan 1 falls on a Saturday (a Sunday New Year is observed Monday).
    Good Friday comes from the Easter algorithm. NYSE closes for Juneteenth from 2022."""
    holidays = set()

    def add(d: datetime):
        if d.year == year:
            holidays.add((d.month, d.day))

    new_year = datetime(year, 1, 1)
    if new_year.weekday() != 5:  # Saturday New Year: no closure, not even Dec 31 prior
        add(_observed(new_year))  # New Year's Day
    add(_nth_weekday(year, 1, 0, 3))  # Martin Luther King Jr. Day — 3rd Monday of January
    add(_nth_weekday(year, 2, 0, 3))  # Washington's Birthday — 3rd Monday of February
    add(_easter_sunday(year) - timedelta(days=2))  # Good Friday
    add(_last_weekday(year, 5, 0))  # Memorial Day — last Monday of May
    if year >= 2022:
        add(_observed(datetime(year, 6, 19)))  # Juneteenth (NYSE closes from 2022)
    add(_observed(datetime(year, 7, 4)))  # Independence Day
    add(_nth_weekday(year, 9, 0, 1))  # Labor Day — 1st Monday of September
    add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving — 4th Thursday of November
    add(_observed(datetime(year, 12, 25)))  # Christmas Day
    return holidays


_CALENDAR_ERRORS = (ImportError, KeyError, TypeError, ValueError, RuntimeError, OSError)


def is_trading_day(market: str, date_str: str = None) -> dict:
    if date_str:
        d = datetime.strptime(date_str, "%Y-%m-%d")
        date_str = d.strftime("%Y-%m-%d")
    else:
        d = market_now(market)
        date_str = d.strftime("%Y-%m-%d")

    market = market.upper()

    if _is_weekend(d):
        return {"date": date_str, "market": market, "is_trading_day": False, "reason": "weekend"}

    if market == "CN":
        trading_dates = cn_trade_dates(d.year)
        if trading_dates and min(trading_dates) <= date_str <= max(trading_dates):
            is_td = date_str in trading_dates
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": "trading_day" if is_td else "holiday",
            }
        # A partial year must not make out-of-coverage weekdays look like confirmed holidays.
        try:
            is_td = _is_exchange_trading_day("XSHG", date_str)
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": "trading_day" if is_td else "holiday",
                "source": "exchange-calendars",
            }
        except Exception:
            pass  # beyond the years XSHG records (or not installed): label the weekday guess
        return {
            "date": date_str,
            "market": market,
            "is_trading_day": True,
            "reason": "assumed_trading_day (calendar unavailable)",
        }

    elif market == "HK":
        try:
            is_td = _is_exchange_trading_day("XHKG", date_str)
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": "trading_day" if is_td else "holiday",
                "source": "exchange-calendars",
            }
        except _CALENDAR_ERRORS:
            pass
        trading_dates = cn_trade_dates(d.year)
        if trading_dates and min(trading_dates) <= date_str <= max(trading_dates):
            is_td = date_str in trading_dates
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": (
                    "assumed_trading_day (approx, based on CN calendar)"
                    if is_td
                    else "assumed_holiday (approx, based on CN calendar)"
                ),
                "source": "cn-calendar-approximation",
            }
        return {"date": date_str, "market": market, "is_trading_day": True, "reason": "assumed_trading_day"}

    elif market == "US":
        try:
            is_td = _is_exchange_trading_day("XNYS", date_str)
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": "trading_day" if is_td else "holiday",
                "source": "exchange-calendars",
            }
        except _CALENDAR_ERRORS:
            pass
        if (d.month, d.day) in _us_holidays(d.year):
            return {"date": date_str, "market": market, "is_trading_day": False, "reason": "US_holiday"}
        return {
            "date": date_str,
            "market": market,
            "is_trading_day": True,
            "reason": "assumed_trading_day (rule-based US calendar)",
        }

    elif market in ("JP", "KR", "TW"):
        exchange_map = {"JP": "XTKS", "KR": "XKRX", "TW": "XTAI"}
        try:
            is_td = _is_exchange_trading_day(exchange_map[market], date_str)
            return {
                "date": date_str,
                "market": market,
                "is_trading_day": is_td,
                "reason": "trading_day" if is_td else "holiday",
                "source": "exchange-calendars",
            }
        except _CALENDAR_ERRORS:
            pass
        return {
            "date": date_str,
            "market": market,
            "is_trading_day": True,
            "reason": "assumed_trading_day (calendar unavailable)",
        }

    return {"date": date_str, "market": market, "error": f"Unknown market: {market}"}


def _walk_trading_days(market: str, count: int, d: datetime, step: timedelta, assumed: list | None) -> list[str]:
    if count <= 0:
        return []
    result = []
    max_search = count * 4 + 20  # CN Golden Week / Spring Festival close up to 9 days in a row
    for _ in range(max_search):
        d += step
        info = is_trading_day(market, d.strftime("%Y-%m-%d"))
        if info.get("is_trading_day"):
            result.append(d.strftime("%Y-%m-%d"))
            if assumed is not None and info.get("reason", "").startswith("assumed_trading_day"):
                assumed.append(result[-1])  # counted as a session only because no calendar covered it
            if len(result) >= count:
                break
    return result


def next_trading_days(market: str, count: int = 5, from_date: str = None, assumed: list | None = None) -> list[str]:
    d = datetime.strptime(from_date, "%Y-%m-%d") if from_date else market_now(market)
    return _walk_trading_days(market, count, d, timedelta(days=1), assumed)


def prev_trading_days(market: str, count: int = 5, from_date: str = None, assumed: list | None = None) -> list[str]:
    d = datetime.strptime(from_date, "%Y-%m-%d") if from_date else market_now(market)
    return _walk_trading_days(market, count, d, timedelta(days=-1), assumed)


def cmd_check(args):
    return is_trading_day(args.market, args.date)


# --------------- market phase (trading sessions, market-local time) ---------------

# exchange-calendars codes for the six supported markets. Session times and the
# timezone come from the calendar itself (hard dependency) — no hand-maintained
# tables to drift out of date (e.g. TSE extended its close to 15:30 in 2024-11).
_PHASE_CALENDAR = {"CN": "XSHG", "HK": "XHKG", "US": "XNYS", "JP": "XTKS", "KR": "XKRX", "TW": "XTAI"}


def _market_sessions(market: str):
    """(tz, [("HH:MM", "HH:MM"), ...]) for the market's current regular sessions,
    read off the exchange calendar. Markets without a lunch break get one session."""
    ver = _xcals_version()
    cache_key = (str(_cache.CACHE_DIR), ver, market)
    now = time.monotonic()
    cached_memo = _MARKET_SESSIONS.get(cache_key)
    if cached_memo is not None and now < cached_memo[0]:
        return cached_memo[1]

    def fetch():
        import exchange_calendars as xcals

        cal = xcals.get_calendar(_PHASE_CALENDAR[market])
        open_t, close_t = cal.open_times[-1][1], cal.close_times[-1][1]
        # break_start_times is None for never-broken calendars (XNYS), and its last
        # entry carries None where the break was dropped (XKRX, 2000) — only a real
        # time means lunch
        breaks = cal.break_start_times
        last_break = breaks[-1][1] if breaks else None
        if last_break is not None:
            sessions = [
                [open_t.strftime("%H:%M"), last_break.strftime("%H:%M")],
                [cal.break_end_times[-1][1].strftime("%H:%M"), close_t.strftime("%H:%M")],
            ]
        else:
            sessions = [[open_t.strftime("%H:%M"), close_t.strftime("%H:%M")]]
        return {"tz": str(cal.tz), "sessions": sessions, "fetched_at": time.time()}

    data = cached(f"market-sessions:v1:{ver}:{market}", WEEK, fetch)
    memo = (ZoneInfo(data["tz"]), [tuple(pair) for pair in data["sessions"]])
    remaining = max(0.0, WEEK - max(0.0, time.time() - float(data.get("fetched_at", 0.0))))
    if remaining > 0:
        _MARKET_SESSIONS[cache_key] = (now + remaining, memo)
    return memo


def market_phase(market: str, at: str = None) -> dict:
    """Trading phase of a market at a market-local time (`at` = "YYYY-MM-DDTHH:MM:SS")."""
    market = market.upper()
    if market not in _PHASE_CALENDAR:
        return {"market": market, "error": f"Unknown market: {market}"}
    try:
        tz, sessions = _market_sessions(market)
    except Exception as e:
        return {"market": market, "error": f"exchange calendar unavailable: {error_message(e)}"}
    try:
        naive = datetime.strptime(at, "%Y-%m-%dT%H:%M:%S") if at else None
    except ValueError as e:
        return {"market": market, "error": f"invalid --at (want YYYY-MM-DDTHH:MM:SS): {error_message(e)}"}
    local = datetime.now(tz) if naive is None else naive.replace(tzinfo=tz)
    date_str = local.strftime("%Y-%m-%d")
    day_status = is_trading_day(market, date_str)
    is_td = bool(day_status.get("is_trading_day"))
    sessions_estimated = False
    if not is_td:
        sessions = []
    else:
        try:
            actual = _exchange_day_sessions(_PHASE_CALENDAR[market], local.date())
        except Exception:
            actual = []
        if actual:
            sessions = actual
        else:
            sessions_estimated = True
    clock = local.time()
    hours = [(wall_time.fromisoformat(opening), wall_time.fromisoformat(closing)) for opening, closing in sessions]
    if not is_td:
        phase, label = "closed", "休市"
    elif len(hours) > 1:
        (m_open, m_close), (a_open, a_close) = hours
        if clock < m_open:
            phase, label = "pre_market", "盘前"
        elif clock <= m_close:
            phase, label = "morning", "早盘"
        elif clock < a_open:
            phase, label = "lunch_break", "午间休市"
        elif clock <= a_close:
            phase, label = "afternoon", "午盘"
        else:
            phase, label = "post_market", "盘后"
    else:
        s_open, s_close = hours[0]
        if clock < s_open:
            phase, label = "pre_market", "盘前"
        elif clock <= s_close:
            phase, label = "intraday", "交易中"
        else:
            phase, label = "post_market", "盘后"
    return {
        "market": market,
        "date": date_str,
        "local_time": local.strftime("%Y-%m-%dT%H:%M:%S"),
        "timezone": str(tz),
        "is_trading_day": is_td,
        "trading_day_reason": day_status.get("reason"),
        "phase": phase,
        "phase_label": label,
        "sessions": sessions,
        "sessions_estimated": sessions_estimated,
    }


def cmd_next(args):
    assumed = []
    days = next_trading_days(args.market, args.count, args.date, assumed)
    return {"market": args.market, "next_trading_days": days, "assumed_trading_days": assumed}


def cmd_prev(args):
    assumed = []
    days = prev_trading_days(args.market, args.count, args.date, assumed)
    return {"market": args.market, "prev_trading_days": days, "assumed_trading_days": assumed}


def cmd_phase(args):
    return market_phase(args.market, args.at)


PHASES_DEADLINE = 7.0  # Stay below dashboard/snapshot.ts's 10 s batch timeout so one slow market stays isolated.


def cmd_phases(args):
    raw = args.markets or ",".join(MARKETS)
    markets = list(dict.fromkeys(m.strip().upper() for m in raw.split(",") if m.strip()))
    if not markets:
        return {"error": "No markets specified"}
    unknown = [m for m in markets if m not in _PHASE_CALENDAR]
    if unknown:
        return {"error": f"Unknown market: {', '.join(unknown)}"}
    if len(markets) == 1:
        try:
            return {markets[0]: market_phase(markets[0], args.at)}
        except Exception as exc:
            return {markets[0]: {"error": error_message(exc)}}
    results = {m: {"error": "phase lookup timed out"} for m in markets}

    def run(market: str):
        try:
            results[market] = market_phase(market, args.at)
        except Exception as exc:
            results[market] = {"error": error_message(exc)}

    # Daemon threads: a slow cold calendar fetch cannot block or kill the other markets in the batch.
    threads = [threading.Thread(target=run, args=(m,), daemon=True) for m in markets]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + PHASES_DEADLINE
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return dict(results)


def cmd_events(args):
    from _market_calendar import get_upcoming_events

    watchlist = [s.strip() for s in (args.watchlist or "").split(",") if s.strip()]
    try:
        return get_upcoming_events(days=args.days, watchlist=watchlist)
    except Exception as exc:
        return {"error": error_message(exc)}


def main():
    parser = argparse.ArgumentParser(description="Trading calendar")
    sub = parser.add_subparsers(dest="command")

    p_check = sub.add_parser("check")
    p_check.add_argument("market", type=str.upper, choices=MARKETS)
    p_check.add_argument("--date", default=None, help="Date in YYYY-MM-DD format")

    p_next = sub.add_parser("next")
    p_next.add_argument("market", type=str.upper, choices=MARKETS)
    p_next.add_argument("--count", type=int, default=5)
    p_next.add_argument("--date", default=None)

    p_prev = sub.add_parser("prev")
    p_prev.add_argument("market", type=str.upper, choices=MARKETS)
    p_prev.add_argument("--count", type=int, default=5)
    p_prev.add_argument("--date", default=None)

    p_phase = sub.add_parser("phase")
    p_phase.add_argument("market", type=str.upper, choices=MARKETS)
    p_phase.add_argument("--at", default=None, help='Market-local time "YYYY-MM-DDTHH:MM:SS" (default: now)')

    p_phases = sub.add_parser("phases", help="Batch trading phase query for multiple markets")
    p_phases.add_argument("markets", nargs="?", default=",".join(MARKETS), help="Comma-separated markets")
    p_phases.add_argument("--at", default=None, help='Market-local time "YYYY-MM-DDTHH:MM:SS" (default: now)')

    p_events = sub.add_parser("events", help="Upcoming financial events (unlocks, earnings, dividends)")
    p_events.add_argument("--days", type=int, default=7)
    p_events.add_argument("--watchlist", default="", help="Comma-separated watchlist symbols to highlight")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    dispatch = {
        "check": cmd_check,
        "next": cmd_next,
        "prev": cmd_prev,
        "phase": cmd_phase,
        "phases": cmd_phases,
        "events": cmd_events,
    }
    result = dispatch[args.command](args)
    print(json.dumps(json_safe(result), ensure_ascii=False, allow_nan=False, default=str))
    if isinstance(result, dict) and "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
