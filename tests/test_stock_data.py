from tools.stock_data import calc_limit_price, detect_market, normalize_stock_code


class TestDetectMarket:
    def test_a_share_6_digit(self):
        assert detect_market("600519") == "A"
        assert detect_market("000001") == "A"
        assert detect_market("300750") == "A"
        assert detect_market("688981") == "A"

    def test_a_share_explicit_exchange_prefix(self):
        assert detect_market("sh000001") == "A"
        assert detect_market("SZ399006") == "A"

    def test_hk(self):
        assert detect_market("0700.HK") == "HK"
        assert detect_market("9988.hk") == "HK"

    def test_us(self):
        assert detect_market("AAPL") == "US"
        assert detect_market("TSLA") == "US"
        assert detect_market("MSFT") == "US"

    def test_jp(self):
        assert detect_market("7203.T") == "JP"
        assert detect_market("6758.t") == "JP"

    def test_kr(self):
        assert detect_market("005930.KS") == "KR"
        assert detect_market("035720.KQ") == "KR"

    def test_tw(self):
        assert detect_market("2330.TW") == "TW"
        assert detect_market("6510.TWO") == "TW"


class TestNormalizeStockCode:
    def test_main_board(self):
        info = normalize_stock_code("600519")
        assert info["market"] == "A"
        assert info["board"] == "main"
        assert info["limit_pct"] == 0.10

    def test_star_board(self):
        info = normalize_stock_code("688981")
        assert info["board"] == "STAR"
        assert info["limit_pct"] == 0.20

    def test_chinext(self):
        info = normalize_stock_code("300750")
        assert info["board"] == "ChiNext"
        assert info["limit_pct"] == 0.20

    def test_bse(self):
        info = normalize_stock_code("430047")
        assert info["board"] == "BSE"
        assert info["limit_pct"] == 0.30

    def test_etf(self):
        info = normalize_stock_code("510300")
        assert info["board"] == "ETF"
        assert info["is_etf"] is True
        assert info["limit_pct"] is None

    def test_us_no_limit(self):
        info = normalize_stock_code("AAPL")
        assert info["market"] == "US"
        assert info["limit_pct"] is None

    def test_hk_no_limit(self):
        info = normalize_stock_code("0700.HK")
        assert info["market"] == "HK"
        assert info["limit_pct"] is None


class TestCalcLimitPrice:
    def test_limit_up_10pct(self):
        result = calc_limit_price(10.0, 0.10, "up")
        assert abs(result - 11.0) < 0.01

    def test_limit_down_10pct(self):
        result = calc_limit_price(10.0, 0.10, "down")
        assert abs(result - 9.0) < 0.01

    def test_limit_up_20pct(self):
        result = calc_limit_price(10.0, 0.20, "up")
        assert abs(result - 12.0) < 0.01

    def test_limit_down_20pct(self):
        result = calc_limit_price(10.0, 0.20, "down")
        assert abs(result - 8.0) < 0.01

    def test_exchange_rounding(self):
        result = calc_limit_price(13.57, 0.10, "up")
        assert abs(result - 14.93) < 0.01

    def test_exact_half_cent_uses_decimal_half_up(self):
        assert calc_limit_price(1.15, 0.10, "up") == 1.27
        assert calc_limit_price(1.45, 0.30, "down") == 1.02


class TestDetectMarketEdgeCases:
    def test_empty_string_falls_back_to_us(self):
        assert detect_market("") == "US"

    def test_bse_codes_are_a_share(self):
        assert detect_market("830799") == "A"
        assert detect_market("430047") == "A"
        assert detect_market("920001") == "A"

    def test_prefixed_codes(self):
        assert detect_market("sh600519") == "A"
        assert detect_market("bj920001") == "A"


class TestNormalizeStockCodeEdgeCases:
    def test_empty_string(self):
        info = normalize_stock_code("")
        assert info["market"] == "US"  # detect_market fallback for unrecognized input
        assert info["limit_pct"] is None

    def test_bse_8_prefix(self):
        info = normalize_stock_code("830799")
        assert info["board"] == "BSE"
        assert info["limit_pct"] == 0.30

    def test_bse_92_prefix(self):
        info = normalize_stock_code("920001")
        assert info["board"] == "BSE"
        assert info["limit_pct"] == 0.30

    def test_sh_prefixed_code(self):
        info = normalize_stock_code("sh600519")
        assert info["market"] == "A"
        assert info["board"] == "main"
        assert info["limit_pct"] == 0.10

    def test_prefixed_star_chinext_bse_and_etf(self):
        star = normalize_stock_code("sh688981")
        assert star == {"market": "A", "board": "STAR", "is_etf": False, "limit_pct": 0.20}
        chinext = normalize_stock_code("SZ300750")
        assert chinext == {"market": "A", "board": "ChiNext", "is_etf": False, "limit_pct": 0.20}
        bse = normalize_stock_code("bj920001")
        assert bse == {"market": "A", "board": "BSE", "is_etf": False, "limit_pct": 0.30}
        etf = normalize_stock_code("sh510300")
        assert etf == {"market": "A", "board": "ETF", "is_etf": True, "limit_pct": None}


class TestCalcLimitPriceEdgeCases:
    def test_unknown_direction_treated_as_down(self):
        result = calc_limit_price(10.0, 0.10, "sideways")
        assert abs(result - 9.0) < 0.01

    def test_zero_price(self):
        assert calc_limit_price(0.0, 0.10, "up") == 0.0

    def test_negative_price(self):
        assert calc_limit_price(-10.0, 0.10, "up") == -11.0

    def test_zero_ratio_keeps_price(self):
        assert calc_limit_price(10.0, 0.0, "up") == 10.0


