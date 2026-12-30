"""Stateless research: inputs."""

import json
import math
import sys
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from _stock_codes import _canonical_symbol


class RawNumber(float):
    def __new__(cls, value):
        instance = super().__new__(cls, value)
        instance.raw = value
        return instance

    def __str__(self):
        return self.raw

    def __repr__(self):
        return self.raw


class JsonExactNumber:
    def __init__(self, raw):
        self.raw = raw


def int_to_decimal(value):
    if value.bit_length() < 14000 or not hasattr(sys, "set_int_max_str_digits"):
        return str(value)
    previous = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        return str(value)
    finally:
        sys.set_int_max_str_digits(previous)


def json_dumps_exact(value, cache=None):
    cache = {} if cache is None else cache
    if isinstance(value, RawNumber):
        return value.raw
    if isinstance(value, JsonExactNumber):
        return value.raw
    if isinstance(value, Fraction):
        return json_dumps_exact(fraction_to_json_number(value), cache)
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                f"{json.dumps(key, ensure_ascii=False)}:{json_dumps_exact(item, cache)}" for key, item in value.items()
            )
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(json_dumps_exact(item, cache) for item in value) + "]"
    if isinstance(value, int) and not isinstance(value, bool):
        if value not in cache:
            cache[value] = int_to_decimal(value)
        return cache[value]
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def fraction_value(value):
    if isinstance(value, RawNumber):
        raw = value.raw
        if "e" in raw or "E" in raw:
            mantissa, exponent_text = raw.lower().split("e", 1)
            exponent = int(exponent_text)
            sign = -1 if mantissa.startswith("-") else 1
            whole, _, fraction = mantissa.lstrip("+-").partition(".")
            digits = whole + fraction
            if len(digits) < 4000:
                numerator = int(digits or "0")
                denominator = 10 ** len(fraction)
                if exponent >= 0:
                    numerator *= 10**exponent
                else:
                    denominator *= 10**-exponent
                return sign * Fraction(numerator, denominator)
        if len(raw) < 4000 and raw.lstrip("-").isdigit():
            return Fraction(int(raw))
        return Fraction(Decimal(raw))
    if isinstance(value, str):
        return Fraction(Decimal(value))
    if isinstance(value, (int, Decimal, Fraction)):
        return Fraction(value)
    return Fraction(Decimal(str(value)))


def fraction_decimal_places(value):
    denominator = value.denominator
    twos = (denominator & -denominator).bit_length() - 1
    remainder = denominator >> twos
    if remainder == 1:
        return twos
    estimate = int(remainder.bit_length() / 2.321928094887362)
    for fives in range(max(0, estimate - 2), estimate + 3):
        if 5**fives == remainder:
            return max(twos, fives)
    return None


def number(value, name, minimum=None, maximum=None):
    if isinstance(value, RawNumber):
        exact = fraction_value(value)
        if (
            minimum is not None
            and exact < fraction_value(minimum)
            or maximum is not None
            and exact > fraction_value(maximum)
        ):
            raise ValueError(f"{name} outside allowed range")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        raise ValueError(f"{name} outside allowed range")
    return value


def exact_value(value):
    return fraction_value(value) if isinstance(value, RawNumber) else value


def positive(value, name):
    if isinstance(value, Fraction):
        if value <= 0:
            raise ValueError(f"{name} must be positive")
        return value
    value = number(value, name, minimum=0)
    if exact_value(value) == 0:
        raise ValueError(f"{name} must be positive")
    return value


def integer(value, name, minimum, maximum=None):
    value = number(value, name, minimum, maximum)
    if isinstance(value, RawNumber):
        exact = fraction_value(value)
        if exact.denominator != 1:
            raise ValueError(f"{name} must be an integer")
        return int(exact)
    if int(value) != value:
        raise ValueError(f"{name} must be an integer")
    return int(value)


def text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value.strip()


def rows(value, name, minimum=1, maximum=100):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has invalid row count")
    if not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must contain objects")
    return value


