"""Market detection, A-share board/ETF classification, and price-limit helpers."""

import re
from decimal import ROUND_HALF_UP, Decimal

_BSE_PREFIXES = ("43", "81", "82", "83", "87", "88", "92")

# Explicitly exchange-prefixed A-share codes (sh600519 / sz000858 / bj920001).
# Bare 6-digit codes are always stocks; the prefix is the disambiguation escape
# hatch for index codes (sh000001 = 上证指数, not 平安银行).
_A_PREFIXED_RE = re.compile(r"(?:sh|sz|bj)\d{6}", re.IGNORECASE)
_A_INDEX_RE = re.compile(r"(?:sh000\d{3}|sz399\d{3})", re.IGNORECASE)
_US_CLASS_SHARE_RE = re.compile(r"[A-Z][A-Z0-9-]*[.-][ABC]", re.IGNORECASE)
# Yahoo has no Hang Seng Tech index; Tencent serves its live quote and daily history.
_TENCENT_HK_INDEX = {"^HSTECH": "hkHSTECH"}


# region -> {index symbol -> display name}; CN is handled separately via akshare.
_REGION_INDEX_SYMBOLS = {
    "hk": {"^HSI": "恒生指数", "^HSCE": "恒生国企指数", "^HSTECH": "恒生科技指数"},
    "us": {"^DJI": "道琼斯", "^IXIC": "纳斯达克", "^GSPC": "标普500", "^RUT": "罗素2000"},
    "jp": {"^N225": "日经225", "^TOPX": "东证指数"},
    "kr": {"^KS11": "韩国KOSPI", "^KQ11": "韩国KOSDAQ"},
    "tw": {"^TWII": "台湾加权指数"},
}
_INDEX_MARKETS = {symbol: region.upper() for region, symbols in _REGION_INDEX_SYMBOLS.items() for symbol in symbols}


def detect_market(symbol: str) -> str:
    s = symbol.strip().upper()
    if s in _INDEX_MARKETS:
        return _INDEX_MARKETS[s]
    if _A_PREFIXED_RE.fullmatch(s):
        return "A"
    if s.endswith(".HK"):
        return "HK"
    if s.endswith(".T"):
        return "JP"
    if s.endswith((".KS", ".KQ")):
        return "KR"
    if s.endswith((".TW", ".TWO")):
        return "TW"
    if re.fullmatch(r"\d{6}", s):
        return "A"
    return "US"


def is_index_symbol(symbol: str) -> bool:
    """Check before dropping an exchange prefix for a stock-only data source."""
    symbol = symbol.strip()
    return symbol.startswith("^") or _A_INDEX_RE.fullmatch(symbol) is not None


def is_a_share_listing(symbol: str) -> bool:
    """The mainland stock and ETF feeds do not accept explicit indices."""
    return detect_market(symbol) == "A" and not is_index_symbol(symbol)


def research_market(symbol: str) -> str:
    """Comparisons require a known market even when a provider accepts an arbitrary index ticker."""
    symbol = symbol.strip()
    if symbol.startswith("^") and symbol.upper() not in _INDEX_MARKETS:
        raise ValueError("unknown index market")
    return detect_market(symbol)


def normalize_stock_code(symbol: str) -> dict:
    """Classify A-share stock code into board/type with limit-up/down ratio."""
    symbol = symbol.strip()
    info = {"market": detect_market(symbol), "board": "main", "is_etf": False, "limit_pct": 0.10}
    if is_index_symbol(symbol):
        info.update(board="index", limit_pct=None)
        return info
    if info["market"] != "A":
        info["limit_pct"] = None
        return info

    code = symbol[2:] if _A_PREFIXED_RE.fullmatch(symbol) else symbol
    prefix2 = code[:2]
    prefix3 = code[:3]

    if prefix3 == "688":
        info["board"] = "STAR"
        info["limit_pct"] = 0.20
    elif prefix2 == "30":
        info["board"] = "ChiNext"
        info["limit_pct"] = 0.20
    elif prefix2 in _BSE_PREFIXES:
        info["board"] = "BSE"
        info["limit_pct"] = 0.30
    elif prefix2 in ("51", "52", "56", "58", "15", "16", "18"):
        info["is_etf"] = True
        info["board"] = "ETF"
        info["limit_pct"] = None

    return info


def calc_limit_price(pre_close: float, ratio: float, direction: str = "up") -> float:
    """Calculate limit-up or limit-down price with decimal round-half-up."""
    sign = 1 if direction == "up" else -1
    price = Decimal(str(pre_close)) * (1 + sign * Decimal(str(ratio)))
    return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _cn_code(symbol: str) -> str:
    """Exchange-prefixed code shared by Tencent and Sina: 600519 → sh600519, BSE → bj920001."""
    symbol = symbol.strip()
    if _A_PREFIXED_RE.fullmatch(symbol):
        return symbol.lower()
    if symbol.startswith(_BSE_PREFIXES):
        return f"bj{symbol}"
    return f"sh{symbol}" if symbol.startswith(("5", "6", "9")) else f"sz{symbol}"


def _tushare_code(symbol: str) -> str:
    code = _cn_code(symbol)
    return f"{code[2:]}.{code[:2].upper()}"


def hk_code(symbol: str) -> str | None:
    """Five-digit listing code, accepting redundant leading zeroes but no extra significant digits."""
    match = re.fullmatch(r"0*([0-9]{1,5})\.HK", symbol.strip(), re.IGNORECASE)
    return match[1].zfill(5) if match else None


def require_hk_code(symbol: str) -> str:
    code = hk_code(symbol)
    if code is None:
        raise ValueError("invalid HK symbol")
    return code


def _canonical_symbol(symbol: str) -> str:
    raw = str(symbol).strip()
    upper = raw.upper()
    # A-share explicit indices keep lowercase prefix (sh000xxx / sz399xxx)
    if _A_INDEX_RE.fullmatch(upper):
        return upper.lower()
    # A-share stocks / ETFs: sh600519 and 600519 refer to the same instrument
    if _A_PREFIXED_RE.fullmatch(upper):
        return upper[2:] if _cn_code(upper[2:]) == upper.lower() else upper.lower()
    if _US_CLASS_SHARE_RE.fullmatch(upper):
        return upper.replace(".", "-")
    code = hk_code(upper)
    return f"{code}.HK" if code else upper