def test_financials_annual_history_is_newest_first(monkeypatch):
    from argparse import Namespace

    import pandas as pd

    from tools import stock_data

    rows = pd.DataFrame(
        {
            "日期": ["2020-12-31", "2024-12-31", "2024-09-30", "2023-12-31"],
            "净资产收益率(%)": [1, 4, 3, 2],
            "销售毛利率(%)": [10, 40, 30, 20],
            "销售净利率(%)": [5, 20, 15, 10],
        }
    )
    monkeypatch.setattr("_stock_providers._akshare_retry", lambda *a, **k: rows)
    result = stock_data.cmd_financials(Namespace(symbol="600519", periods=3, annual=True))
    assert result["report_date"] == "2024-12-31"
    assert [r["roe"] for r in result["periods"]] == [4, 2, 1]


def test_financial_cache_persists_provider_date_objects(monkeypatch):
    from argparse import Namespace
    from datetime import date
    from unittest.mock import MagicMock

    import pandas as pd

    from tools import stock_data

    fetch = MagicMock(return_value=pd.DataFrame({"日期": [date(2025, 12, 31)], "净资产收益率(%)": [15]}))
    monkeypatch.setattr("_stock_providers._akshare_retry", fetch)
    args = Namespace(symbol="600519", periods=1, annual=False)
    stock_data.cmd_financials(Namespace(symbol="sh600519", periods=1, annual=False))
    result = stock_data.cmd_financials(args)
    assert fetch.call_count == 1
    assert fetch.call_args.kwargs["symbol"] == "600519"
    assert result["report_date"] == "2025-12-31"


def test_unavailable_stock_info_fails_without_caching(monkeypatch, capsys):
    import json
    import sys
    from unittest.mock import MagicMock

    import pytest

    from tools import stock_data

    fetch = MagicMock(side_effect=ValueError("down"))
    monkeypatch.setattr("_stock_providers._akshare_retry", fetch)
    monkeypatch.setattr(stock_data, "resolve_stock_sectors", lambda *a, **k: {"error": "down"})
    for symbol in (" 600519 ", "600519"):
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "stock_info", symbol])
        with pytest.raises(SystemExit) as exc:
            stock_data.main()
        assert exc.value.code == 1
        result = json.loads(capsys.readouterr().out)
        assert result["error"] and result["warnings"]
        assert result["symbol"] == "600519"
    assert fetch.call_count == 2


def test_hk_annual_source_failure_keeps_available_yahoo_data(monkeypatch):
    from argparse import Namespace
    from unittest.mock import MagicMock

    import pandas as pd

    from tools import stock_data

    ticker = MagicMock()
    ticker.info = {"shortName": "Tencent"}
    ticker.financials = pd.DataFrame({"2025-12-31": [100, 20]}, index=["Total Revenue", "Net Income"])
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: ticker)
    monkeypatch.setattr("_stock_providers._akshare_retry", MagicMock(side_effect=ValueError("down")))
    result = stock_data.cmd_financials(Namespace(symbol="0700.HK", periods=10, annual=True))
    assert result["name"] == "Tencent"
    assert result["periods"][0]["net_income"] == 20
    assert result["warnings"]


def test_non_a_history_derives_margins_from_available_income_rows(monkeypatch):
    from argparse import Namespace
    from unittest.mock import MagicMock

    import pandas as pd

    from tools import stock_data

    ticker = MagicMock()
    ticker.info = {"shortName": "Example"}
    ticker.financials = pd.DataFrame(
        {"2025-12-31": [100, 20, 40]}, index=["Total Revenue", "Net Income", "Gross Profit"]
    )
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: ticker)
    result = stock_data.cmd_financials(Namespace(symbol="AAPL", periods=2, annual=False))
    assert result["periods"][0]["net_profit_margin"] == 20
    assert result["periods"][0]["gross_margin"] == 40


def test_sector_constituents_cache_only_in_user_directory(monkeypatch, tmp_path):
    from argparse import Namespace

    from tools import stock_data

    monkeypatch.setattr("_stock_providers._DATA_CACHE_DIR", tmp_path / "state")
    monkeypatch.setattr(
        stock_data,
        "sector_constituents_a",
        lambda *a, **k: {"sector": "白酒", "board_type": "industry", "constituents": [{"code": "600519"}]},
    )
    stock_data.cmd_sector_constituents(Namespace(sector="白酒", board_type="industry"))
    assert not (tmp_path / "state").exists()
    assert stock_data._stock_boards_from_cache("600519") == [
        {"name": "白酒", "source": "cache", "board_type": "industry"}
    ]


def test_hk_financial_backend_uses_five_digits(monkeypatch):
    from argparse import Namespace
    from unittest.mock import MagicMock

    import pandas as pd

    from tools import stock_data

    ticker = MagicMock()
    ticker.info = {"shortName": "Tencent"}
    ticker.financials = pd.DataFrame()
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: ticker)
    calls = []

    def fetch(fn, **kwargs):
        calls.append(kwargs)
        return pd.DataFrame(
            {"REPORT_DATE": ["2025-12-31"], "ROE_AVG": [15], "GROSS_PROFIT_RATIO": [40], "NET_PROFIT_RATIO": [20]}
        )

    monkeypatch.setattr("_stock_providers._akshare_retry", fetch)
    result = stock_data.cmd_financials(Namespace(symbol="0700.HK", periods=10, annual=True))
    assert calls[0]["symbol"] == "00700"
    assert result["periods"][0]["roe"] == 15