def prices(value, date_cache=None):
    result = {}
    for row in rows(value, "prices", 2, 20000):
        raw_date = row["date"]
        if date_cache is not None and isinstance(raw_date, str) and raw_date in date_cache:
            day = raw_date
        else:
            day = date.fromisoformat(raw_date).isoformat()
            if day != raw_date:
                raise ValueError("price dates must be unique YYYY-MM-DD")
            if date_cache is not None:
                date_cache.add(day)
        if day in result:
            raise ValueError("price dates must be unique YYYY-MM-DD")
        result[day] = positive(row["close"], "close")
    return dict(sorted(result.items()))


def history_returns(history, common, cache):
    state = cache.get(id(history))
    if state is None:
        state = {"previous": {}, "adjacent": {}}
        for previous, day in zip(history, list(history)[1:]):
            state["previous"][day] = previous
            state["adjacent"][day] = (
                fraction_value(history[day]) - fraction_value(history[previous])
            ) / fraction_value(history[previous])
        cache[id(history)] = state
    values = []
    for previous, day in zip(common, common[1:]):
        if state["previous"].get(day) == previous:
            values.append(state["adjacent"][day])
        else:
            values.append(
                (fraction_value(history[day]) - fraction_value(history[previous])) / fraction_value(history[previous])
            )
    return values


def fraction_to_json_number(value, rounding=None):
    value = fraction_value(value)
    if value.denominator == 1:
        return value.numerator
    places = fraction_decimal_places(value)
    if places is not None:
        scaled = value.numerator * (10**places // value.denominator)
        digits = int_to_decimal(abs(scaled)).rjust(places + 1, "0")
        sign = "-" if scaled < 0 else ""
        return JsonExactNumber(f"{sign}{digits[:-places]}.{digits[-places:]}" if places else f"{sign}{digits}")
    numerator_text = int_to_decimal(value.numerator)
    denominator_text = int_to_decimal(value.denominator)
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.Emax = max(ctx.Emax, len(numerator_text) + len(denominator_text) + 10)
        ctx.Emin = min(ctx.Emin, -ctx.Emax)
        if rounding is not None:
            ctx.rounding = rounding
        raw = format(Decimal(numerator_text) / Decimal(denominator_text), "e")
    return JsonExactNumber(raw)


def fetch_dataset(symbol, p):
    from _price_data import fetch_kline

    symbol = text(symbol, "symbol")
    start = date.fromisoformat(p["start_date"]).isoformat()
    end = date.fromisoformat(p["end_date"]).isoformat()
    if start != p["start_date"] or end != p["end_date"] or start >= end:
        raise ValueError("start_date/end_date must be ordered YYYY-MM-DD")
    frame = fetch_kline(symbol, start, end)
    if frame.empty:
        raise ValueError("No price data in requested range")
    frame["date"] = frame["date"].dt.strftime("%Y-%m-%d")
    bars = frame.to_dict("records")
    basis = sorted({bar["adjusted"] for bar in bars if isinstance(bar.get("adjusted"), str) and bar["adjusted"]})
    return {
        "symbol": symbol,
        "bars": bars,
        "price_basis": ",".join(basis) if basis else "unspecified_provider_basis",
        "coverage": {
            "requested_start": start,
            "requested_end": end,
            "actual_start": bars[0]["date"],
            "actual_end": bars[-1]["date"],
        },
    }


def research_symbol(value):
    return _canonical_symbol(text(value, "symbol"))


def display_symbol(value, spellings):
    """Use the first spelling for all references to an instrument in one request."""
    symbol = text(value, "symbol")
    return spellings.setdefault(_canonical_symbol(symbol), symbol)


def keyed(items, key):
    result = {}
    for item in rows(items, key, maximum=20000):
        name = research_symbol(item[key]) if key == "symbol" else text(item[key], key)
        if name in result:
            raise ValueError("duplicate key")
        result[name] = item
    return result


def weights(items, key, *, partial=False):
    values = {k: number(v[key], key, 0, 1) for k, v in items.items()}
    total = math.fsum(values.values())
    if total > 1 + 1e-9 or (not partial and abs(total - 1) > 1e-9):
        raise ValueError("invalid weight sum")
    return values


def iso_day(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return value
