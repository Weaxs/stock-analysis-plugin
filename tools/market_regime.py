#!/usr/bin/env python3
"""Market regime detection — classify market phase to guide strategy selection."""

import argparse
import json
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _inproc import run_tool_fast as _run_tool
from _subproc import utf8_stdio
from technical import bollinger_series, ma_series, macd_series, rsi_series

INDEX_MAP = {
    "A": ("000001", "上证综指"),
    "HK": ("^HSI", "恒生指数"),
    "US": ("^GSPC", "标普500"),
    "JP": ("^N225", "日经225"),
    "KR": ("^KS11", "韩国KOSPI"),
    "TW": ("^TWII", "台湾加权指数"),
}

REGIME_CN = {
    "trending_up": "上涨趋势",
    "trending_down": "下跌趋势",
    "sideways": "横盘震荡",
    "volatile": "高波动",
    "mixed": "混合状态",
}

SKILL_RECOMMEND = {
    "trending_up": {
        "recommend": ["bull-trend", "volume-breakout", "ma-crossover", "dragon-head"],
        "avoid": ["bottom-volume"],
    },
    "trending_down": {"recommend": ["shrink-pullback", "bottom-volume"], "avoid": ["bull-trend", "volume-breakout"]},
    "sideways": {"recommend": ["box-oscillation", "shrink-pullback"], "avoid": ["dragon-head"]},
    "volatile": {"recommend": ["chan-theory", "wave-theory", "emotion-cycle"], "avoid": ["bull-trend"]},
    "mixed": {"recommend": ["shrink-pullback", "chan-theory"], "avoid": []},
}


def _get_index_kline(market: str) -> list:
    code, _ = INDEX_MAP[market]
    # A 股指数走显式交易所前缀（sh000001），避免与深市个股 000001（平安银行）撞代码
    data = _run_tool(
        "stock_data.py", ["kline", f"sh{code}" if market == "A" else code, "--period", "daily", "--count", "80"]
    )
    if isinstance(data, list) and len(data) > 0:
        return data
    return []


def _compute_indicators(klines: list) -> dict:
    import numpy as np

    raw = pd.DataFrame(klines)
    df = raw.reindex(columns=["close", "high", "low"]).apply(pd.to_numeric, errors="coerce")
    df = df[np.isfinite(df).all(axis=1) & (df > 0).all(axis=1)]
    closes = df["close"].to_numpy()
    if len(closes) < 20:
        return {}

    close_s = pd.Series(closes)
    ma5 = float(ma_series(close_s, 5).iloc[-1])
    ma10 = float(ma_series(close_s, 10).iloc[-1])
    ma20 = float(ma_series(close_s, 20).iloc[-1])
    ma60 = float(ma_series(close_s, 60).iloc[-1]) if len(closes) >= 60 else None
    close = float(closes[-1])

    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()

    tr_values = []
    for i in range(-min(14, len(closes) - 1), 0):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        tr_values.append(tr)
    atr = np.mean(tr_values) if tr_values else 0
    atr_ratio = atr / close if close > 0 else 0

    upper, mid, lower = bollinger_series(close_s)
    boll_width = float((upper.iloc[-1] - lower.iloc[-1]) / mid.iloc[-1]) if mid.iloc[-1] > 0 else 0
    rsi14 = float(rsi_series(close_s, 14).iloc[-1])

    # Real EMA12-EMA26 (the old code mislabeled an np.mean simple average as EMA).
    dif, _, _ = macd_series(close_s)
    macd_trend = "bullish" if float(dif.iloc[-1]) > 0 else "bearish"

    ma_spread = abs(ma5 - ma20) / ma20 if ma20 > 0 else 0

    prev_close = float(closes[-2]) if len(closes) >= 2 else close
    change_pct = (close - prev_close) / prev_close * 100 if prev_close > 0 else 0
    as_of = pd.to_datetime(raw.iloc[df.index[-1]].get("date"), errors="coerce")

    return {
        "as_of": as_of.strftime("%Y-%m-%d") if not pd.isna(as_of) else None,
        "dropped_rows": len(klines) - len(df),
        "ma5": round(ma5, 2),
        "ma10": round(ma10, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2) if ma60 is not None else None,
        "close": round(close, 2),
        "change_pct": round(change_pct, 2),
        "atr_ratio": round(atr_ratio, 4),
        "boll_width": round(boll_width, 4),
        "rsi14": round(rsi14, 1),
        "macd_trend": macd_trend,
        "ma_spread_pct": round(ma_spread * 100, 2),
    }