def test_hk_annual_history_survives_yahoo_snapshot_failure(monkeypatch):
    from argparse import Namespace

    import pandas as pd

    from tools import stock_data

    class Ticker:
        @property
        def info(self):
            raise ValueError("snapshot down")

        financials = pd.DataFrame()

    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: Ticker())
    monkeypatch.setattr(
        "_stock_providers._akshare_retry",
        lambda *a, **k: pd.DataFrame({"REPORT_DATE": ["2025-12-31"], "ROE_AVG": [15]}),
    )
    result = stock_data.cmd_financials(Namespace(symbol="0700.HK", periods=10, annual=True))
    assert result["periods"][0]["roe"] == 15
    assert result["warnings"]


def test_quote_and_kline_failover_carry_provider_evidence():
    from tools.stock_data import _failover

    quote = _failover([("unavailable", lambda: None), ("fixture", lambda: {"price": 10})], "quote:AAPL", evidence=True)
    assert quote["source"] == "fixture"
    assert quote["data_as_of"] is None
    assert quote["fetched_at"].endswith("+00:00")
    bars = _failover([("yfinance", lambda: [{"date": "2024-01-02", "close": 10}])], "kline:AAPL", evidence=True)
    assert bars[0]["source"] == "yfinance"
    assert bars[0]["data_as_of"] == "2024-01-02"
    assert bars[0]["adjusted"] == "total_return"


def test_sticky_backup_failover_retains_fallback_metadata(monkeypatch):
    from tools import stock_data

    monkeypatch.setattr(
        "_stock_providers._disk_cache_get", lambda key: "ths" if key == "sticky-sector_rankings" else None
    )
    monkeypatch.setattr("_stock_providers._disk_cache_set", lambda *a, **kw: None)
    rows = stock_data._failover(
        [
            ("eastmoney", lambda: (_ for _ in ()).throw(AssertionError("primary should not run first under sticky"))),
            ("ths", lambda: [{"name": "AI", "change_pct": 2.5}]),
        ],
        label="sector_rankings:industry",
        evidence=True,
    )
    assert rows[0]["source"] == "ths"
    assert rows[0]["fallback_used"] is True
    assert "eastmoney" in rows[0]["fallback_reason"]
    assert "ths" in rows[0]["fallback_reason"]


def test_provider_timestamp_can_reveal_stale_quote_during_live_session(monkeypatch):
    from argparse import Namespace

    from tools import stock_data

    monkeypatch.setattr(
        "_stock_quotes.quote_a", lambda *args, **kwargs: {"price": 10, "data_as_of": "2000-01-01T15:00:00+08:00"}
    )
    monkeypatch.setattr("_stock_quotes._quote_stale_marker", lambda market: None)
    result = stock_data.cmd_quote(Namespace(symbol="600519"))
    assert result["stale"] is True
    assert result["as_of_basis"] == "provider"
    assert result["as_of"] == "2000-01-01T15:00:00+08:00"


def test_yahoo_quote_preserves_time_from_same_info_response(monkeypatch):
    from argparse import Namespace
    from types import SimpleNamespace

    from tools import stock_data

    calls = []

    def ticker(symbol):
        calls.append(symbol)
        return SimpleNamespace(
            info={"shortName": "Fixture", "regularMarketPrice": 100, "regularMarketTime": 1704205800}
        )

    monkeypatch.setattr("yfinance.Ticker", ticker)
    monkeypatch.setattr("_stock_quotes._quote_stale_marker", lambda market: None)
    quote = stock_data.cmd_quote(Namespace(symbol="AAPL"))
    assert quote["data_as_of"] == "2024-01-02T14:30:00+00:00"
    assert quote["as_of_basis"] == "provider"
    assert calls == ["AAPL"]


def test_hk_financials_add_dcf_inputs_from_yahoo_statements(monkeypatch):
    from argparse import Namespace
    from unittest.mock import MagicMock

    import pandas as pd

    from tools import stock_data

    period = "2025-12-31"
    ticker = MagicMock()
    ticker.info = {"shortName": "Tencent", "financialCurrency": "CNY"}
    ticker.financials = pd.DataFrame()
    ticker.income_stmt = pd.DataFrame(
        {period: [100, 30, 25, 5, 9]},
        index=["Total Revenue", "Operating Income", "Pretax Income", "Tax Provision", "Diluted Average Shares"],
    )
    ticker.cashflow = pd.DataFrame(
        {period: [40, -12, 7]}, index=["Operating Cash Flow", "Capital Expenditure", "Depreciation And Amortization"]
    )
    ticker.balance_sheet = pd.DataFrame(
        {period: [20, 58, 10, 40, 8, 3, 8]},
        index=[
            "Cash And Cash Equivalents",
            "Total Debt",
            "Current Debt",
            "Long Term Debt",
            "Capital Lease Obligations",
            "Minority Interest",
            "Ordinary Shares Number",
        ],
    )
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: ticker)
    monkeypatch.setattr("_stock_providers._akshare_retry", MagicMock(side_effect=ValueError("down")))
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    result = stock_data.cmd_financials(Namespace(symbol="0700.HK", periods=1, annual=True, include_dcf_inputs=True))
    row = result["dcf_inputs"]["periods"][0]
    assert result["dcf_inputs"]["source"] == "yfinance"
    assert row["currency"] == "CNY"
    assert row["capital_expenditure"] == 12
    assert row["effective_tax_rate"] == 0.2
    assert row["minority_interest"] == 3
    assert row["total_debt"] == 50
    assert row["lease_liabilities"] == 8
    assert row["missing_fields"] == []


