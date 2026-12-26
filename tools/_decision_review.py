"""Single long decision at closing prices against a fixed, fully funded cash budget."""

from statistics import fmean


def decision_review(data, prices, positive, number, integer, text):
    allowed = {"symbol", "prices", "entry_date", "exit_date", "dca_interval", "fee_rate"}
    if not isinstance(data, dict) or data.keys() - allowed:
        raise ValueError("unexpected decision review parameters")
    symbol = text(data["symbol"], "symbol")
    bars = data["prices"]
    closes = prices(bars)
    dates = list(closes)
    if dates != [bar["date"] for bar in bars]:
        raise ValueError("prices must be chronological")
    entry = dates.index(data["entry_date"])
    exit_date = data.get("exit_date")
    exit_index = dates.index(exit_date) if exit_date is not None else len(dates) - 1
    if exit_date is not None and exit_index <= entry:
        raise ValueError("exit must follow entry")
    buy = closes[dates[entry]]
    sell = closes[dates[exit_index]]
    last = closes[dates[-1]]
    peak = trough = buy
    for i, bar in enumerate(bars):
        high = positive(bar["high"], "high")
        low = positive(bar["low"], "low")
        if not low <= bar["close"] <= high:
            raise ValueError("close must lie within the daily range")
        if entry < i <= exit_index:
            peak = max(peak, high)
            trough = min(trough, low)

    interval = integer(data.get("dca_interval", 1), "dca_interval", 1)
    installments = dates[::interval]
    fee = number(data.get("fee_rate", 0), "fee_rate", 0, 0.1)
    sale_factor = 1 - fee if exit_date else 1
    actual = sell / buy * sale_factor / (1 + fee) - 1
    hold = last / closes[dates[0]] / (1 + fee) - 1
    dca = fmean(last / closes[day] for day in installments) / (1 + fee) - 1
    return {
        "symbol": symbol,
        "start_date": dates[0],
        "as_of": dates[-1],
        "entry_date": dates[entry],
        "exit_date": exit_date,
        "mfe": peak / buy - 1,
        "mae": trough / buy - 1,
        "post_sale_return": last / sell - 1 if exit_index < len(dates) - 1 else None,
        "decision_return": actual,
        "hold_return": hold,
        "dca_return": dca,
        "dca_interval": interval,
        "dca_installments": len(installments),
        "fee_rate": fee,
        "vs_hold": actual - hold,
        "vs_dca": actual - dca,
        "method": (
            "Decimal returns. One long lot at closing prices. MFE/MAE include entry close and subsequent "
            "daily ranges through exit close. Post-sale price return ends at the final close. "
            "All strategies start with the same cash, zero interest and fractional shares. "
            "Hold buys at first close. DCA divides capital equally from first close every dca_interval "
            "supplied sessions. Fees apply only to executed trades. Unsold positions are marked at final close."
        ),
        "limitations": ["Supply complete sessions on one adjusted basis. No intraday fills, taxes or external flows."],
    }