def classify_regime(ind: dict) -> tuple:
    ma5 = ind["ma5"]
    ma10 = ind["ma10"]
    ma20 = ind["ma20"]
    ma60 = ind["ma60"]
    close = ind["close"]
    atr_ratio = ind["atr_ratio"]
    boll_width = ind["boll_width"]
    ma_spread = ind["ma_spread_pct"] / 100

    bullish_ma = ma5 > ma10 > ma20
    bearish_ma = ma5 < ma10 < ma20
    above_ma60 = close > ma60 if ma60 is not None else None
    high_volatility = atr_ratio > 0.025 or boll_width > 0.15
    strong_trend = ma_spread > 0.03

    if bullish_ma and above_ma60 and strong_trend:
        regime = "trending_up"
        confidence = 0.85 + (0.1 if ma_spread > 0.05 else 0)
    elif bearish_ma and above_ma60 is not None and not above_ma60 and strong_trend:
        regime = "trending_down"
        confidence = 0.85 + (0.1 if ma_spread > 0.05 else 0)
    elif high_volatility and not strong_trend:
        regime = "volatile"
        confidence = 0.7
    elif not strong_trend and not high_volatility:
        regime = "sideways"
        confidence = 0.75
    else:
        regime = "mixed"
        confidence = 0.5

    ma_arrangement = "bullish" if bullish_ma else ("bearish" if bearish_ma else "mixed")
    return regime, min(confidence, 0.95), ma_arrangement


def _detect_sector_heat(market: str) -> bool:
    if market != "A":
        return False
    data = _run_tool("stock_data.py", ["sector_rankings", "--top", "5", "--direction", "both"])
    if not isinstance(data, dict):
        return False
    top = data.get("top", [])
    bottom = data.get("bottom", [])
    if not top or not bottom:
        return False
    try:
        top_pct = float(top[0].get("change_pct", 0))
        bottom_pct = float(bottom[0].get("change_pct", 0))
        return top_pct > 3 and bottom_pct < -1
    except (ValueError, TypeError, IndexError):
        return False


def detect_regime(market: str = "A") -> dict:
    market = market.upper()
    if market not in INDEX_MAP:
        return {"error": f"Unsupported market: {market}. Use {'/'.join(INDEX_MAP)}"}

    code, name = INDEX_MAP[market]
    sector_future = None
    if market == "A":
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            kline_f = pool.submit(_get_index_kline, market)
            sector_f = pool.submit(_detect_sector_heat, market)
            klines = kline_f.result()
            sector_future = sector_f
    else:
        klines = _get_index_kline(market)
    if not klines:
        return {"error": f"Failed to fetch index data for {name}"}

    import numpy as np

    if pd.isna(pd.to_datetime(klines[-1].get("date"), errors="coerce")):
        return {"error": "Latest index bar has invalid date"}
    latest = pd.DataFrame([klines[-1]]).reindex(columns=["close", "high", "low"]).apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(latest).all().all() or not (latest > 0).all().all():
        return {"error": "Latest index bar has invalid OHLC data"}
    ind = _compute_indicators(klines)
    if not ind:
        return {"error": "Insufficient data to compute indicators"}

    regime, confidence, ma_arrangement = classify_regime(ind)
    sector_heat = sector_future.result() if sector_future is not None else _detect_sector_heat(market)

    skills = SKILL_RECOMMEND.get(regime, {"recommend": [], "avoid": []})
    recommended = list(skills["recommend"])
    avoid = list(skills["avoid"])
    if sector_heat:
        if "dragon-head" not in recommended:
            recommended.append("dragon-head")
        if "emotion-cycle" not in recommended:
            recommended.append("emotion-cycle")

    return {
        "market": market,
        "index": {
            "code": code,
            "name": name,
            "close": ind["close"],
            "change_pct": ind["change_pct"],
            "as_of": ind["as_of"],
        },
        "regime": regime,
        "regime_cn": REGIME_CN.get(regime, regime),
        "confidence": round(confidence, 2),
        "indicators": {
            "ma_arrangement": ma_arrangement,
            "above_ma60": ind["close"] > ind["ma60"] if ind["ma60"] is not None else None,
            "ma_spread_pct": ind["ma_spread_pct"],
            "atr_ratio": ind["atr_ratio"],
            "boll_width": ind["boll_width"],
            "rsi14": ind["rsi14"],
            "macd_trend": ind["macd_trend"],
        },
        "sector_heat": sector_heat,
        "recommended_skills": recommended,
        "avoid_skills": avoid,
        "warnings": [f"Dropped {ind['dropped_rows']} invalid OHLC rows"] if ind["dropped_rows"] else [],
    }


def main():
    parser = argparse.ArgumentParser(description="Market regime detection")
    sub = parser.add_subparsers(dest="command")

    p_detect = sub.add_parser("detect")
    p_detect.add_argument("market", nargs="?", default="A", choices=list(INDEX_MAP))

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "detect":
        result = detect_regime(args.market)
        print(json.dumps(result, ensure_ascii=False, default=str))
        if "error" in result:
            sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