def test_us_dcf_inputs_fall_back_to_yahoo_when_sec_unavailable(monkeypatch):
    from argparse import Namespace
    from unittest.mock import MagicMock

    import pandas as pd
    import sec_edgar

    from tools import stock_data

    ticker = MagicMock()
    ticker.info = {"shortName": "Example", "financialCurrency": "USD"}
    ticker.financials = pd.DataFrame()
    ticker.income_stmt = pd.DataFrame({"2025-12-31": [100]}, index=["Total Revenue"])
    ticker.cashflow = pd.DataFrame()
    ticker.balance_sheet = pd.DataFrame()
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: ticker)
    monkeypatch.setattr(sec_edgar, "dcf_inputs", MagicMock(side_effect=ValueError("SEC down")))
    result = stock_data.cmd_financials(Namespace(symbol="AAPL", periods=1, annual=False, include_dcf_inputs=True))
    assert result["dcf_inputs"]["source"] == "yfinance"
    assert result["dcf_inputs"]["periods"][0]["revenue"] == 100
    assert any("SEC" in warning for warning in result["dcf_inputs"]["warnings"])


def _yahoo_dcf_ticker(currency="CNY"):
    from unittest.mock import MagicMock

    import pandas as pd

    ticker = MagicMock()
    ticker.info = {"shortName": "Example", "financialCurrency": currency}
    ticker.income_stmt = pd.DataFrame({"2025-12-31": [999, 30]}, index=["Total Revenue", "Operating Income"])
    ticker.cashflow = pd.DataFrame({"2025-12-31": [-12]}, index=["Capital Expenditure"])
    ticker.balance_sheet = pd.DataFrame()
    return ticker


def test_hk_dcf_inputs_prefer_lixinger_and_fill_nulls_from_yahoo(monkeypatch):
    import lixinger

    from tools import stock_data

    primary = {
        "source": "lixinger",
        "periods": [
            {"period_end": "2025-12-31", "currency": "CNY", "revenue": 100, "pretax_income": 25, "income_tax": 5}
        ],
        "warnings": [],
    }
    monkeypatch.setenv("LIXINGER_TOKEN", "test")
    calls = []
    monkeypatch.setattr(lixinger, "dcf_inputs", lambda market, code, periods: calls.append((market, code)) or primary)
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: _yahoo_dcf_ticker())
    result = stock_data._dcf_inputs(" 000700.hk ", 1)
    assert calls == [("hk", "00700")]
    row = result["periods"][0]
    assert result["source"] == "lixinger"
    assert row["revenue"] == 100
    assert row["operating_income"] == 30
    assert row["capital_expenditure"] == 12
    assert row["effective_tax_rate"] == 0.2
    assert row["field_sources"]["revenue"] == "lixinger"
    assert row["field_sources"]["operating_income"] == "yfinance"
    assert "cash" in row["missing_fields"]
    assert row["lease_liabilities"] is None and "lease_liabilities" in row["missing_fields"]


def test_dcf_inputs_do_not_fill_from_other_currency(monkeypatch):
    import sec_edgar

    from tools import stock_data

    primary = {
        "source": "sec_companyfacts",
        "periods": [{"period_end": "2025-12-28", "currency": "USD"}],
        "warnings": [],
    }
    monkeypatch.setattr(sec_edgar, "dcf_inputs", lambda symbol, periods: primary)
    monkeypatch.setattr("yfinance.Ticker", lambda *a, **k: _yahoo_dcf_ticker("EUR"))
    row = stock_data._dcf_inputs("AAPL", 1)["periods"][0]
    assert row["operating_income"] is None
    assert row["field_sources"] == {}


def test_lixinger_hk_dcf_inputs_sum_debt_and_keep_leases_separate(monkeypatch):
    import lixinger

    def metric(value):
        return {"t": value}

    rows = [
        {"date": "2025-06-30T00:00:00+08:00", "reportType": "interim_report", "stockCode": "00700"},
        {
            "date": "2025-12-31T00:00:00+08:00",
            "reportType": "annual_report",
            "stockCode": "00700",
            "currency": "CNY",
            "q": {
                "ps": {"toi": metric(100), "tp": metric(25), "ite": metric(5)},
                "bs": {"stl": metric(10), "ltl": metric(40), "bp": metric(5), "stll": metric(2), "ltll": metric(6)},
            },
        },
    ]
    monkeypatch.setattr(lixinger, "company_data", lambda market, code, dataset, metrics: rows)
    result = lixinger.dcf_inputs("hk", "00700", 2)
    assert result["periods"] == [
        {
            "period_end": "2025-12-31",
            "currency": "CNY",
            "revenue": 100,
            "pretax_income": 25,
            "income_tax": 5,
            "operating_cash_flow": None,
            "cash": None,
            "total_debt": 55,
            "lease_liabilities": 8,
            "minority_interest": None,
            "shares_outstanding": None,
        }
    ]


def test_us_sector_rankings_use_etf_proxies(monkeypatch):
    from argparse import Namespace

    import pandas as pd

    from tools import stock_data

    index = pd.to_datetime(["2026-11-12", "2026-11-13"])
    closes = pd.DataFrame({"XLK": [100, 98], "XLE": [50, 51]}, index=index)
    monkeypatch.setattr("yfinance.download", lambda *a, **k: {"Close": closes})
    result = stock_data.cmd_sector_rankings(Namespace(top=5, direction="top", board_type="industry", market="US"))
    assert [(row["etf"], row["change_pct"]) for row in result] == [("XLE", 2.0), ("XLK", -2.0)]
    assert result[0]["proxy"] == "SPDR Select Sector ETF"
    concept = stock_data.cmd_sector_rankings(Namespace(top=5, direction="top", board_type="concept", market="US"))
    assert "error" in concept


