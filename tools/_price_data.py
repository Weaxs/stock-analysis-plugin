"""Daily price history and adjustment checks shared by research and backtesting."""

from datetime import datetime

import pandas as pd
from _data_quality import UNSPECIFIED_BASIS
from _inproc import run_tool_fast as run_tool


def fetch_kline(
    symbol: str, start: str | None, end: str | None, include_warmup: bool = False, warmup_bars: int = 0
) -> pd.DataFrame:
    count = 500
    if start and end:
        d0 = datetime.strptime(start, "%Y-%m-%d")
        d1 = datetime.strptime(end, "%Y-%m-%d")
        count = max((datetime.now() - d0).days + 60, (d1 - d0).days + 60, 300)
    count += warmup_bars

    data = run_tool(
        "stock_data.py", ["kline", symbol, "--period", "daily", "--count", str(count)], preserve_errors=True
    )
    if data is None:
        raise RuntimeError(f"Failed to fetch kline for {symbol}")
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(data["error"])

    df = pd.DataFrame(data)
    for c in ["open", "high", "low", "close", "volume"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.sort_values("date").reset_index(drop=True)

    if start and not include_warmup:
        df = df[df["date"] >= start]
    if end:
        df = df[df["date"] <= end]
    return df.reset_index(drop=True)


def series_basis(df: pd.DataFrame, *, allow_unknown: bool = False) -> str:
    """A missing column is legacy input. Simulation also rejects an explicitly unknown basis."""
    if "adjusted" not in df:
        return UNSPECIFIED_BASIS
    bases = set(df["adjusted"].fillna("unknown").astype(str))
    if allow_unknown and bases == {"unknown"}:
        return "unknown"
    if not bases or not bases <= {"qfq", "total_return", "none"}:
        raise ValueError("adjusted contains unknown adjustment basis; expected qfq, total_return or none")
    if len(bases) != 1:
        raise ValueError("adjusted must use a single adjustment basis: qfq, total_return or none")
    return bases.pop()