def test_quotes_batch_keeps_input_order_and_isolates_failures(monkeypatch):
    from argparse import Namespace

    from tools import stock_data

    def quote(args):
        if args.symbol == "BAD":
            raise RuntimeError("provider down")
        return {"symbol": args.symbol, "price": 1}

    monkeypatch.setattr(stock_data, "cmd_quote", quote)
    result = stock_data.cmd_quotes(Namespace(symbols="AAPL, BAD,sh600519,000001,"))
    assert [row.get("symbol") for row in result] == ["AAPL", None, "sh600519", "000001"]
    assert result[1] == {"error": "provider down"}


def test_quotes_batch_prefetches_a_shares_in_one_tencent_http_call(monkeypatch):
    from argparse import Namespace

    from tools import stock_data

    def fake_payload(code, name, price):
        fields = [""] * 50
        fields[1] = name
        fields[2] = code[2:]
        fields[3] = str(price)
        fields[4] = str(price)
        fields[5] = str(price)
        fields[6] = "1000"
        fields[30] = "20260918150000"
        fields[31] = "0.0"
        fields[32] = "0.0"
        fields[33] = str(price)
        fields[34] = str(price)
        fields[37] = "100"
        fields[39] = "20.0"
        fields[45] = "1000"
        fields[46] = "5.0"
        return f'v_{code}="' + "~".join(fields) + '";'

    http_calls = []

    def fake_raw(codes):
        http_calls.append(codes)
        body = (
            fake_payload("sh600519", "贵州茅台", 1500.0)
            + "\n"
            + fake_payload("sz000001", "平安银行", 11.5)
            + "\n"
            + fake_payload("sh000001", "上证指数", 3200.0)
        )
        return body.encode("gbk")

    monkeypatch.setattr("_stock_providers._tencent_raw", fake_raw)
    monkeypatch.setattr("_stock_quotes._quote_stale_marker", lambda market: None)
    monkeypatch.setattr(
        "trading_calendar.market_phase",
        lambda market: {"market": market, "date": "2026-09-18", "timezone": "Asia/Shanghai", "phase": "afternoon"},
    )

    rows = stock_data.cmd_quotes(Namespace(symbols="600519,000001,sh000001", watchlist=True))
    assert [r["symbol"] for r in rows] == ["600519", "000001", "sh000001"]
    assert [r["price"] for r in rows] == [1500.0, 11.5, 3200.0]
    assert http_calls == ["sh600519,sz000001,sh000001"]


def test_fundamental_context_sections_skips_unrequested_sources(monkeypatch):
    from argparse import Namespace

    import pandas as pd

    from tools import stock_data

    quote_calls = []
    div_calls = []
    monkeypatch.setattr(stock_data, "quote_a", lambda sym: quote_calls.append(sym) or {"pe": 10})
    monkeypatch.setattr(
        stock_data,
        "_financials_a_frame",
        lambda sym: pd.DataFrame(
            [
                {
                    "日期": "2026-06-30",
                    "净资产收益率(%)": 20.5,
                    "销售毛利率(%)": 90.0,
                    "销售净利率(%)": 50.0,
                    "主营业务收入增长率(%)": 12.0,
                    "净利润增长率(%)": 15.0,
                },
                {"日期": "2025-12-31"},
            ]
        ),
    )
    monkeypatch.setattr("akshare.stock_history_dividend_detail", lambda **kw: div_calls.append(kw))

    result = stock_data.cmd_fundamental_context(Namespace(symbol="600519", sections="profitability,growth"))
    assert result["profitability"]["roe"] == 20.5
    assert result["growth"]["revenue_yoy"] == 12.0
    assert "valuation" not in result
    assert "dividends" not in result
    assert quote_calls == []
    assert div_calls == []


def test_sector_rankings_caches_for_short_ttl(monkeypatch):
    from argparse import Namespace

    from tools import stock_data

    fetches = []

    def fake_em(board_type):
        fetches.append(board_type)
        return [{"name": "半导体", "change_pct": 3.5}, {"name": "白酒", "change_pct": -1.2}]

    monkeypatch.setattr("_stock_providers._disk_cache_get", lambda key: None)
    monkeypatch.setattr("_stock_providers._disk_cache_set", lambda key, data: None)
    monkeypatch.setattr(stock_data, "_sector_rankings_em", fake_em)
    monkeypatch.setattr(
        stock_data, "_sector_rankings_ths", lambda: (_ for _ in ()).throw(AssertionError("unexpected ths"))
    )
    monkeypatch.setattr(
        stock_data, "_sector_rankings_efinance", lambda: (_ for _ in ()).throw(AssertionError("unexpected efinance"))
    )
    first = stock_data.cmd_sector_rankings(Namespace(top=1, direction="both", board_type="industry", market="A"))
    second = stock_data.cmd_sector_rankings(Namespace(top=2, direction="top", board_type="industry", market="A"))
    assert first["top"][0]["name"] == "半导体"
    assert first["bottom"][0]["name"] == "白酒"
    assert [r["name"] for r in second] == ["半导体", "白酒"]
    assert fetches == ["industry"]


def test_klines_batch_passes_count_and_keeps_errors_per_row(monkeypatch):
    from argparse import Namespace

    from tools import stock_data

    seen = []

    def kline(args):
        seen.append((args.symbol, args.period, args.count))
        return {"error": "no data"} if args.symbol == "BAD" else [{"close": 1}]

    monkeypatch.setattr(stock_data, "cmd_kline", kline)
    result = stock_data.cmd_klines(Namespace(symbols="sh000001,BAD", count=30))
    assert result == [[{"close": 1}], {"error": "no data"}]
    assert sorted(seen) == [("BAD", "daily", 30), ("sh000001", "daily", 30)]


def test_baostock_sessions_do_not_overlap_across_threads(monkeypatch):
    import contextlib
    import sys
    import threading
    import time
    import types

    from tools import stock_data

    active, overlaps = [], []

    class Result:
        error_code, fields = "0", ["date", "close"]

        def next(self):
            return False

    def login():
        overlaps.append(bool(active))
        active.append(1)
        time.sleep(0.05)

    def logout():
        active.pop()

    fake = types.SimpleNamespace(login=login, logout=logout, query_history_k_data_plus=lambda *a, **k: Result())
    monkeypatch.setitem(sys.modules, "baostock", fake)

    def fetch():
        with contextlib.suppress(ValueError):  # the fake session returns no rows
            stock_data._kline_baostock("600519", "daily", 5)

    threads = [threading.Thread(target=fetch) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert overlaps == [False, False, False]


def test_quotes_batch_rejects_oversized_input():
    from argparse import Namespace

    from tools import stock_data

    assert "error" in stock_data.cmd_quotes(Namespace(symbols=",".join(f"S{i}" for i in range(41))))
    assert "error" in stock_data.cmd_quotes(Namespace(symbols=" , "))


def test_quotes_batch_times_out_only_the_slow_row(monkeypatch):
    import time
    from argparse import Namespace

    from tools import stock_data

    def quote(args):
        if args.symbol == "SLOW":
            time.sleep(1)
        return {"symbol": args.symbol, "price": 1}

    monkeypatch.setattr(stock_data, "cmd_quote", quote)
    monkeypatch.setattr(stock_data, "QUOTES_DEADLINE", 0.2)
    started = time.monotonic()
    result = stock_data.cmd_quotes(Namespace(symbols="AAPL,SLOW,MSFT"))
    assert time.monotonic() - started < 0.9
    assert result == [{"symbol": "AAPL", "price": 1}, {"error": "quote timed out"}, {"symbol": "MSFT", "price": 1}]


def test_quotes_cli_exits_cleanly_while_a_timed_out_thread_still_writes_stderr():
    import json
    import subprocess
    import sys
    from pathlib import Path

    script = """
import sys, time
from tools import stock_data

def quote(args):
    if args.symbol == "SLOW":
        while True:
            sys.stderr.write("provider noise\\\\n")
    return {"symbol": args.symbol, "price": 1}

stock_data.cmd_quote = quote
stock_data.QUOTES_DEADLINE = 0.2
sys.argv = ["stock_data.py", "quotes", "AAPL,SLOW"]
stock_data.main()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr[-300:]
    assert json.loads(result.stdout) == [{"symbol": "AAPL", "price": 1}, {"error": "quote timed out"}]


def test_quotes_prefetch_shares_single_absolute_deadline_with_batch(monkeypatch):
    import threading
    import time
    from argparse import Namespace

    from tools import stock_data

    release = threading.Event()
    aapl_elapsed: list[float] = []
    monkeypatch.setattr(stock_data, "QUOTES_DEADLINE", 0.80)
    monkeypatch.setattr(stock_data, "QUOTES_PREFETCH_DEADLINE", 0.15)
    started = 0.0

    def slow_prefetch(codes):
        release.wait(2.0)
        return {}

    def fake_quote_yf(symbol, **_kwargs):
        aapl_elapsed.append(time.monotonic() - started)
        return {"symbol": symbol, "price": 200.0}

    def fake_tencent_raw(code):
        # Empty timestamp keeps the test offline without invoking market_phase("CN") / calendar fetches.
        return f'v_{code}="1~Stock~{code[2:]}~10.00~9.90~9.95~100~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~~0.10~1.01~10.10~9.80~10/100/1000~100~1000~1.0~15.0~~10.10~9.80~3.0~100~100~2.0~11~9~1.0";'.encode(
            "gbk"
        )

    monkeypatch.setattr("_stock_providers._tencent_batch_fields", slow_prefetch)
    monkeypatch.setattr("_stock_providers._tencent_raw", fake_tencent_raw)
    monkeypatch.setattr("_stock_quotes.quote_yf", fake_quote_yf)
    monkeypatch.setattr("_stock_quotes._quote_stale_marker", lambda market, *a, **kw: None)
    # 8 A-share symbols precede AAPL (matching the 8-worker semaphore) so holding slots while waiting
    # on prefetch would otherwise starve AAPL until QUOTES_PREFETCH_DEADLINE expires.
    eight_cn = ["600519", "600036", "601318", "600900", "000001", "000858", "300750", "002594"]
    started = time.monotonic()
    try:
        out = stock_data.cmd_quotes(Namespace(symbols=",".join([*eight_cn, "AAPL"])))
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert aapl_elapsed and aapl_elapsed[0] < 0.10, "non-A row must not queue behind A-share prefetch waits"
    assert elapsed < 0.65
    assert [r["symbol"] for r in out] == [*eight_cn, "AAPL"]
    assert all("price" in r for r in out)


def test_consensus_a_annual_net_income_survives_yahoo_failure(monkeypatch):
    import sys
    from types import SimpleNamespace

    import pandas as pd

    from tools import stock_data

    monkeypatch.delenv("RQDATAC_CONF", raising=False)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    def forecast(symbol, indicator):
        assert symbol == "600519"
        return pd.DataFrame([{"年度": "2027", "预测机构数": 8, "均值": 1.5 if indicator == "预测年报每股收益" else 3}])

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_profit_forecast_ths=forecast))
    monkeypatch.setitem(sys.modules, "yfinance", None)
    monkeypatch.setattr("_stock_financials.financials_a", lambda *args: {"symbol": "600519"})
    data = stock_data.cmd_financials(SimpleNamespace(symbol="600519", include_consensus=True))["consensus"]
    assert [(r["metric"], r["mean"]) for r in data["estimates"]] == [("eps", 1.5), ("net_income", 300000000)]
    assert all(r["period"] == "FY2027" and r["currency"] == "CNY" and r["source"] == "ths" for r in data["estimates"])
    assert data["warnings"]


def test_consensus_fiscal_fallback_and_history_isolation(monkeypatch):
    from types import SimpleNamespace

    import _consensus

    from tools import stock_data

    monkeypatch.setenv("FISCAL_API_KEY", "private-key")
    monkeypatch.setattr("_stock_financials.financials_yf", lambda *args: {"error": "Financial data unavailable"})
    monkeypatch.setattr(_consensus, "_yahoo", lambda *args: [{"source": "yfinance"}])

    def fail(*args, **kwargs):
        raise ValueError("private-key")

    monkeypatch.setattr(_consensus, "http_get", fail)
    args = SimpleNamespace(symbol="AAPL", include_consensus=True)
    result = stock_data.cmd_financials(args)
    assert result["financials_error"] and "error" not in result
    assert result["consensus"]["estimates"] == [{"source": "yfinance"}]
    assert "private-key" not in str(result)
    args.consensus_as_of = "2025-01-01"
    result = stock_data.cmd_financials(args)
    assert result["error"] and result["consensus"]["error"] and not result["consensus"]["estimates"]


def test_consensus_withdrawn_estimate_does_not_revive_old_mean(monkeypatch):
    from types import SimpleNamespace

    import _consensus

    from tools import stock_data

    monkeypatch.setenv("FISCAL_API_KEY", "fixture")
    monkeypatch.setattr("_stock_financials.financials_yf", lambda *args: {"symbol": "AAPL"})
    payload = {
        "companyKey": "NASDAQ_AAPL",
        "currency": "USD",
        "history": [
            dict(periodId="FY2025", metricId="analyst_eps", asOf=day, mean=v, numEstimates=n)
            for day, v, n in [("2025-01-02", None, 0), ("2025-01-01", 3, 5)]
        ],
    }
    monkeypatch.setattr(
        _consensus, "http_get", lambda *a, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
    )
    result = stock_data.cmd_financials(SimpleNamespace(symbol="AAPL", consensus_as_of="2025-01-03"))
    assert result["consensus"]["error"] and not result["consensus"]["estimates"]


def test_rq_consensus_filters_future_ingestion_and_uses_report_year(monkeypatch):
    import sys
    from types import SimpleNamespace

    import pandas as pd

    from tools import stock_data

    def get_comp_indicators(code, start_date, end_date, fields, report_range):
        assert code == "600519.XSHG" and end_date == "2025-02-10" and report_range == 3
        assert "comp_con_eps_t1" in fields
        return pd.DataFrame(
            [
                dict(
                    order_book_id=code,
                    date=pd.Timestamp(day),
                    rice_create_tm=ts,
                    create_tm=pd.NaT,
                    report_year_t="2023",
                    comp_con_eps_t1=eps,
                    comp_con_net_profit_t2=500,
                    comp_con_operating_revenue_t3=800,
                )
                for day, ts, eps in [
                    ("2025-02-11", "2025-02-11", 99),
                    ("2025-02-10", "2025-02-12", 98),
                    ("2025-02-08", "2025-02-10T18:00:00+00:00", 97),
                    ("2025-02-07", "2025-02-07", 3),
                ]
            ]
        ).set_index(["order_book_id", "date"])

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setenv("RQDATAC_CONF", "fixture")
    monkeypatch.setitem(
        sys.modules,
        "rqdatac",
        SimpleNamespace(init=lambda **kw: None, consensus=SimpleNamespace(get_comp_indicators=get_comp_indicators)),
    )
    monkeypatch.setattr("_stock_financials.financials_a", lambda *args: {"symbol": "600519"})
    result = stock_data.cmd_financials(SimpleNamespace(symbol="600519", consensus_as_of="2025-02-10"))["consensus"]
    assert {r["period"]: r["mean"] for r in result["estimates"]} == {"FY2024": 3, "FY2025": 500, "FY2026": 800}
    assert all(r["source"] == "rqdata" and r["as_of"] == "2025-02-07" for r in result["estimates"])

    # A newer snapshot with withdrawn fields must not revive an older forecast.
    table = get_comp_indicators("600519.XSHG", None, "2025-02-10", ["comp_con_eps_t1"], 3)
    latest = ("600519.XSHG", pd.Timestamp("2025-02-10"))
    table.loc[latest, "rice_create_tm"] = "2025-02-10"
    for col in ("report_year_t", "comp_con_eps_t1", "comp_con_net_profit_t2", "comp_con_operating_revenue_t3"):
        table.loc[latest, col] = None
    monkeypatch.setattr(sys.modules["rqdatac"].consensus, "get_comp_indicators", lambda *a, **kw: table)
    withdrawn = stock_data.cmd_financials(SimpleNamespace(symbol="600519", consensus_as_of="2025-02-10"))["consensus"]
    assert withdrawn["error"] and not withdrawn["estimates"]


def test_consensus_current_a_sources_remain_distinct(monkeypatch):
    from types import SimpleNamespace

    import _consensus

    from tools import stock_data

    monkeypatch.setenv("TUSHARE_TOKEN", "fixture")
    monkeypatch.setenv("RQDATAC_CONF", "fixture")
    monkeypatch.setattr("_stock_financials.financials_a", lambda *a: {"symbol": "600519"})
    monkeypatch.setattr(_consensus, "_rqdata", lambda symbol, end: [{"source": "rqdata"}])
    monkeypatch.setattr(_consensus, "_yahoo", lambda *a: [{"source": "yfinance"}])
    monkeypatch.setattr(_consensus, "_ths", lambda *a: [{"source": "ths"}])
    monkeypatch.setattr("_stock_providers._tushare", lambda *a: (_ for _ in ()).throw(ValueError("fixture-secret")))
    result = stock_data.cmd_financials(SimpleNamespace(symbol="600519", include_consensus=True))["consensus"]
    assert [r["source"] for r in result["estimates"]] == ["rqdata", "yfinance", "ths"]
    assert result["warnings"] and "fixture-secret" not in str(result) and "attribution" not in result


def test_financials_cli_logs_no_provider_response_and_reports_empty_estimates(tmp_path, monkeypatch):
    import json
    import subprocess
    import sys
    from pathlib import Path

    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STOCK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("FISCAL_API_KEY", raising=False)
    (tmp_path / "yfinance.py").write_text("""
import logging
import pandas as pd
class Ticker:
    def __init__(self, symbol):
        self.info = {} if symbol == "FAIL" else {"shortName": "Stock"}
    @property
    def earnings_estimate(self):
        logging.getLogger("yfinance").error("PRIVATE_RESPONSE")
        return pd.DataFrame()
    revenue_estimate = pd.DataFrame()
    eps_trend = pd.DataFrame()
""")
    for symbol, flags, expected in [
        ("AAPL", ["--include-consensus"], 0),
        ("FAIL", ["--include-consensus"], 1),
        ("AAPL", ["--consensus-as-of", "not-a-date"], 1),
    ]:
        run = subprocess.run(
            [sys.executable, Path(__file__).parents[1] / "tools/stock_data.py", "financials", symbol, *flags],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert run.returncode == expected
        result = json.loads(run.stdout)
        assert ("error" in result) == bool(expected)
        assert "PRIVATE_RESPONSE" not in run.stdout + run.stderr
        if "--include-consensus" in flags:
            assert result["consensus"]["error"]
            assert "yfinance eps unavailable" in result["consensus"]["warnings"]


def test_quotes_in_worker_retires_only_on_timeout(monkeypatch):
    import json
    import sys
    import threading
    import time

    import stock_data as sd

    import tools._worker as worker

    monkeypatch.setitem(sys.modules, "_worker", worker)
    monkeypatch.setattr(worker, "_MODULES", {"stock_data.py": sd})
    monkeypatch.setattr(sd, "QUOTES_DEADLINE", 0.05)

    # Normal batch: no timeout -> retire=False, no os._exit
    monkeypatch.setattr(sd, "cmd_quote", lambda args: {"symbol": args.symbol, "price": 10.0})
    ok = worker._execute("stock_data.py", ["quotes", "600519"])
    assert ok["returncode"] == 0
    assert ok["retire"] is False
    assert json.loads(ok["stdout"]) == [{"symbol": "600519", "price": 10.0}]

    # Timed-out batch: thread outlives deadline -> retire=True, no os._exit
    gate = threading.Event()
    try:

        def slow_quote(args):
            gate.wait(2.0)
            return {"symbol": args.symbol, "price": 10.0}

        monkeypatch.setattr(sd, "cmd_quote", slow_quote)
        timed = worker._execute("stock_data.py", ["quotes", "600519"])
        assert timed["returncode"] == 0
        assert timed["retire"] is True
        assert json.loads(timed["stdout"]) == [{"error": "quote timed out"}]
    finally:
        gate.set()
        time.sleep(0.01)

    # Hanging Tencent prefetch thread also triggers retire=True even if batch rows finish
    prefetch_gate = threading.Event()
    try:

        def slow_prefetch(codes):
            prefetch_gate.wait(2.0)
            return {}

        monkeypatch.setattr(sd, "QUOTES_DEADLINE", 5.0)
        monkeypatch.setattr(sd, "QUOTES_PREFETCH_DEADLINE", 0.02)
        monkeypatch.setattr("_stock_providers._tencent_batch_fields", slow_prefetch)
        monkeypatch.setattr(sd, "cmd_quote", sd._DEFAULT_CMD_QUOTE)
        monkeypatch.setattr("_stock_quotes._quote_tencent", sd._DEFAULT_QUOTE_TENCENT)
        monkeypatch.setattr(sd, "_batch", lambda *a, **kw: [{"symbol": "600519", "price": 10.0}])
        hanging = worker._execute("stock_data.py", ["quotes", "600519,000001"])
        assert hanging["returncode"] == 0
        assert hanging["retire"] is True
    finally:
        prefetch_gate.set()
        time.sleep(0.01)
