"""Tests for failover logic in tools/stock_data.py."""

import json
import subprocess
import sys
import time
from argparse import Namespace
from datetime import date, datetime
from unittest.mock import MagicMock, patch

import pytest

from tools.stock_data import (
    _RESOLVE_DOWN_TTL,
    _capital_flow_efinance,
    _cn_code,
    _constituents_em,
    _constituents_sina,
    _DataMiss,
    _disk_cache_get,
    _disk_cache_set,
    _failover,
    _fuzzy_match_sector,
    _kline_akshare,
    _kline_alphavantage,
    _kline_baostock,
    _kline_finnhub,
    _kline_longbridge,
    _kline_sina,
    _kline_tencent,
    _kline_tushare,
    _kline_yfinance,
    _news_search_intel_fallback,
    _quote_alphavantage,
    _quote_eastmoney,
    _quote_finnhub,
    _quote_longbridge,
    _quote_sina,
    _quote_tencent,
    _quote_tushare,
    _quote_yfinance,
    _resolve_leg_down,
    _sector_rankings_efinance,
    _snapshot_clist,
    _snapshot_tencent,
    _snapshot_xuangu,
    _stock_boards_cninfo,
    _stock_boards_efinance,
    _stock_boards_em,
    _stock_boards_from_cache,
    _stock_boards_xueqiu,
    _stock_sectors_hk,
    _to_baostock_code,
    _xq_symbol,
    _yf_hk_symbol,
    cmd_capital_flow,
    cmd_kline,
    cmd_market_indices,
    cmd_market_stats,
    cmd_news,
    cmd_quote,
    cmd_sector_constituents,
    cmd_sector_rankings,
    cmd_stock_info,
    financials_yf,
    kline_a,
    kline_yf,
    quote_a,
    quote_yf,
    resolve_stock_sectors,
    sector_constituents_a,
)


@pytest.mark.parametrize(
    "period,key",
    [
        ("daily", "Time Series (Daily)"),
        ("weekly", "Weekly Adjusted Time Series"),
        ("monthly", "Monthly Adjusted Time Series"),
    ],
)
def test_alphavantage_prices_use_adjusted_close(monkeypatch, period, key):
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "test-key")
    before = {
        "1. open": "400",
        "2. high": "440",
        "3. low": "360",
        "4. close": "400",
        "5. adjusted close": "100",
        "6. volume": "1000",
    }
    after = {**before, "1. open": "100", "2. high": "110", "3. low": "90", "4. close": "100"}
    monkeypatch.setattr(
        "requests.get", lambda *a, **kw: MagicMock(json=lambda: {key: {"2026-01-01": before, "2026-01-02": after}})
    )
    rows = _kline_alphavantage("AAPL", period, 2)
    assert [(r["open"], r["high"], r["low"], r["close"]) for r in rows] == [(100, 110, 90, 100)] * 2


def test_baostock_volume_uses_a_share_lots(monkeypatch):
    result = MagicMock(error_code="0", fields=["date", "open", "high", "low", "close", "volume", "amount", "pctChg"])
    result.next.side_effect = [True, False]
    result.get_row_data.return_value = ["2026-01-01", "10", "11", "9", "10", "10000", "100000", "0"]
    monkeypatch.setattr("baostock.login", lambda: None)
    monkeypatch.setattr("baostock.logout", lambda: None)
    monkeypatch.setattr("baostock.query_history_k_data_plus", lambda *a, **kw: result)
    assert _kline_baostock("600519", "daily", 1)[0]["volume"] == 100


def test_alphavantage_large_window_requests_full_history(monkeypatch):
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "test-key")
    requested = []

    def fetch(*args, **kwargs):
        requested.append(kwargs["params"])
        return MagicMock(
            json=lambda: {
                "Time Series (Daily)": {
                    "2026-01-01": {
                        "1. open": "10",
                        "2. high": "11",
                        "3. low": "9",
                        "4. close": "10",
                        "5. adjusted close": "10",
                    }
                }
            }
        )

    monkeypatch.setattr("requests.get", fetch)
    _kline_alphavantage("AAPL", "daily", 250)
    assert requested[0]["outputsize"] == "full"


@pytest.fixture(autouse=True)
def _sticky_isolation(tmp_path, monkeypatch):
    """Sticky provider ordering persists via the sector disk cache in tempdir — isolate
    it per test so call-order assertions never depend on a real cache file left behind
    by earlier CLI runs."""
    monkeypatch.setattr("_stock_providers._DATA_CACHE_DIR", tmp_path)


class TestFailover:
    def test_first_source_succeeds(self):
        result = _failover([("src1", lambda: {"data": 1}), ("src2", lambda: {"data": 2})], label="test")
        assert result == {"data": 1}

    def test_first_fails_second_succeeds(self):
        def fail():
            raise ValueError("source1 down")

        result = _failover([("src1", fail), ("src2", lambda: {"data": 2})], label="test")
        assert result == {"data": 2}

    def test_all_fail_raises_aggregated_error(self):
        def fail1():
            raise ValueError("error1")

        def fail2():
            raise RuntimeError("error2")

        with pytest.raises(RuntimeError) as exc_info:
            _failover([("src1", fail1), ("src2", fail2)], label="quote:600519")
        msg = str(exc_info.value)
        assert msg.startswith("quote:600519: ")
        assert "src1: ValueError: error1" in msg and "src2: RuntimeError: error2" in msg

    def test_falsy_result_skipped(self):
        result = _failover([("src1", lambda: None), ("src2", lambda: [1, 2, 3])], label="test")
        assert result == [1, 2, 3]

    def test_empty_list_skipped(self):
        result = _failover([("src1", lambda: []), ("src2", lambda: [1])], label="test")
        assert result == [1]

    def test_all_return_none_no_exception(self):
        result = _failover([("src1", lambda: None), ("src2", lambda: None)], label="test")
        assert result is None


@pytest.fixture
def mock_yfinance():
    """Inject a mock yfinance module if not installed."""
    mock_yf = MagicMock()
    with patch.dict(sys.modules, {"yfinance": mock_yf}):
        yield mock_yf


@pytest.fixture
def mock_finnhub():
    """Inject a mock finnhub module if not installed."""
    mock_fh = MagicMock()
    with patch.dict(sys.modules, {"finnhub": mock_fh}):
        yield mock_fh


def test_missing_yahoo_index_prices_are_unavailable(mock_yfinance):
    mock_yfinance.Ticker.return_value.info = {"regularMarketPrice": None}
    rows = cmd_market_indices(Namespace(region="us"))
    assert rows and all(row.get("note") == "data unavailable" for row in rows)


def test_non_cn_indices_fetch_in_parallel_and_keep_symbol_order(mock_yfinance):
    active = 0
    max_active = 0

    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        @property
        def info(self):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            time.sleep(0.03)
            active -= 1
            return {
                "regularMarketPrice": 101,
                "regularMarketChange": 1,
                "regularMarketChangePercent": 1,
                "regularMarketVolume": 1000,
                "regularMarketDayHigh": 102,
                "regularMarketDayLow": 99,
                "regularMarketOpen": 100,
                "regularMarketPreviousClose": 100,
            }

    mock_yfinance.Ticker.side_effect = FakeTicker
    result = cmd_market_indices(Namespace(region="us"))

    assert max_active > 1
    assert [row["code"] for row in result] == ["^DJI", "^IXIC", "^GSPC", "^RUT"]
    assert result[0]["price"] == 101
    assert result[0]["change_pct"] == 1


def _hstech_tencent_quote():
    fields = ["0"] * 50
    fields[1], fields[3], fields[4], fields[5] = "恒生科技指数", "3838.330", "3931.930", "3918.210"
    fields[30], fields[31], fields[32], fields[33], fields[34] = (
        "2026/11/13 13:26:58",
        "-93.600",
        "-2.38",
        "3938.390",
        "3838.030",
    )
    return MagicMock(content=('v_r_hkHSTECH="' + "~".join(fields) + '";').encode("gbk"))


def test_hk_indices_read_hang_seng_tech_from_tencent(mock_yfinance):
    mock_yfinance.Ticker.return_value.info = {"regularMarketPrice": 23786.48, "regularMarketChangePercent": -0.93}
    with patch("requests.get", return_value=_hstech_tencent_quote()) as get:
        result = cmd_market_indices(Namespace(region="hk"))

    assert [row["code"] for row in result] == ["^HSI", "^HSCE", "^HSTECH"]
    assert "^HSTECH" not in [c.args[0] for c in mock_yfinance.Ticker.call_args_list]
    assert get.call_args.args[0] == "https://qt.gtimg.cn/q=r_hkHSTECH"
    tech = result[2]
    assert (tech["price"], tech["change"], tech["change_pct"], tech["prev_close"]) == (3838.33, -93.6, -2.38, 3931.93)
    assert (tech["high"], tech["low"], tech["open"], tech["source"]) == (3938.39, 3838.03, 3918.21, "tencent")
    assert tech["data_as_of"] == "2026-11-13T13:26:58+08:00"


@pytest.mark.parametrize("symbol", ["^HSTECH", " ^HSTECH "])
def test_hang_seng_tech_quote_uses_tencent(mock_yfinance, symbol):
    with (
        patch("requests.get", return_value=_hstech_tencent_quote()) as get,
        patch("_stock_quotes._quote_stale_marker", return_value=None) as marker,
    ):
        result = cmd_quote(Namespace(symbol=symbol))

    mock_yfinance.Ticker.assert_not_called()
    marker.assert_called_once_with("HK")
    assert get.call_args.args[0] == "https://qt.gtimg.cn/q=r_hkHSTECH"
    assert (result["symbol"], result["price"], result["change_pct"], result["source"]) == (
        "^HSTECH",
        3838.33,
        -2.38,
        "tencent",
    )


@pytest.mark.parametrize("symbol", ["^HSTECH", " ^HSTECH "])
def test_hang_seng_tech_kline_uses_tencent_raw_points(mock_yfinance, symbol):
    rows = [
        ["2026-11-12", "3950", "3931.93", "3960", "3900", "100"],
        ["2026-11-13", "3918.21", "3838.33", "3938.39", "3838.03", "90"],
    ]
    body = {"code": 0, "data": {"hkHSTECH": {"day": rows}}}
    with patch("requests.get", return_value=MagicMock(json=lambda: body)) as get:
        result = cmd_kline(Namespace(symbol=symbol, period="daily", count=2))

    mock_yfinance.Ticker.assert_not_called()
    assert get.call_args.kwargs["params"]["param"].startswith("hkHSTECH,day,")
    assert [(row["date"], row["close"], row["source"]) for row in result] == [
        ("2026-11-12", 3931.93, "tencent"),
        ("2026-11-13", 3838.33, "tencent"),
    ]


class TestKlineYfinance:
    def test_returns_data(self, mock_yfinance):
        import pandas as pd

        df = pd.DataFrame(
            {
                "Date": pd.date_range("2026-01-01", periods=3),
                "Open": [10.0, 11.0, 12.0],
                "High": [11.0, 12.0, 13.0],
                "Low": [9.0, 10.0, 11.0],
                "Close": [10.5, 11.5, 12.5],
                "Volume": [1000, 2000, 3000],
            }
        )
        mock_yfinance.download.return_value = df
        result = _kline_yfinance("AAPL", "daily", 3)
        assert len(result) == 3
        assert "close" in result[0]
        assert result[0]["close"] == 10.5

    def test_empty_raises(self, mock_yfinance):
        import pandas as pd

        mock_yfinance.download.return_value = pd.DataFrame()
        with pytest.raises(ValueError, match="empty data"):
            _kline_yfinance("AAPL", "daily", 10)


FINNHUB_HK_TICKERS = [("0700.HK", "0700"), ("000700.hk", "0700"), ("10700.HK", "10700")]


class TestKlineFinnhub:
    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    def test_returns_data(self, mock_finnhub):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.stock_candles.return_value = {
            "s": "ok",
            "c": [100.0, 101.0],
            "o": [99.0, 100.0],
            "h": [102.0, 103.0],
            "l": [98.0, 99.0],
            "v": [5000, 6000],
            "t": [1716000000, 1716086400],
        }
        result = _kline_finnhub("AAPL", "daily", 5)
        assert len(result) == 2
        assert result[0]["close"] == 100.0
        assert result[0]["open"] == 99.0

    @pytest.mark.parametrize("tz", ["America/New_York", "Asia/Shanghai"])
    @pytest.mark.skipif(sys.platform == "win32", reason="time.tzset is unavailable on Windows")
    def test_kline_date_does_not_depend_on_host_timezone(self, mock_finnhub, monkeypatch, tz):
        import os
        import time
        from datetime import datetime, timezone

        from tools import stock_data

        timestamp = int(datetime(2024, 6, 14, 1, 30, tzinfo=timezone.utc).timestamp())
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.stock_candles.return_value = {
            "s": "ok",
            "c": [11],
            "o": [10],
            "h": [12],
            "l": [9],
            "v": [1000],
            "t": [timestamp],
        }
        monkeypatch.setattr("_stock_klines._kline_yfinance", MagicMock(side_effect=ValueError("offline")))
        monkeypatch.setattr("_stock_klines._kline_tencent", MagicMock(side_effect=ValueError("offline")))
        try:
            with patch.dict(os.environ, {"FINNHUB_API_KEY": "test_key", "TZ": tz}):
                time.tzset()
                rows = stock_data.cmd_kline(Namespace(symbol="0700.HK", period="daily", count=1))
        finally:
            time.tzset()
        assert rows[0]["date"] == "2024-06-14"

    @patch.dict("os.environ", {}, clear=True)
    def test_no_api_key_raises(self):
        with pytest.raises(ValueError, match="FINNHUB_API_KEY not set"):
            _kline_finnhub("AAPL", "daily", 10)

    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    def test_no_data_raises(self, mock_finnhub):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.stock_candles.return_value = {"s": "no_data", "c": []}
        with pytest.raises(ValueError, match="no data"):
            _kline_finnhub("AAPL", "daily", 10)

    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    @pytest.mark.parametrize(("symbol", "expected"), FINNHUB_HK_TICKERS)
    def test_hk_suffix_removed(self, mock_finnhub, symbol, expected):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.stock_candles.return_value = {
            "s": "ok",
            "c": [50.0],
            "o": [49.0],
            "h": [51.0],
            "l": [48.0],
            "v": [1000],
            "t": [1716000000],
        }
        _kline_finnhub(symbol, "daily", 5)
        call_args = mock_client.stock_candles.call_args
        assert call_args[0][0] == expected


class TestFundamentalContext:
    @pytest.mark.parametrize("available", [True, False])
    def test_cli_normalizes_symbol_and_reports_missing_sections(self, available, monkeypatch, capsys):
        import pandas as pd

        from tools import stock_data

        def fetch(symbol):
            assert symbol == "600519"
            if not available:
                raise ValueError("unavailable")
            return pd.DataFrame({"净资产收益率(%)": [12]})

        monkeypatch.setattr(stock_data, "_financials_a_frame", fetch)
        monkeypatch.setattr(
            sys, "argv", ["stock_data.py", "fundamental_context", " 600519 ", "--sections", "profitability"]
        )
        if available:
            stock_data.main()
            assert json.loads(capsys.readouterr().out)["profitability"]["roe"] == 12
        else:
            with pytest.raises(SystemExit) as exc:
                stock_data.main()
            assert exc.value.code == 1
            assert "error" in json.loads(capsys.readouterr().out)

    def test_cli_uses_reported_growth_from_a_single_period(self, monkeypatch, capsys):
        import pandas as pd

        from tools import stock_data

        frame = pd.DataFrame({"日期": ["2026-03-31"], "主营业务收入增长率(%)": [0], "净利润增长率(%)": [12]})
        monkeypatch.setattr(stock_data, "_financials_a_frame", lambda symbol: frame)
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "fundamental_context", "600519", "--sections", "growth"])
        stock_data.main()
        result = json.loads(capsys.readouterr().out)
        assert result["growth"] == {"revenue_yoy": 0, "net_income_yoy": 12}
        assert "warnings" not in result

    @pytest.mark.parametrize("pe", [None, 0])
    def test_cli_requires_data_beyond_metadata_and_empty_rows(self, pe, monkeypatch, capsys):
        import pandas as pd

        from tools import stock_data

        monkeypatch.setattr(stock_data, "quote_a", lambda symbol: {"price": 10, "pe": pe, "pe_basis": "dynamic"})
        financials = pd.DataFrame({"日期": ["2026-06-30", "2026-03-31"], "净利润增长率(%)": [float("nan"), 5]})
        monkeypatch.setattr(stock_data, "_financials_a_frame", lambda symbol: financials)
        monkeypatch.setattr("akshare.stock_history_dividend_detail", lambda **kw: pd.DataFrame({"报告期": [2025]}))
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "fundamental_context", "600519"])
        if pe is None:
            with pytest.raises(SystemExit) as exc:
                stock_data.main()
            assert exc.value.code == 1
            assert "error" in json.loads(capsys.readouterr().out)
        else:
            stock_data.main()
            result = json.loads(capsys.readouterr().out)
            assert result["valuation"]["pe"] == 0
            assert all(section in result["warnings"][0] for section in ("dividends", "growth", "profitability"))

    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            (
                {"公告日期": "2026-03-20", "送股": 0, "转增": 0, "派息": 5, "进度": "董事会预案", "股权登记日": None},
                {"year": None, "plan": "每10股送0股、转增0股、派5元（税前），董事会预案", "record_date": None},
            ),
            (
                {"报告期": "2024", "分红方案": "原始方案", "股权登记日": "2025-06-01"},
                {"year": "2024", "plan": "原始方案", "record_date": "2025-06-01"},
            ),
        ],
    )
    def test_cli_keeps_dividend_plans_with_or_without_a_record_date(self, row, expected, monkeypatch, capsys):
        import pandas as pd

        from tools import stock_data

        dividends = MagicMock(return_value=pd.DataFrame([row]))
        monkeypatch.setattr("akshare.stock_history_dividend_detail", dividends)
        monkeypatch.setattr(
            sys, "argv", ["stock_data.py", "fundamental_context", "sh600519", "--sections", "dividends"]
        )
        stock_data.main()
        result = json.loads(capsys.readouterr().out)
        assert result["dividends"] == [expected]
        assert result["symbol"] == "sh600519"
        dividends.assert_called_once_with(symbol="600519", indicator="分红")

    def test_metadata_is_not_a_fundamental_section(self):
        from tools import stock_data

        assert "error" in stock_data.cmd_fundamental_context(Namespace(symbol="600519", sections="symbol"))

    def test_preserves_quote_pe_basis(self, monkeypatch):
        from tools import stock_data

        monkeypatch.setattr(
            stock_data, "quote_a", lambda symbol: {"pe": 20, "pe_basis": "dynamic", "pb": 5, "market_cap": 1000}
        )
        monkeypatch.setattr(stock_data, "_financials_a_frame", MagicMock(side_effect=ValueError("offline")))
        mock_ak = MagicMock()
        mock_ak.stock_history_dividend_detail.side_effect = ValueError("offline")
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = stock_data.cmd_fundamental_context(Namespace(symbol="600519"))
        assert result["valuation"]["pe_basis"] == "dynamic"
        assert "error" not in result
        assert all(section in result["warnings"][0] for section in ("dividends", "growth", "profitability"))


class TestQuoteYfinance:
    def test_returns_data(self, mock_yfinance):
        mock_ticker = MagicMock()
        mock_yfinance.Ticker.return_value = mock_ticker
        mock_ticker.info = {
            "regularMarketPrice": 150.0,
            "shortName": "Apple Inc.",
            "regularMarketChange": 2.5,
            "regularMarketChangePercent": 1.7,
            "regularMarketVolume": 50000000,
            "regularMarketDayHigh": 152.0,
            "regularMarketDayLow": 148.0,
            "regularMarketOpen": 149.0,
            "regularMarketPreviousClose": 147.5,
            "marketCap": 2400000000000,
            "trailingPE": 28.5,
            "priceToBook": 45.0,
        }
        result = _quote_yfinance("AAPL")
        assert result["price"] == 150.0
        assert result["name"] == "Apple Inc."
        assert result["pe_basis"] == "trailing"

    def test_no_data_raises(self, mock_yfinance):
        mock_ticker = MagicMock()
        mock_yfinance.Ticker.return_value = mock_ticker
        mock_ticker.info = {}
        with pytest.raises(ValueError, match="No data"):
            _quote_yfinance("INVALID")


class TestQuoteFinnhub:
    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    def test_returns_data(self, mock_finnhub):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.quote.return_value = {
            "c": 150.0,
            "d": 2.5,
            "dp": 1.7,
            "h": 152.0,
            "l": 148.0,
            "o": 149.0,
            "pc": 147.5,
        }
        result = _quote_finnhub("AAPL")
        assert result["price"] == 150.0
        assert result["change"] == 2.5

    @patch.dict("os.environ", {}, clear=True)
    def test_no_api_key_raises(self):
        with pytest.raises(ValueError, match="FINNHUB_API_KEY not set"):
            _quote_finnhub("AAPL")

    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    def test_zero_price_raises(self, mock_finnhub):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.quote.return_value = {"c": 0, "d": 0, "dp": 0, "h": 0, "l": 0, "o": 0, "pc": 0}
        with pytest.raises(ValueError, match="no quote"):
            _quote_finnhub("INVALID")

    @patch.dict("os.environ", {"FINNHUB_API_KEY": "test_key"})
    @pytest.mark.parametrize(("symbol", "expected"), FINNHUB_HK_TICKERS)
    def test_hk_suffix_removed(self, mock_finnhub, symbol, expected):
        mock_client = MagicMock()
        mock_finnhub.Client.return_value = mock_client
        mock_client.quote.return_value = {
            "c": 350.0,
            "d": 5.0,
            "dp": 1.4,
            "h": 355.0,
            "l": 345.0,
            "o": 348.0,
            "pc": 345.0,
        }
        assert _quote_finnhub(symbol)["symbol"] == symbol
        mock_client.quote.assert_called_with(expected)


class TestKlineYfFailover:
    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_yfinance_success_no_finnhub(self, mock_yf, mock_fh):
        mock_yf.return_value = [{"close": 100}]
        result = kline_yf("AAPL", "daily", 10)
        assert result == [{"close": 100}]
        mock_fh.assert_not_called()

    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_yfinance_fails_finnhub_used(self, mock_yf, mock_fh):
        mock_yf.side_effect = ValueError("yfinance down")
        mock_fh.return_value = [{"close": 200}]
        result = kline_yf("AAPL", "daily", 10)
        assert result == [{"close": 200}]

    @patch("_stock_klines._kline_tencent", MagicMock(side_effect=ValueError("tencent down")))
    @patch("_stock_klines._kline_alphavantage")
    @patch("_stock_klines._kline_longbridge")
    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_both_fail_raises(self, mock_yf, mock_fh, mock_lb, mock_av):
        mock_yf.side_effect = ValueError("yf down")
        mock_fh.side_effect = ValueError("fh down")
        mock_lb.side_effect = ValueError("lb down")
        mock_av.side_effect = ValueError("av down")
        with pytest.raises(RuntimeError, match="av down"):
            kline_yf("AAPL", "daily", 10)


class TestQuoteYfFailover:
    @pytest.mark.parametrize("price", [None, 0, -1, float("nan"), float("inf"), True, "bad"])
    def test_invalid_yahoo_price_uses_hk_backup(self, mock_yfinance, price):
        mock_yfinance.Ticker.return_value.info = {"regularMarketPrice": price}
        with patch("_stock_quotes._quote_tencent", return_value={"price": 345}):
            quote = quote_yf("00700.HK", evidence=True)
        assert (quote["price"], quote["source"]) == (345, "tencent")

    def test_valid_current_price_survives_missing_regular_price(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.info = {"regularMarketPrice": None, "currentPrice": 345}
        assert _quote_yfinance("00700.HK")["price"] == 345

    @patch("_stock_quotes._quote_finnhub")
    @patch("_stock_quotes._quote_yfinance")
    def test_yfinance_success_no_finnhub(self, mock_yf, mock_fh):
        mock_yf.return_value = {"price": 150}
        result = quote_yf("AAPL")
        assert result == {"price": 150}
        mock_fh.assert_not_called()

    @patch("_stock_quotes._quote_finnhub")
    @patch("_stock_quotes._quote_yfinance")
    def test_yfinance_fails_finnhub_used(self, mock_yf, mock_fh):
        mock_yf.side_effect = ValueError("yfinance down")
        mock_fh.return_value = {"price": 150}
        result = quote_yf("AAPL")
        assert result == {"price": 150}

    @patch("_stock_quotes._quote_tencent", MagicMock(side_effect=ValueError("tencent down")))
    @patch("_stock_quotes._quote_alphavantage")
    @patch("_stock_quotes._quote_longbridge")
    @patch("_stock_quotes._quote_finnhub")
    @patch("_stock_quotes._quote_yfinance")
    def test_both_fail_raises(self, mock_yf, mock_fh, mock_lb, mock_av):
        mock_yf.side_effect = ValueError("yf down")
        mock_fh.side_effect = RuntimeError("fh down")
        mock_lb.side_effect = ValueError("lb down")
        mock_av.side_effect = ValueError("av down")
        with pytest.raises(RuntimeError, match="av down"):
            quote_yf("AAPL")


class TestCapitalFlowEfinance:
    @patch("efinance.stock.get_history_bill")
    def test_returns_data(self, mock_bill):
        import pandas as pd

        df = pd.DataFrame(
            {
                "日期": ["2026-05-19"],
                "主力净流入": [1000000],
                "超大单净流入": [500000],
                "大单净流入": [500000],
                "中单净流入": [-200000],
                "小单净流入": [-300000],
            }
        )
        mock_bill.return_value = df
        result = _capital_flow_efinance("600519")
        assert len(result) == 1
        assert result[0]["main_net_inflow"] == 1000000

    @patch("efinance.stock.get_history_bill")
    def test_empty_raises(self, mock_bill):
        import pandas as pd

        mock_bill.return_value = pd.DataFrame()
        with pytest.raises(ValueError, match="empty"):
            _capital_flow_efinance("600519")


@pytest.mark.parametrize(
    "command",
    [
        "margin_trading",
        "capital_flow",
        "financials",
        "fundamental_context",
        "chip_distribution",
        "stock_info",
        "resolve_stock_sectors",
    ],
)
def test_stock_only_commands_reject_explicit_indices_before_provider_lookup(command, monkeypatch, capsys):
    from tools import stock_data

    def unexpected(*args, **kwargs):
        pytest.fail("index routed to a stock provider")

    monkeypatch.setattr("_stock_providers._em_datacenter", unexpected)
    monkeypatch.setattr("_stock_providers._akshare_retry", unexpected)
    monkeypatch.setattr("_stock_financials._financials_without_dcf", unexpected)
    monkeypatch.setattr(stock_data, "_financials_a_frame", unexpected)
    monkeypatch.setattr(stock_data, "quote_a", unexpected)
    monkeypatch.setattr(stock_data, "_resolve_stock_sectors", unexpected)
    monkeypatch.setattr(sys, "argv", ["stock_data.py", command, " sh000001 "])
    with pytest.raises(SystemExit) as exc:
        stock_data.main()
    assert exc.value.code == 1
    assert "error" in json.loads(capsys.readouterr().out)


class TestCmdCapitalFlowFailover:
    @patch("_stock_flows._capital_flow_efinance")
    @patch("_stock_providers._akshare_retry")
    def test_akshare_fails_efinance_used(self, mock_ak, mock_ef):
        mock_ak.side_effect = Exception("akshare down")
        mock_ef.return_value = [{"main_net_inflow": 500}]
        args = Namespace(symbol="600519", mode="detail")
        result = cmd_capital_flow(args)
        assert result == [{"main_net_inflow": 500}]

    @patch("_stock_flows._capital_flow_efinance")
    @patch("_stock_providers._akshare_retry")
    def test_both_fail_returns_error(self, mock_ak, mock_ef):
        mock_ak.side_effect = Exception("akshare down")
        mock_ef.side_effect = ValueError("efinance also down")
        args = Namespace(symbol="600519", mode="detail")
        result = cmd_capital_flow(args)
        assert "error" in result


class TestSectorFlowFailover:
    """Issue #115: sector_flow degrades from eastmoney to the industry fund flow."""

    def test_eastmoney_primary(self, monkeypatch):
        import pandas as pd

        df = pd.DataFrame(
            {
                "名称": ["半导体"],
                "今日涨跌幅": [2.5],
                "今日主力净流入-净额": [1e9],
                "今日主力净流入-净占比": [5.0],
                "今日超大单净流入-净额": [6e8],
                "今日大单净流入-净额": [4e8],
            }
        )
        monkeypatch.setattr("_stock_providers._akshare_retry", lambda *a, **k: df)
        with patch.dict(sys.modules, {"akshare": MagicMock()}):
            result = cmd_capital_flow(Namespace(symbol=None, mode="sector_flow"))
        assert result[0]["name"] == "半导体" and result[0]["source"] == "eastmoney"
        assert result[0]["main_net_inflow"] == 1e9

    def test_falls_back_to_industry_flow_when_eastmoney_fails(self, monkeypatch):
        import pandas as pd

        mock_ak = MagicMock()
        industry_df = pd.DataFrame(
            {
                "行业": ["酿酒行业", "银行"],
                "行业-涨跌幅": [1.2, 0.3],
                "净额": [5.0, 2.0],  # 亿元
            }
        )
        mock_ak.stock_fund_flow_industry.return_value = industry_df

        def fake_retry(fn, *a, **k):
            # The eastmoney leg raises; the industry-flow leg returns data.
            if fn is mock_ak.stock_fund_flow_industry:
                return industry_df
            raise ConnectionError("eastmoney rate-limited")

        monkeypatch.setattr("_stock_providers._akshare_retry", fake_retry)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = cmd_capital_flow(Namespace(symbol=None, mode="sector_flow"))
        assert result[0]["source"] == "industry_flow"
        assert result[0]["name"] == "酿酒行业"
        # 净额 is total net inflow in 亿元 -> surfaced as net_inflow in 元.
        assert result[0]["net_inflow"] == 5.0 * 1e8
        # No 主力/超大单 split on this source; those keys must not be fabricated.
        assert "main_net_inflow" not in result[0]
        assert "super_large_net" not in result[0]

    def test_fallback_uses_ths_name_when_sina_removed(self, monkeypatch):
        """Newer akshare (>=1.20.54) removes stock_fund_flow_industry; the
        industry flow is exported as stock_fund_flow_industry_ths instead."""
        import pandas as pd

        mock_ak = MagicMock(spec=[])  # no attributes by default
        industry_df = pd.DataFrame({"行业": ["半导体"], "行业-涨跌幅": [1.84], "净额": [24.16]})
        mock_ak.stock_fund_flow_industry_ths = MagicMock(return_value=industry_df)
        # stock_fund_flow_industry is absent on this mock (spec=[]), so getattr
        # returns None and the _ths name must be picked up.

        def fake_retry(fn, *a, **k):
            if fn is mock_ak.stock_fund_flow_industry_ths:
                return industry_df
            raise ConnectionError("eastmoney rate-limited")

        monkeypatch.setattr("_stock_providers._akshare_retry", fake_retry)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = cmd_capital_flow(Namespace(symbol=None, mode="sector_flow"))
        assert result[0]["source"] == "industry_flow"
        assert result[0]["name"] == "半导体" and result[0]["net_inflow"] == 24.16 * 1e8

    def test_both_fail_returns_error(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._akshare_retry", MagicMock(side_effect=ConnectionError("down")))
        with patch.dict(sys.modules, {"akshare": MagicMock()}):
            result = cmd_capital_flow(Namespace(symbol=None, mode="sector_flow"))
        assert "error" in result

    def test_long_primary_error_keeps_fallback_diagnostic(self, monkeypatch):
        """A 300-char eastmoney error must not truncate away the industry_flow
        diagnostic when the aggregate is bounded to 300 chars (PR #116 review)."""
        long_msg = "eastmoney push2 rate limited " + ("x" * 300)
        mock_ak = MagicMock()

        def fake_retry(fn, *a, **k):
            # eastmoney primary resolves to stock_fund_flow_sector_rank_em on the mock.
            if fn is mock_ak.stock_fund_flow_sector_rank_em:
                raise ConnectionError(long_msg)
            raise ConnectionError("industry flow also down")

        monkeypatch.setattr("_stock_providers._akshare_retry", fake_retry)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = cmd_capital_flow(Namespace(symbol=None, mode="sector_flow"))
        assert "industry_flow" in result["error"]
        assert "industry flow also down" in result["error"]


class TestCmdCapitalFlowSummary:
    def _run_summary(self, monkeypatch, df):
        monkeypatch.setattr("_stock_providers._akshare_retry", lambda *args, **kwargs: df)
        with patch.dict(sys.modules, {"akshare": MagicMock()}):
            return cmd_capital_flow(Namespace(symbol="600519", mode="summary"))

    def test_complete_windows_have_exact_sums(self, monkeypatch):
        import pandas as pd

        df = pd.DataFrame({"主力净流入-净额": range(1, 21), "超大单净流入-净额": [2] * 20})
        result = self._run_summary(monkeypatch, df)
        assert tuple(result[f"main_net_{label}"] for label in ("5d", "10d", "20d")) == (90, 155, 210)
        assert tuple(result[f"super_large_net_{label}"] for label in ("5d", "10d", "20d")) == (10, 20, 40)

    @pytest.mark.parametrize(
        ("count", "main_expected", "super_expected"),
        [
            (4, (None, None, None), (None, None, None)),
            (10, (40, 55, None), (10, 20, None)),
        ],
    )
    def test_short_frames_do_not_fill_partial_windows(self, monkeypatch, count, main_expected, super_expected):
        import pandas as pd

        df = pd.DataFrame({"主力净流入-净额": range(1, count + 1), "超大单净流入-净额": [2] * count})
        result = self._run_summary(monkeypatch, df)
        assert tuple(result[f"main_net_{label}"] for label in ("5d", "10d", "20d")) == main_expected
        assert tuple(result[f"super_large_net_{label}"] for label in ("5d", "10d", "20d")) == super_expected

    @pytest.mark.parametrize(
        ("nan_index", "main_expected", "super_expected"),
        [
            (19, (None, None, None), (None, None, None)),
            (14, (5, None, None), (10, None, None)),
            (4, (5, 10, None), (10, 20, None)),
        ],
    )
    def test_nan_invalidates_every_window_that_contains_it(self, monkeypatch, nan_index, main_expected, super_expected):
        import pandas as pd

        main = [1.0] * 20
        super_large = [2.0] * 20
        main[nan_index] = float("nan")
        super_large[nan_index] = float("nan")
        df = pd.DataFrame({"主力净流入-净额": main, "超大单净流入-净额": super_large})
        result = self._run_summary(monkeypatch, df)
        assert tuple(result[f"main_net_{label}"] for label in ("5d", "10d", "20d")) == main_expected
        assert tuple(result[f"super_large_net_{label}"] for label in ("5d", "10d", "20d")) == super_expected


class TestSectorRankingsEfinance:
    @patch("efinance.stock.get_belong_board")
    @patch("efinance.stock.get_realtime_quotes")
    def test_returns_raw_rows(self, mock_quotes, mock_boards):
        import pandas as pd

        mock_boards.return_value = ["板块1", "板块2"]
        df = pd.DataFrame(
            {
                "股票名称": ["半导体", "新能源", "医药", "银行"],
                "股票代码": ["BK001", "BK002", "BK003", "BK004"],
                "涨跌幅": ["3.5", "2.1", "-1.0", "-2.5"],
                "成交量": ["100", "200", "150", "80"],
                "成交额": ["1000", "2000", "1500", "800"],
            }
        )
        mock_quotes.return_value = df
        result = _sector_rankings_efinance()
        # raw unsorted rows (volume/turnover stay provider strings) — sort/head is
        # applied uniformly in cmd_sector_rankings
        assert len(result) == 4
        assert result[0] == {"name": "半导体", "code": "BK001", "change_pct": 3.5, "volume": "100", "turnover": "1000"}

    @patch("efinance.stock.get_belong_board")
    @patch("efinance.stock.get_realtime_quotes")
    def test_empty_raises(self, mock_quotes, mock_boards):
        import pandas as pd

        mock_boards.return_value = []
        mock_quotes.return_value = pd.DataFrame()
        with pytest.raises(ValueError, match="unavailable"):
            _sector_rankings_efinance()


class TestCmdSectorRankingsFailover:
    @patch("tools.stock_data._sector_rankings_efinance")
    @patch("_stock_providers._akshare_retry")
    def test_akshare_fails_efinance_used(self, mock_ak, mock_ef):
        mock_ak.side_effect = Exception("akshare down")
        mock_ef.return_value = [{"name": "半导体", "change_pct": 3.5}]
        args = Namespace(top=5, direction="top")
        result = cmd_sector_rankings(args)
        assert len(result) == 1
        row = result[0]
        assert (row["name"], row["change_pct"], row["source"], row["board_type"]) == (
            "半导体",
            3.5,
            "efinance",
            "industry",
        )
        assert row["fallback_used"] is True
        assert "efinance" in row["fallback_reason"]
        assert "fetched_at" in row

    @patch("tools.stock_data._sector_rankings_efinance")
    @patch("_stock_providers._akshare_retry")
    def test_both_fail_returns_error(self, mock_ak, mock_ef):
        mock_ak.side_effect = Exception("akshare down")
        mock_ef.side_effect = ValueError("efinance also down")
        args = Namespace(top=5, direction="top")
        result = cmd_sector_rankings(args)
        assert "error" in result


class TestNewsSearchIntelFallback:
    @patch("subprocess.run")
    def test_success(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=json.dumps({"query": "q", "results": [{"title": "News 1", "url": "http://example.com"}]}),
        )
        result = _news_search_intel_fallback("600519")
        assert len(result) == 1
        assert result[0]["title"] == "News 1"
        assert result[0]["source"] == "search"

    @patch("subprocess.run")
    def test_uses_search_budget_timeout(self, mock_run):
        from tools._subproc import command_timeout

        mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps({"results": []}))
        assert _news_search_intel_fallback("600519") == []
        assert mock_run.call_args.kwargs["timeout"] == command_timeout("search_intel.py", ["search"])

    @patch("subprocess.run")
    def test_nonzero_returncode(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="")
        result = _news_search_intel_fallback("600519")
        assert result == []

    @patch("subprocess.run")
    def test_invalid_json(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="not json")
        result = _news_search_intel_fallback("600519")
        assert result == []

    @patch("subprocess.run")
    def test_timeout(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="x", timeout=30)
        result = _news_search_intel_fallback("600519")
        assert result == []

    @patch("subprocess.run")
    def test_limits_to_10_items(self, mock_run):
        items = [{"title": f"News {i}", "url": f"http://example.com/{i}"} for i in range(15)]
        mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps({"results": items}))
        result = _news_search_intel_fallback("600519")
        assert len(result) == 10


class TestCmdNewsFailover:
    @patch("tools.stock_data._news_search_intel_fallback")
    @patch("_stock_providers._akshare_retry")
    def test_akshare_fails_fallback_used(self, mock_ak, mock_fallback):
        mock_ak.side_effect = Exception("akshare down")
        mock_fallback.return_value = [{"title": "Fallback news", "url": "http://x.com", "source": "search"}]
        args = Namespace(symbol="600519", days=3)
        result = cmd_news(args)
        assert result[0]["title"] == "Fallback news"

    @patch("tools.stock_data._news_search_intel_fallback")
    @patch("_stock_providers._akshare_retry")
    def test_akshare_empty_triggers_fallback(self, mock_ak, mock_fallback):
        import pandas as pd

        mock_ak.return_value = pd.DataFrame()
        mock_fallback.return_value = [{"title": "Found via search", "url": "http://x.com", "source": "search"}]
        args = Namespace(symbol="600519", days=3)
        result = cmd_news(args)
        assert result[0]["title"] == "Found via search"


# --------------- New data source tests ---------------


class TestKlineTushare:
    @patch.dict("os.environ", {"TUSHARE_TOKEN": "test_token"})
    @patch("requests.post")
    def test_returns_data(self, mock_post):
        price_response = MagicMock(
            json=lambda: {
                "code": 0,
                "data": {
                    "fields": ["trade_date", "open", "high", "low", "close", "vol", "amount", "pct_chg"],
                    "items": [
                        ["20260519", 10.0, 11.0, 9.0, 10.5, 1000, 10500, 1.5],
                        ["20260518", 9.5, 10.5, 9.0, 10.0, 900, 9000, 0.5],
                    ],
                },
            }
        )
        mock_post.side_effect = [
            price_response,
            MagicMock(
                json=lambda: {
                    "code": 0,
                    "data": {"fields": ["trade_date", "adj_factor"], "items": [["20260519", 1], ["20260518", 1]]},
                }
            ),
        ]
        result = _kline_tushare("600519", "daily", 5)
        assert len(result) == 2
        assert result[0]["close"] == 10.0

    @patch.dict("os.environ", {}, clear=True)
    def test_no_token_raises(self):
        with pytest.raises(ValueError, match="TUSHARE_TOKEN not set"):
            _kline_tushare("600519", "daily", 10)

    @patch.dict("os.environ", {"TUSHARE_TOKEN": "test_token"})
    @patch("requests.post")
    def test_error_response_raises(self, mock_post):
        mock_post.return_value = MagicMock(json=lambda: {"code": -1, "msg": "rate limited"})
        with pytest.raises(ValueError, match="tushare returned no data"):
            _kline_tushare("600519", "daily", 10)


class TestQuoteTushare:
    @patch.dict("os.environ", {"TUSHARE_TOKEN": "test_token"})
    @patch("requests.post")
    def test_returns_data(self, mock_post):
        mock_post.return_value = MagicMock(
            json=lambda: {
                "code": 0,
                "data": {
                    "fields": [
                        "name",
                        "price",
                        "change",
                        "pct_chg",
                        "vol",
                        "amount",
                        "high",
                        "low",
                        "open",
                        "pre_close",
                    ],
                    "items": [["贵州茅台", 1800.0, 20.0, 1.12, 5000, 9000000, 1810.0, 1780.0, 1790.0, 1780.0]],
                },
            }
        )
        result = _quote_tushare("600519")
        assert result["price"] == 1800.0
        assert result["name"] == "贵州茅台"

    @patch.dict("os.environ", {}, clear=True)
    def test_no_token_raises(self):
        with pytest.raises(ValueError, match="TUSHARE_TOKEN not set"):
            _quote_tushare("600519")


class TestToBaostockCode:
    """Bare six-digit symbols are stocks; explicit exchange prefixes identify indices."""

    def test_ambiguous_bare_codes_stay_shenzhen_stocks(self):
        assert _to_baostock_code("000001") == "sz.000001"  # 平安银行, not 上证综指
        assert _to_baostock_code("000016") == "sz.000016"  # 深康佳A, not 上证50

    def test_explicit_shanghai_index_codes(self):
        assert _to_baostock_code("sh000001") == "sh.000001"
        assert _to_baostock_code("sh000300") == "sh.000300"

    def test_shenzhen_index_codes(self):
        assert _to_baostock_code("399001") == "sz.399001"  # 深证成指
        assert _to_baostock_code("399006") == "sz.399006"  # 创业板指

    def test_sz_stocks_not_hijacked_by_whitelist(self):
        assert _to_baostock_code("000063") == "sz.000063"  # 中兴通讯 stays SZ
        assert _to_baostock_code("000333") == "sz.000333"  # 美的集团 stays SZ

    def test_stock_prefixes_unchanged(self):
        assert _to_baostock_code("600519") == "sh.600519"
        assert _to_baostock_code("510300") == "sh.510300"
        assert _to_baostock_code("300750") == "sz.300750"


class TestKlineLongbridge:
    @patch.dict(
        "os.environ",
        {"LONGBRIDGE_APP_KEY": "k", "LONGBRIDGE_APP_SECRET": "s", "LONGBRIDGE_ACCESS_TOKEN": "t"},
    )
    def test_no_data_raises(self):
        mock_ctx = MagicMock()
        mock_ctx.candlesticks.return_value = []
        with (
            patch.dict(
                sys.modules,
                {"longport": MagicMock(), "longport.openapi": MagicMock(QuoteContext=MagicMock(return_value=mock_ctx))},
            ),
            pytest.raises(ValueError, match="longbridge returned no kline"),
        ):
            _kline_longbridge("AAPL", "daily", 10)

    @patch.dict("os.environ", {}, clear=True)
    def test_no_credentials_raises(self):
        with pytest.raises(ValueError, match="LONGBRIDGE credentials not set"):
            _kline_longbridge("AAPL", "daily", 10)


class TestQuoteLongbridge:
    @patch.dict("os.environ", {}, clear=True)
    def test_no_credentials_raises(self):
        with pytest.raises(ValueError, match="LONGBRIDGE credentials not set"):
            _quote_longbridge("AAPL")


class TestKlineAlphavantage:
    @patch.dict("os.environ", {"ALPHAVANTAGE_API_KEY": "test_key"})
    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(
            json=lambda: {
                "Time Series (Daily)": {
                    "2026-05-19": {
                        "1. open": "150.0",
                        "2. high": "152.0",
                        "3. low": "148.0",
                        "4. close": "151.0",
                        "5. adjusted close": "151.0",
                        "6. volume": "50000",
                    },
                    "2026-05-18": {
                        "1. open": "149.0",
                        "2. high": "151.0",
                        "3. low": "147.0",
                        "4. close": "150.0",
                        "5. adjusted close": "150.0",
                        "6. volume": "45000",
                    },
                }
            }
        )
        result = _kline_alphavantage("AAPL", "daily", 5)
        assert len(result) == 2
        assert result[0]["close"] == 150.0

    @patch.dict("os.environ", {}, clear=True)
    def test_no_api_key_raises(self):
        with pytest.raises(ValueError, match="ALPHAVANTAGE_API_KEY not set"):
            _kline_alphavantage("AAPL", "daily", 10)

    @patch.dict("os.environ", {"ALPHAVANTAGE_API_KEY": "test_key"})
    @patch("requests.get")
    def test_rate_limit_raises(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: {"Note": "API rate limit reached"})
        with pytest.raises(ValueError, match="alphavantage returned no data") as error:
            _kline_alphavantage("AAPL", "daily", 10)
        assert "API rate limit reached" not in str(error.value)


class TestQuoteAlphavantage:
    @patch.dict("os.environ", {"ALPHAVANTAGE_API_KEY": "test_key"})
    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(
            json=lambda: {
                "Global Quote": {
                    "05. price": "150.25",
                    "09. change": "2.50",
                    "10. change percent": "1.69%",
                    "06. volume": "50000000",
                    "03. high": "152.00",
                    "04. low": "148.00",
                    "02. open": "149.00",
                    "08. previous close": "147.75",
                }
            }
        )
        result = _quote_alphavantage("AAPL")
        assert result["price"] == 150.25
        assert result["change"] == 2.5

    @patch.dict("os.environ", {}, clear=True)
    def test_no_api_key_raises(self):
        with pytest.raises(ValueError, match="ALPHAVANTAGE_API_KEY not set"):
            _quote_alphavantage("AAPL")


class TestKlineAFailover:
    def test_explicit_index_uses_index_capable_sources_only(self):
        with (
            patch("_stock_providers._kline_akshare") as mock_ak,
            patch("_stock_klines._kline_tushare") as mock_ts,
            patch("_stock_providers._kline_efinance") as mock_ef,
            patch("_stock_klines._kline_tencent", return_value=[{"close": 1}]),
            patch("_stock_klines._kline_sina"),
            patch("_stock_providers._kline_baostock"),
        ):
            assert kline_a("sh000001", "daily", 10) == [{"close": 1}]
        mock_ak.assert_not_called()
        mock_ts.assert_not_called()
        mock_ef.assert_not_called()

    @patch("_stock_providers._kline_baostock")
    @patch("_stock_klines._kline_sina")
    @patch("_stock_klines._kline_tencent")
    @patch("_stock_providers._kline_efinance")
    @patch("_stock_klines._kline_tushare")
    @patch("_stock_providers._kline_akshare")
    def test_akshare_success_others_not_called(self, mock_ak, mock_ts, mock_ef, mock_tx, mock_sina, mock_bs):
        mock_ak.return_value = [{"close": 100}]
        result = kline_a("600519", "daily", 10)
        assert result == [{"close": 100}]
        mock_ts.assert_not_called()
        mock_ef.assert_not_called()
        mock_tx.assert_not_called()
        mock_sina.assert_not_called()

    @patch("_stock_providers._kline_baostock")
    @patch("_stock_klines._kline_sina")
    @patch("_stock_klines._kline_tencent")
    @patch("_stock_providers._kline_efinance")
    @patch("_stock_klines._kline_tushare")
    @patch("_stock_providers._kline_akshare")
    def test_falls_through_to_tencent(self, mock_ak, mock_ts, mock_ef, mock_tx, mock_sina, mock_bs):
        """The issue #25 scenario: all eastmoney-flavored sources down, tencent saves the day."""
        mock_ak.side_effect = ValueError("down")
        mock_ts.side_effect = ValueError("down")
        mock_ef.side_effect = ValueError("down")
        mock_tx.return_value = [{"close": 150}]
        result = kline_a("600519", "daily", 10)
        assert result == [{"close": 150}]
        mock_sina.assert_not_called()

    @patch("_stock_providers._kline_baostock")
    @patch("_stock_klines._kline_sina")
    @patch("_stock_klines._kline_tencent")
    @patch("_stock_providers._kline_efinance")
    @patch("_stock_klines._kline_tushare")
    @patch("_stock_providers._kline_akshare")
    def test_falls_through_to_baostock_skipping_raw_sources(
        self, mock_ak, mock_ts, mock_ef, mock_tx, mock_sina, mock_bs
    ):
        mock_ak.side_effect = ValueError("down")
        mock_ts.side_effect = ValueError("down")
        mock_ef.side_effect = ValueError("down")
        mock_tx.side_effect = ValueError("down")
        mock_sina.side_effect = ValueError("down")
        mock_bs.return_value = [{"close": 200}]
        result = kline_a("600519", "daily", 10)
        assert result == [{"close": 200}]
        mock_sina.assert_not_called()

    @patch("_stock_providers._kline_baostock")
    @patch("_stock_klines._kline_sina")
    @patch("_stock_klines._kline_tencent")
    @patch("_stock_providers._kline_efinance")
    @patch("_stock_klines._kline_tushare")
    @patch("_stock_providers._kline_akshare")
    def test_all_fail_raises_aggregated(self, mock_ak, mock_ts, mock_ef, mock_tx, mock_sina, mock_bs):
        mock_ak.side_effect = ValueError("ak down")
        mock_ts.side_effect = ValueError("ts down")
        mock_ef.side_effect = ValueError("ef down")
        mock_tx.side_effect = ValueError("tx down")
        mock_sina.side_effect = ValueError("sina down")
        mock_bs.side_effect = ValueError("bs down")
        with pytest.raises(RuntimeError, match="bs down"):
            kline_a("600519", "daily", 10)


class TestQuoteAFailover:
    @pytest.fixture(autouse=True)
    def _no_sticky(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._disk_cache_get", lambda key: None)
        monkeypatch.setattr("_stock_providers._disk_cache_set", lambda key, value: None)

    def _legs(self, **results):
        """Patch every A-share quote leg; a leg given an Exception raises it."""
        mocks = {}
        for name in ("tencent", "eastmoney", "tushare", "sina"):
            value = results.get(name, ValueError(f"{name} down"))
            kwargs = {"side_effect": value} if isinstance(value, Exception) else {"return_value": value}
            mocks[name] = patch(f"_stock_quotes._quote_{name}", **kwargs).start()
        return mocks

    def teardown_method(self):
        patch.stopall()

    @pytest.mark.parametrize("symbol", ["600519", "510300"])
    def test_tencent_answers_first(self, symbol):
        legs = self._legs(tencent={"price": 1.0}, eastmoney={"price": 2.0})
        assert quote_a(symbol) == {"price": 1.0}
        legs["eastmoney"].assert_not_called()

    @pytest.mark.parametrize("price", [None, 0, -1])
    def test_unusable_price_does_not_stop_quote_failover(self, price):
        self._legs(tencent={"price": price}, eastmoney={"price": 1800})
        result = quote_a("600519", evidence=True)
        assert (result["source"], result["price"]) == ("eastmoney", 1800)

    def test_metadata_without_price_does_not_stop_quote_failover(self):
        self._legs(tencent={"name": "stock"}, eastmoney={"price": 1800})
        assert quote_a("600519") == {"price": 1800}

    def test_eastmoney_boolean_price_is_not_one_yuan(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._em_ulist", lambda *_: [{"f12": "600519", "f2": True}])
        with pytest.raises(ValueError, match="no quote"):
            _quote_eastmoney("600519")

    def test_eastmoney_after_tencent_down(self):
        legs = self._legs(eastmoney={"price": 1800})
        assert quote_a("600519") == {"price": 1800}
        legs["tushare"].assert_not_called()

    def test_falls_through_to_sina(self):
        self._legs(sina={"price": 1258.75})
        assert quote_a("600519") == {"price": 1258.75}

    def test_all_fail_raises_aggregated(self):
        self._legs()
        with pytest.raises(RuntimeError, match="sina down"):
            quote_a("600519")

    def test_prefixed_symbol_skips_eastmoney(self):
        legs = self._legs(tencent={"price": 3891.6})
        assert quote_a("sh000001") == {"price": 3891.6}
        legs["eastmoney"].assert_not_called()


class FakeEastmoney:
    """Routes _get_json(url, params) by URL fragment; records every request."""

    def __init__(self, **routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        for fragment, response in self.routes.items():
            if fragment in url:
                return response(params) if callable(response) else response
        raise AssertionError(f"unexpected request {url}")


def _ranked(changes):
    """clist responder over a change-ranked list: pn is a page index of size pz."""

    def respond(params):
        rows = sorted(changes, key=lambda c: -(c or 0)) if params["po"] else sorted(changes, key=lambda c: c or 0)
        size, page = params["pz"], params["pn"]
        diff = [{"f12": str(i + 1), "f14": f"n{i}", "f3": "-" if c is None else c} for i, c in enumerate(rows)]
        return {"data": {"total": len(changes), "diff": diff[(page - 1) * size : page * size]}}

    return respond


class TestQuoteEastmoney:
    def _quote(self, monkeypatch, symbol, **fields):
        row = {"f12": symbol, "f14": "x", "f2": 4.2, "f3": 1.25, "f9": 20.5, "f23": 3.1, "f441": "-", "f38": 2e10}
        fake = FakeEastmoney(**{"ulist.np": {"data": {"diff": [row | fields]}}})
        monkeypatch.setattr("_stock_providers._get_json", fake)
        return _quote_eastmoney(symbol), fake

    def test_stock_fields_and_one_secid(self, monkeypatch):
        result, fake = self._quote(monkeypatch, "600519")
        assert fake.calls[0][1]["secids"] == "1.600519"
        assert result["pe"] == 20.5 and result["pe_basis"] == "dynamic" and result["pb"] == 3.1
        for key in ("is_etf", "iopv", "premium_discount_rate", "fund_shares"):
            assert key not in result

    @pytest.mark.parametrize(
        ("iopv", "rate"), [(4.1, (4.2 - 4.1) / 4.1 * 100), (4.5, (4.2 - 4.5) / 4.5 * 100), ("-", None)]
    )
    def test_etf_fund_fields(self, monkeypatch, iopv, rate):
        result, fake = self._quote(monkeypatch, "159915", f441=iopv)
        assert fake.calls[0][1]["secids"] == "0.159915"
        assert result["is_etf"] is True and result["fund_shares"] == 2e10 and "pe" not in result
        assert result["premium_discount_rate"] == (pytest.approx(rate, abs=1e-4) if rate is not None else None)

    def test_missing_price_raises(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._get_json", FakeEastmoney(**{"ulist.np": {"data": None}}))
        with pytest.raises(ValueError, match="no quote"):
            _quote_eastmoney("600519")


class TestMarketSnapshot:
    FILTERS = {"market_cap_min": 5e9, "pe_max": 100, "dividend_yield_min": 3}

    def test_a_share_filters_server_side_and_pages(self, monkeypatch):
        def xuangu(params):
            if params["ps"] == 1:
                return {"result": {"count": 5580, "data": [], "nextpage": True}}
            row = {"SECURITY_CODE": f"60000{params['p']}", "PE9": 9.5, "TOTAL_MARKET_CAP": 1e10}
            return {"result": {"count": 2, "data": [row], "nextpage": params["p"] < 2}}

        fake = FakeEastmoney(xuangu=xuangu)
        monkeypatch.setattr("_stock_providers._get_json", fake)
        total, rows = _snapshot_xuangu(self.FILTERS)
        assert total == 5580 and [r["symbol"] for r in rows] == ["600001", "600002"]
        assert rows[0]["pe_basis"] == "ttm" and rows[0]["pe"] == 9.5
        assert fake.calls[0][1]["filter"] == "(TOTAL_MARKET_CAP>=5000000000.0)(PE9<=100)"

    def test_tencent_leg_stops_below_market_cap_floor(self, monkeypatch):
        rank = [
            {"code": "sh601398", "zsz": "32290.41", "turnover": "313281", "pe_ttm": "8.40", "zxj": "9.06"},
            {"code": "sz000001", "zsz": "40", "turnover": "1", "pe_ttm": "5", "zxj": "1"},
        ]
        fake = FakeEastmoney(getBoardRankList={"data": {"total": 5580, "rank_list": rank}})
        monkeypatch.setattr("_stock_providers._get_json", fake)
        total, rows, source, truncated = _snapshot_tencent(self.FILTERS)
        assert source == "Tencent" and not truncated
        assert total == 5580 and len(rows) == 1 and len(fake.calls) == 1
        assert rows[0]["symbol"] == "601398" and rows[0]["turnover"] == 3132810000 and rows[0]["pe_basis"] == "ttm"
        assert rows[0]["market_cap"] == pytest.approx(3.229041e12)

    @pytest.mark.parametrize(("scan_cap", "end_code", "offsets"), [(200, 600200, [0]), (3000, 600201, [0, 200])])
    def test_tencent_cli_skips_unknown_caps_and_advances_by_raw_rows(
        self, monkeypatch, capsys, scan_cap, end_code, offsets
    ):
        from tools import stock_data

        monkeypatch.setattr(stock_data, "_SNAPSHOT_MAX_ROWS", scan_cap)
        caps = ["--", "nan", "inf"] + ["99"] * 198
        feed = [{"code": f"sh{600000 + i}", "zsz": cap} for i, cap in enumerate(caps)]
        fake = FakeEastmoney(
            xuangu={"result": None},
            getBoardRankList=lambda params: {
                "data": {"total": len(feed), "rank_list": feed[params["offset"] : params["offset"] + params["count"]]}
            },
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            sys, "argv", ["stock_data.py", "market_snapshot", "--market", "A", "--filters", json.dumps(self.FILTERS)]
        )
        stock_data.main()
        result = json.loads(capsys.readouterr().out)
        assert result["total_stocks"] == 201
        assert [row["symbol"] for row in result["rows"]] == [str(code) for code in range(600003, end_code)]
        assert [params["offset"] for _, params in fake.calls if "offset" in params] == offsets
        assert result.get("truncated", False) == (scan_cap == 200)

    @pytest.mark.parametrize(
        ("last_page", "error"),
        [
            ({"code": -1, "data": None}, "Tencent rank page unavailable"),
            ({"data": {"total": 200}}, "invalid Tencent rank page"),
            ({"data": {"total": 201, "rank_list": []}}, "Tencent rank page ended before the reported total"),
            (
                {"data": {"total": 202, "rank_list": [{"code": "sh600200", "zsz": "99"}]}},
                "Tencent rank page ended before the reported total",
            ),
            ({"data": {"rank_list": []}}, None),
        ],
        ids=["provider-error", "malformed", "premature-empty", "premature-short", "valid-empty"],
    )
    def test_tencent_cli_distinguishes_failed_last_page_from_empty(self, monkeypatch, capsys, last_page, error):
        from tools import stock_data

        feed = [{"code": f"sh{600000 + i}", "zsz": "99"} for i in range(200)]
        fake = FakeEastmoney(
            xuangu={"result": None},
            getBoardRankList=lambda params: (
                {"data": {"total": len(feed), "rank_list": feed}} if params["offset"] == 0 else last_page
            ),
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            sys, "argv", ["stock_data.py", "market_snapshot", "--market", "A", "--filters", json.dumps(self.FILTERS)]
        )
        if error:
            with pytest.raises(SystemExit) as exc:
                stock_data.main()
            assert exc.value.code == 1
            assert error in json.loads(capsys.readouterr().out)["error"]
        else:
            stock_data.main()
            result = json.loads(capsys.readouterr().out)
            assert result["total_stocks"] == len(result["rows"]) == 200
            assert not result.get("truncated")
        assert [params["offset"] for _, params in fake.calls if "offset" in params] == [0, 200]

    def test_tencent_cli_remembers_largest_total_across_pages(self, monkeypatch, capsys):
        from tools import stock_data

        feed = [{"code": f"sh{600000 + i}", "zsz": "99"} for i in range(400)]
        fake = FakeEastmoney(
            xuangu={"result": None},
            getBoardRankList=lambda params: {
                "data": {
                    "total": 600 if params["offset"] == 0 else 400,
                    "rank_list": feed[params["offset"] : params["offset"] + params["count"]],
                }
            },
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "market_snapshot", "--market", "A"])
        with pytest.raises(SystemExit) as exc:
            stock_data.main()
        assert exc.value.code == 1
        assert "Tencent rank page ended before the reported total" in json.loads(capsys.readouterr().out)["error"]

    @pytest.mark.parametrize(
        ("caps", "exit_code"),
        [(["--", "nan", "inf"], 1), (["40"], 0), (["--", "40"], 0)],
        ids=["all-unusable", "all-below-floor", "unusable-before-below-floor"],
    )
    def test_tencent_cli_distinguishes_unavailable_caps_from_no_matches(self, monkeypatch, capsys, caps, exit_code):
        from tools import stock_data

        feed = [{"code": f"sh{600000 + i}", "zsz": cap} for i, cap in enumerate(caps)]
        fake = FakeEastmoney(
            xuangu={"result": None}, getBoardRankList={"data": {"total": len(feed), "rank_list": feed}}
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr("_stock_providers._disk_cache_get", lambda _key: None)
        monkeypatch.setattr("_stock_providers._disk_cache_set", lambda _key, _value: None)
        monkeypatch.setattr(
            sys, "argv", ["stock_data.py", "market_snapshot", "--market", "A", "--filters", json.dumps(self.FILTERS)]
        )
        if exit_code:
            with pytest.raises(SystemExit) as exc:
                stock_data.main()
            assert exc.value.code == exit_code
            result = json.loads(capsys.readouterr().out)
            assert "Tencent rank returned no usable market caps" in result["error"]
        else:
            assert stock_data.main() is None
            result = json.loads(capsys.readouterr().out)
            assert result == {"market": "A", "total_stocks": len(feed), "rows": [], "source": "Tencent"}

    @pytest.mark.parametrize(
        ("market", "code", "symbol"), [("HK", "700", "00700.HK"), ("US", "BRK_B", "BRK-B"), ("US", "AAPL", "AAPL")]
    )
    def test_hk_us_walk_largest_caps_only(self, monkeypatch, market, code, symbol):
        def clist(params):
            assert params["fid"] == "f20" and params["po"] == 1
            big = {"f12": code, "f14": "x", "f2": 10, "f20": 6e9, "f9": 12, "f23": 2, "f8": 0.1}
            return {"data": {"total": 4000, "diff": [big] * 100 if params["pn"] == 1 else [big | {"f20": 1e9}]}}

        fake = FakeEastmoney(clist=clist)
        monkeypatch.setattr("_stock_providers._get_json", fake)
        total, rows = _snapshot_clist(market, 5e9)
        assert total == 4000 and len(rows) == 100 and len(fake.calls) == 2
        assert rows[0]["symbol"] == symbol and rows[0]["pe_basis"] == "unknown"
        assert "turnover_rate" not in rows[0] and ("pb" in rows[0]) == (market == "HK")

    @pytest.mark.parametrize(("market", "code", "symbol"), [("HK", "700", "00700.HK"), ("US", "BRK.B", "BRK-B")])
    def test_tradingview_leg_matches_clist_columns(self, monkeypatch, market, code, symbol):
        calls = []

        def post(url, json, timeout):
            calls.append((url, json))
            values = {"name": code, "description": "x", "close": 10, "price_earnings_ttm": 12}
            values |= {"price_book_fq": 2, "market_cap_basic": 6e9}
            item = {"d": [values.get(col) for col in json["columns"]]}
            small = {"d": [1e9 if col == "market_cap_basic" else values.get(col) for col in json["columns"]]}
            data = [item] * 1000 if len(calls) == 1 else [item] * 5 + [small]
            return MagicMock(json=lambda: {"totalCount": 4000, "data": data})

        monkeypatch.setattr("requests.post", post)
        from tools import stock_data

        total, rows = stock_data._snapshot_tradingview(market, 5e9)
        assert total == 4000 and len(rows) == 1005 and calls[1][1]["range"] == [1000, 2000]
        assert calls[0][1]["sort"] == {"sortBy": "market_cap_basic", "sortOrder": "desc"}
        filters = {f["left"]: f["right"] for f in calls[0][1]["filter"]}
        assert filters == (
            {"type": "stock", "currency": "HKD"} if market == "HK" else {"type": "stock", "is_primary": True}
        )
        assert rows[0]["symbol"] == symbol and rows[0]["market_cap"] == 6e9 and rows[0]["pe"] == 12
        assert ("pb" in rows[0]) == (market == "HK")

    def test_cli_falls_back_to_tradingview(self, monkeypatch):
        from tools import stock_data

        monkeypatch.setattr("_stock_providers._disk_cache_get", lambda key: None)
        monkeypatch.setattr("_stock_providers._disk_cache_set", lambda key, value: None)
        monkeypatch.setattr(stock_data, "_snapshot_clist", MagicMock(side_effect=ConnectionError("502")))
        monkeypatch.setattr(stock_data, "_snapshot_tradingview", lambda market, floor: (7502, [{"symbol": "AAPL"}]))
        result = stock_data.cmd_market_snapshot(Namespace(market="US", filters="{}"))
        assert result["total_stocks"] == 7502 and result["rows"] == [{"symbol": "AAPL"}]

    def test_cli_falls_back_to_tencent_and_flags_truncation(self, monkeypatch):
        from tools import stock_data

        monkeypatch.setattr("_stock_providers._disk_cache_get", lambda key: None)
        monkeypatch.setattr("_stock_providers._disk_cache_set", lambda key, value: None)
        monkeypatch.setattr(stock_data, "_snapshot_xuangu", MagicMock(side_effect=ConnectionError("blocked")))
        rows = [{"symbol": "601398"}] * stock_data._SNAPSHOT_MAX_ROWS
        monkeypatch.setattr(stock_data, "_snapshot_tencent", lambda filters: (5580, rows))
        result = stock_data.cmd_market_snapshot(Namespace(market="A", filters=json.dumps(self.FILTERS)))
        assert result["total_stocks"] == 5580 and result["truncated"] is True

    @pytest.mark.parametrize(
        "eastmoney_rows",
        [
            [],
            [{"f12": "00700", "f20": 6e9, "f2": 10}],
            [{"f12": None, "f20": 6e9, "f2": 10, "f9": 12, "f23": 2}],
            [{"f12": "", "f20": 6e9, "f2": 10, "f9": 12, "f23": 2}],
            [{"f12": "00700", "f20": 6e9, "f9": 12, "f23": 2}],
        ],
    )
    def test_hk_snapshot_recovers_when_eastmoney_returns_unusable_rows(self, monkeypatch, eastmoney_rows):
        from tools import stock_data

        fake = FakeEastmoney(clist={"data": {"total": len(eastmoney_rows), "diff": eastmoney_rows}})
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            "requests.post",
            lambda url, json, timeout: MagicMock(
                json=lambda: {"totalCount": 1, "data": [{"d": ["700", "Tencent", 10, 1, 200, 2000, 12, 2, 6e9]}]}
            ),
        )
        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters='{"market_cap_min": 5000000000}'))
        assert [(r["symbol"], r["pe"], r["pb"]) for r in result["rows"]] == [("00700.HK", 12, 2)]
        assert result["source"] == "TradingView"

    @pytest.mark.parametrize("provider", ["Eastmoney", "TradingView"])
    @pytest.mark.parametrize("total_drift", [False, True])
    def test_hk_snapshot_rejects_a_missing_later_page(self, monkeypatch, provider, total_drift):
        from tools import stock_data

        def clist(params):
            if provider == "TradingView":
                return {"data": None}
            ranked = [{"f12": str(code), "f2": 10, "f20": 6e9, "f9": 12, "f23": 2} for code in range(1, 101)]
            first = params["pn"] == 1
            return {"data": {"total": 100 if total_drift and not first else 101, "diff": ranked if first else []}}

        def scan(region, body):
            item = {"d": ["700", "Tencent", 10, 1, 200, 2000, 12, 2, 6e9, None]}
            if provider == "Eastmoney":
                return {"totalCount": 1, "data": [item]}
            first = body["range"][0] == 0
            ranked = [{"d": [str(code), *item["d"][1:]]} for code in range(1, 1001)]
            return {"totalCount": 1000 if total_drift and not first else 1001, "data": ranked if first else []}

        monkeypatch.setattr("_stock_providers._get_json", FakeEastmoney(clist=clist))
        monkeypatch.setattr("_stock_providers._tradingview_scan", scan)
        monkeypatch.setattr(
            stock_data,
            "_snapshot_hk_tencent",
            lambda floor: (1, [{"price": 10, "pe": 12, "pb": 2, "symbol": "00700.HK"}]),
        )
        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters='{"market_cap_min": 5000000000}'))
        assert result["source"] == ("TradingView" if provider == "Eastmoney" else "Tencent")
        assert [r["symbol"] for r in result["rows"]] == ["00700.HK"]

    def test_hk_snapshot_falls_back_when_one_symbol_appears_on_multiple_pages(self, monkeypatch):
        from tools import stock_data

        ranked = [{"f12": str(code), "f2": 10, "f20": 6e9, "f9": 12, "f23": 2} for code in range(1, 101)]
        fake = FakeEastmoney(
            clist=lambda params: {"data": {"total": 101, "diff": ranked if params["pn"] == 1 else ranked[-1:]}}
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            "_stock_providers._tradingview_scan",
            lambda *a: {"totalCount": 1, "data": [{"d": ["700", "Tencent", 10, 1, 200, 2000, 12, 2, 6e9]}]},
        )
        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters="{}"))
        assert result["source"] == "TradingView"
        assert [r["symbol"] for r in result["rows"]] == ["00700.HK"]

    @pytest.mark.parametrize(("ttm", "pe", "basis"), [(12, 12, "ttm"), (0, 18, "unknown")])
    def test_hk_snapshot_uses_eastmoney_ttm_and_preserves_valid_empty_screen(self, monkeypatch, ttm, pe, basis):
        from tools import stock_data

        row = {"f12": "00005", "f2": 10, "f20": 6e9, "f115": ttm, "f9": 18, "f23": 2, "f133": 4.55}
        monkeypatch.setattr("_stock_providers._get_json", FakeEastmoney(clist={"data": {"total": 1, "diff": [row]}}))
        backup = MagicMock(side_effect=AssertionError("fallback shouldn't run"))
        monkeypatch.setattr("requests.post", backup)

        snapshot = stock_data.cmd_market_snapshot(Namespace(market="HK", filters="{}"))
        assert snapshot["source"] == "Eastmoney"
        result = snapshot["rows"][0]
        assert (result["pe"], result["pe_basis"], result["pb"], result["dividend_yield"]) == (pe, basis, 2, 4.55)
        snapshot = stock_data.cmd_market_snapshot(Namespace(market="HK", filters='{"market_cap_min": 7000000000}'))
        assert snapshot["rows"] == [] and snapshot["total_stocks"] == 1
        backup.assert_not_called()

    def test_hk_snapshot_masks_invalid_prices_alongside_valid_quotes(self, monkeypatch):
        from tools import stock_data

        row = {"f12": "00005", "f2": 10, "f20": 6e9, "f9": 12, "f23": 2}
        rows = [row, row | {"f12": "00700", "f2": 0}, row | {"f12": "00939", "f2": -1}]
        monkeypatch.setattr(
            "_stock_providers._get_json", FakeEastmoney(clist={"data": {"total": len(rows), "diff": rows}})
        )
        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters="{}"))
        assert result["source"] == "Eastmoney"
        assert [(r["symbol"], r["price"]) for r in result["rows"]] == [
            ("00005.HK", 10),
            ("00700.HK", None),
            ("00939.HK", None),
        ]

    def test_hk_snapshot_falls_back_to_tencent_batch(self, monkeypatch):
        from io import BytesIO

        import pandas as pd

        from tools import stock_data

        listing = BytesIO()
        pd.DataFrame(
            [("00700", "Equity", "HKD"), ("00001", "Equity", "HKD"), ("03000", "Exchange Traded Products", "HKD")],
            columns=["Stock Code", "Category", "Trading Currency"],
        ).to_excel(listing, startrow=2, index=False)

        def quote(code, cap, pe, pb):
            fields = [""] * 60
            fields[1], fields[2], fields[3], fields[6] = "腾讯控股", code, "300", "2000"
            fields[37], fields[39], fields[44], fields[45] = "600000", "25", "20", cap
            fields[47], fields[57], fields[58] = "4.85", pe, pb
            return f'v_hk{code}="{"~".join(fields)}";'

        def get(url, **kwargs):
            if url.endswith("ListOfSecurities.xlsx"):
                return MagicMock(content=listing.getvalue())
            assert url == "https://qt.gtimg.cn/q=hk00001,hk00700"
            return MagicMock(
                content=(quote("00001", "100", "0", "0") + "\n" + quote("00700", "600.50", "16.90", "2.51")).encode(
                    "gbk"
                )
            )

        def blocked(_):
            raise ConnectionError("rate limited")

        monkeypatch.setattr("_stock_providers._get_json", FakeEastmoney(clist=blocked))
        monkeypatch.setattr("requests.get", get)
        monkeypatch.setattr("requests.post", MagicMock(side_effect=ConnectionError("blocked")))
        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters='{"market_cap_min": 5000000000}'))
        assert [(r["symbol"], r["pe"], r["pb"], r["market_cap"], r["turnover"]) for r in result["rows"]] == [
            ("00700.HK", 16.9, 2.51, 60.05e9, 600000),
            ("00001.HK", None, None, 10e9, 600000),
        ]
        assert result["rows"][0]["pe_basis"] == "ttm" and result["rows"][0]["dividend_yield"] == 4.85
        assert result["source"] == "Tencent"

    @pytest.mark.parametrize("empty", [b'v_pv_none_match="1";', b"<!doctype html>Upstream temporarily unavailable"])
    def test_hk_tencent_snapshot_only_accepts_recognized_empty_quote_batches(self, monkeypatch, empty):
        from tools import stock_data

        symbols = [f"{i:05d}.HK" for i in range(1, 61)] + ["00700.HK"]
        monkeypatch.setattr(stock_data, "_hkex_equity_symbols", lambda: symbols)
        blocked = MagicMock(side_effect=ConnectionError("other providers unavailable"))
        monkeypatch.setattr("_stock_providers._em_clist", blocked)
        monkeypatch.setattr("_stock_providers._tradingview_scan", blocked)
        fields = [""] * 60
        fields[2], fields[3], fields[45], fields[57], fields[58] = "00700", "300", "600", "12", "2"
        quote = f'v_hk00700="{"~".join(fields)}";'.encode("gbk")
        monkeypatch.setattr("_stock_providers._tencent_raw", lambda codes: quote if codes == "hk00700" else empty)

        result = stock_data.cmd_market_snapshot(Namespace(market="HK", filters="{}"))
        if empty.startswith(b"v_pv_none_match"):
            assert result["source"] == "Tencent" and [r["symbol"] for r in result["rows"]] == ["00700.HK"]
        else:
            assert "invalid Tencent batch quote response" in result["error"]

    def test_cli_error_is_clean(self, monkeypatch):
        from tools import stock_data

        monkeypatch.setattr(stock_data, "_snapshot_clist", MagicMock(side_effect=ConnectionError("reset by peer")))
        monkeypatch.setattr(stock_data, "_snapshot_tradingview", MagicMock(side_effect=ConnectionError("blocked")))
        result = stock_data.cmd_market_snapshot(Namespace(market="US", filters="{}"))
        assert result["error"].startswith("US snapshot unavailable") and "reset by peer" in result["error"]


class TestMarketStats:
    @pytest.fixture(autouse=True)
    def _offline_tencent_indices(self, monkeypatch):
        monkeypatch.setattr(
            "_stock_providers._cn_indices_tencent",
            MagicMock(side_effect=ConnectionError("tencent offline")),
        )

    def test_a_share_breadth_from_distribution(self, monkeypatch):
        fenbu = {"data": {"qdate": 20261117, "fenbu": [{"11": 3}, {"2": 2}, {"0": 2}, {"-1": 9}, {"-11": 1}]}}
        pool = {"data": {"tc": 3, "pool": [{"c": "002451", "n": "摩恩电气", "zdp": 10.030863}]}}
        changes = [10.0] * 5 + [0.0] * 2 + [None] * 3 + [-1.0] * 10  # three unquoted rows rank mid-list
        fake = FakeEastmoney(
            ZDFenBu=fenbu,
            ZTPool=pool,
            DTPool={"data": None},
            **{"ulist.np": {"data": {"diff": [{"f6": 1e11}, {"f6": 2e11}, {"f6": 1e9}]}}, "clist": _ranked(changes)},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        stats = cmd_market_stats(Namespace(market="A"))
        assert (stats["up_count"], stats["down_count"], stats["flat_count"], stats["total_stocks"]) == (5, 10, 2, 17)
        assert (stats["limit_up_count"], stats["limit_down_count"]) == (3, 1)
        assert stats["trade_date"] == "2026-11-17"
        assert stats["median_change_pct"] == -1.0 and stats["avg_change_pct"] is None
        assert stats["total_turnover"] == 3.01e11
        assert stats["limit_up_samples"] == [{"symbol": "002451", "name": "摩恩电气", "change_pct": 10.03}]
        assert stats["limit_down_samples"] == []
        assert "warnings" not in stats  # A successful empty sample response is not an outage.
        assert next(p for u, p in fake.calls if "ZTPool" in u)["date"] == "20261117"
        assert len(fake.calls) == 7

    def test_a_share_cli_keeps_breadth_and_other_fields_when_limit_samples_fail(self, monkeypatch, capsys):
        from tools import stock_data

        def unavailable(_):
            raise ConnectionError("limit-up samples unavailable")

        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": "20261211", "fenbu": [{"11": 1}, {"0": 1}, {"-11": 1}]}},
            ZTPool=unavailable,
            DTPool={"data": {"pool": [{"c": "600001", "n": "Falling", "zdp": -10.0}]}},
            **{"ulist.np": {"data": {"diff": [{"f6": 10}, {"f6": 20}, {"f6": 30}]}}, "clist": _ranked([10, 0, -10])},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "market_stats", "--market", "A"])
        no_legu = MagicMock(stock_market_activity_legu=MagicMock(return_value=None))
        with patch.dict(sys.modules, {"akshare": no_legu}):
            stock_data.main()
        stats = json.loads(capsys.readouterr().out)
        assert stats["source"] == "eastmoney"
        assert (stats["up_count"], stats["down_count"], stats["flat_count"]) == (1, 1, 1)
        assert stats["median_change_pct"] == 0 and stats["total_turnover"] == 60
        assert stats["limit_up_samples"] == []
        assert stats["limit_down_samples"] == [{"symbol": "600001", "name": "Falling", "change_pct": -10.0}]
        assert stats["warnings"] == ["limit_up_samples unavailable"]

    @pytest.mark.parametrize("turnover_issue", [None, "malformed-row", "provider-error"])
    @pytest.mark.parametrize("rank_issue", ["status", "empty", "short", "rows", "null-total"])
    def test_a_share_cli_discloses_bad_auxiliary_payloads(self, monkeypatch, capsys, turnover_issue, rank_issue):
        from tools import stock_data

        failure = {"rc": 1, "data": None}
        bad_samples = failure if rank_issue == "status" else {"rc": 0, "data": {"tc": 1, "pool": []}}
        ranked = _ranked([10, 8, -10])

        def response(params):
            if params["pz"] == 1:
                if rank_issue == "short":
                    return {"data": {"total": 3, "diff": [{"f3": "NaN"}]}}
                if rank_issue == "rows":
                    return {"data": {"total": 3, "diff": [{"f3": 432.1}, {"f3": 5.0}]}}
                return failure
            if not params["po"]:
                return ranked(params)
            if rank_issue == "status":
                return failure
            if rank_issue == "null-total":
                return {"data": {"total": None, "diff": None}}
            rows = [{"f12": "600001", "f3": 10}] if rank_issue == "short" else []
            if rank_issue == "rows":
                rows = [{"f3": "NaN"}, {"f12": "600002", "f3": 8}, {"f12": "600003", "f3": -10}]
            return {"data": {"total": 3, "diff": rows}}

        turnover = [None if turnover_issue == "malformed-row" else {"f6": 1}, {"f6": 1}, {"f6": 1}]
        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": "20261211", "fenbu": [{"11": 1}, {"2": 1}, {"-11": 1}]}},
            ZTPool=bad_samples,
            DTPool={"rc": 0, "data": {"tc": 0, "pool": []}},
            **{
                "ulist.np": {"rc": 1 if turnover_issue == "provider-error" else 0, "data": {"diff": turnover}},
                "clist": response,
            },
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "market_stats"])
        no_legu = MagicMock(stock_market_activity_legu=MagicMock(return_value=None))
        with patch.dict(sys.modules, {"akshare": no_legu}):
            stock_data.main()
        stats = json.loads(capsys.readouterr().out)
        assert (stats["source"], stats["trade_date"], stats["up_count"], stats["down_count"]) == (
            "eastmoney",
            "2026-12-11",
            2,
            1,
        )
        assert stats["total_turnover"] == (None if turnover_issue else 3.0)
        assert stats["median_change_pct"] is None and stats["top5_gainers"] == []
        assert stats["top5_losers"] and stats["limit_up_samples"] == stats["limit_down_samples"] == []
        expected = {"top5_gainers unavailable", "limit_up_samples unavailable", "median_change_pct unavailable"}
        if turnover_issue:
            expected.add("total_turnover unavailable")
        assert set(stats["warnings"]) == expected

    def test_unquoted_a_share_rank_keeps_usable_movers(self, monkeypatch):
        fake = FakeEastmoney(
            ZDFenBu={"data": {"fenbu": [{"2": 1}, {"0": 1}, {"-2": 1}]}},
            clist=_ranked([10.0, None, -10.0]),
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        result = cmd_market_stats(Namespace(market="A"))
        assert [row["change_pct"] for row in result["top5_gainers"]] == [10.0, None, -10.0]
        assert "top5_gainers unavailable" not in result["warnings"]

    def test_flat_median_survives_failed_auxiliary_rank_reads(self, monkeypatch):
        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": "20261211", "fenbu": [{"1": 1}, {"0": 3}, {"-1": 1}]}},
            clist={"rc": 1, "data": None},
            ZTPool={"data": {"pool": []}},
            DTPool={"data": {"pool": []}},
            **{"ulist.np": {"data": {"diff": [{"f6": 1}] * 3}}},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        result = cmd_market_stats(Namespace(market="A"))
        assert result["median_change_pct"] == 0
        assert set(result["warnings"]) == {"top5_gainers unavailable", "top5_losers unavailable"}

    def test_a_share_auxiliary_fields_fall_back_to_tencent(self, monkeypatch):

        def disconnected(_):
            raise ConnectionError("Remote end closed connection without response")

        ranked_rows = [
            {"code": "sh688815", "name": "N新股", "zdf": "120.50"},
            {"code": "sz300340", "name": "科恒股份", "zdf": "20.03"},
            {"code": "sh600001", "name": "上涨三", "zdf": "5.12"},
            {"code": "sz000001", "name": "中位股", "zdf": "-2.47"},
            {"code": "bj920001", "name": "下跌三", "zdf": "-5.50"},
            {"code": "sz300056", "name": "中创环保", "zdf": "-19.30"},
            {"code": "sh688033", "name": "*ST天宜", "zdf": "-20.00"},
        ]

        def tencent_rank(params):
            assert params["board_code"] == "aStock" and params["sort_type"] == "priceRatio"
            ordered = ranked_rows if params["direct"] == "down" else list(reversed(ranked_rows))
            offset, count = params["offset"], params["count"]
            return {"code": 0, "data": {"total": len(ordered), "rank_list": ordered[offset : offset + count]}}

        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": 20261225, "fenbu": [{"11": 2}, {"2": 1}, {"-1": 3}, {"-11": 1}]}},
            ZTPool={"data": {"tc": 1, "pool": [{"c": "300340", "n": "科恒股份", "zdp": 20.03}]}},
            DTPool={"data": {"tc": 1, "pool": [{"c": "688033", "n": "*ST天宜", "zdp": -20.0}]}},
            **{"ulist.np": disconnected, "clist": disconnected, "getBoardRankList": tencent_rank},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            "_stock_providers._cn_indices_tencent",
            lambda codes: {
                "sh000001": {"turnover": 3.8e11, "data_as_of": "2026-12-25T14:15:00+08:00"},
                "sz399001": {"turnover": 4.8e11, "data_as_of": "2026-12-25T14:15:00+08:00"},
                "bj899050": {"turnover": 6.0e9, "data_as_of": "2026-12-25T14:15:00+08:00"},
            },
        )

        stats = cmd_market_stats(Namespace(market="A"))
        assert stats["source"] == "eastmoney+tencent" and stats["trade_date"] == "2026-12-25"
        assert (stats["up_count"], stats["down_count"], stats["flat_count"], stats["total_stocks"]) == (3, 4, 0, 7)
        assert stats["total_turnover"] == 8.66e11
        assert stats["median_change_pct"] == -2.47
        assert stats["top5_gainers"][:2] == [
            {"symbol": "688815", "name": "N新股", "change_pct": 120.5},
            {"symbol": "300340", "name": "科恒股份", "change_pct": 20.03},
        ]
        # Losers keep the least-negative-first order matching Eastmoney.
        assert stats["top5_losers"][-2:] == [
            {"symbol": "300056", "name": "中创环保", "change_pct": -19.3},
            {"symbol": "688033", "name": "*ST天宜", "change_pct": -20.0},
        ]
        assert "warnings" not in stats

    @pytest.mark.parametrize(
        ("sz_as_of", "expected_turnover", "expected_source", "warning_parts"),
        [
            (
                "2026-12-25T09:30:00+08:00",
                None,
                "eastmoney",
                ("total_turnover unavailable", "2026-12-24", "2026-12-25", "do not match"),
            ),
            (
                None,
                None,
                "eastmoney",
                ("total_turnover unavailable", "trade date unknown"),
            ),
            (
                "2026-12-24T15:00:00+08:00",
                8.66e11,
                "eastmoney+tencent",
                (),
            ),
        ],
    )
    def test_a_share_tencent_turnover_checks_trade_date_and_marks_source(
        self, monkeypatch, sz_as_of, expected_turnover, expected_source, warning_parts
    ):

        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": 20261224, "fenbu": [{"2": 1}, {"0": 1}, {"-2": 1}]}},
            ZTPool={"data": {"tc": 0, "pool": []}},
            DTPool={"data": {"tc": 0, "pool": []}},
            **{"ulist.np": {"rc": 1, "data": None}, "clist": _ranked([2.0, 0.0, -2.0])},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            "_stock_providers._cn_indices_tencent",
            lambda codes: {
                "sh000001": {"turnover": 3.8e11, "data_as_of": "2026-12-24T15:00:00+08:00"},
                "sz399001": {"turnover": 4.8e11, "data_as_of": sz_as_of},
                "bj899050": {"turnover": 6.0e9, "data_as_of": "2026-12-24T15:00:00+08:00"},
            },
        )

        stats = cmd_market_stats(Namespace(market="A"))
        assert stats["trade_date"] == "2026-12-24"
        assert stats["total_turnover"] == expected_turnover
        assert stats["source"] == expected_source
        if warning_parts:
            assert len(stats["warnings"]) == 1
            for part in warning_parts:
                assert part in stats["warnings"][0]
        else:
            assert "warnings" not in stats

    def test_a_share_tencent_turnover_requires_all_three_indices(self, monkeypatch):

        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": 20261225, "fenbu": [{"2": 1}, {"0": 1}, {"-2": 1}]}},
            ZTPool={"data": {"tc": 0, "pool": []}},
            DTPool={"data": {"tc": 0, "pool": []}},
            **{"ulist.np": {"rc": 1, "data": None}, "clist": _ranked([2.0, 0.0, -2.0])},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        monkeypatch.setattr(
            "_stock_providers._cn_indices_tencent",
            lambda codes: {"sh000001": {"turnover": 3.8e11}, "sz399001": {"turnover": 4.8e11}},
        )

        stats = cmd_market_stats(Namespace(market="A"))
        assert stats["total_turnover"] is None
        assert stats["warnings"] == ["total_turnover unavailable"]

    def test_a_share_tencent_median_rejects_midpoint_drift_and_keeps_warning(self, monkeypatch):

        rows = [
            {"code": "sh600001", "name": "A", "zdf": "5.0"},
            {"code": "sh600002", "name": "B", "zdf": "1.0"},
            {"code": "sh600003", "name": "C", "zdf": "-1.0"},
            {"code": "sh600004", "name": "D", "zdf": "-2.0"},
            {"code": "sh600005", "name": "E", "zdf": "-5.0"},
        ]

        def tencent_rank(params):
            ordered = rows if params["direct"] == "down" else list(reversed(rows))
            offset, count = params["offset"], params["count"]
            # Midpoint query reports a shifted total whose midpoint no longer matches offset.
            total = len(ordered) + 4 if count == 1 else len(ordered)
            return {"code": 0, "data": {"total": total, "rank_list": ordered[offset : offset + count]}}

        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": 20261225, "fenbu": [{"2": 2}, {"-2": 3}]}},
            ZTPool={"data": {"tc": 0, "pool": []}},
            DTPool={"data": {"tc": 0, "pool": []}},
            **{
                "ulist.np": {"data": {"diff": [{"f6": 10}, {"f6": 20}, {"f6": 30}]}},
                "clist": {"rc": 1, "data": None},
                "getBoardRankList": tencent_rank,
            },
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        stats = cmd_market_stats(Namespace(market="A"))
        assert stats["median_change_pct"] is None
        assert stats["warnings"] == ["median_change_pct unavailable"]

    def test_a_share_zero_breadth_preserves_missing_median_warning(self, monkeypatch):
        fake = FakeEastmoney(
            ZDFenBu={"data": {"qdate": 20261225, "fenbu": [{"0": 0}]}},
            ZTPool={"data": {"tc": 0, "pool": []}},
            DTPool={"data": {"tc": 0, "pool": []}},
            **{"ulist.np": {"data": {"diff": [{"f6": 10}, {"f6": 20}, {"f6": 30}]}}, "clist": _ranked([])},
        )
        monkeypatch.setattr("_stock_providers._get_json", fake)
        stats = cmd_market_stats(Namespace(market="A"))
        assert stats["median_change_pct"] is None
        assert "median_change_pct unavailable" in stats["warnings"]

    @pytest.mark.parametrize("market", ["HK", "US"])
    def test_hk_us_breadth_by_binary_search(self, monkeypatch, market):
        changes = [3.0] * 300 + [None] * 50 + [0.0] * 20 + [-2.0] * 630
        fake = FakeEastmoney(clist=_ranked(changes))
        monkeypatch.setattr("_stock_providers._get_json", fake)
        stats = cmd_market_stats(Namespace(market=market))
        assert (stats["up_count"], stats["down_count"], stats["flat_count"], stats["total_stocks"]) == (
            300,
            630,
            70,
            1000,
        )
        assert stats["median_change_pct"] == -2.0
        assert stats["limit_up_count"] is None and stats["total_turnover"] is None and stats["market"] == market
        assert stats["top5_losers"][-1]["change_pct"] == -2.0 and stats["top5_gainers"][0]["change_pct"] == 3.0
        assert len(fake.calls) < 30  # two binary searches over 1000 ranks, not 10 full pages

    def test_provider_failure_is_clean_error(self, monkeypatch):
        """Both eastmoney and the legu fallback failing yields an aggregated error."""
        monkeypatch.setattr("_stock_providers._get_json", MagicMock(side_effect=ConnectionError("blocked")))
        mock_ak = MagicMock()
        mock_ak.stock_market_activity_legu.side_effect = ConnectionError("legu blocked")
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = cmd_market_stats(Namespace(market="A"))
        assert "blocked" in result["error"] and "legu" in result["error"]

    @pytest.mark.parametrize(
        ("provider_date", "trade_date"), [("统计日期：2026-12-10 15:00:00", "2026-12-10"), ("未知", None)]
    )
    @pytest.mark.parametrize("provider_error_with_data", [False, True])
    def test_a_share_falls_back_to_legu_when_eastmoney_fails(
        self, monkeypatch, provider_date, trade_date, provider_error_with_data
    ):
        """Issue #115: eastmoney breadth failure degrades to legu up/down/limit counts."""
        import pandas as pd

        failing_fetch = MagicMock(side_effect=ConnectionError("blocked"))
        if provider_error_with_data:
            failing_fetch = FakeEastmoney(ZDFenBu={"rc": 1, "data": {"qdate": "20261210", "fenbu": [{"1": 42}]}})
        monkeypatch.setattr("_stock_providers._get_json", failing_fetch)
        legu = pd.DataFrame(
            [
                {"item": "上涨", "value": 4362.0},
                {"item": "下跌", "value": 747.0},
                {"item": "平盘", "value": 113.0},
                {"item": "涨停", "value": 62.0},
                {"item": "跌停", "value": 6.0},
                {"item": "统计日期", "value": provider_date},
            ]
        )
        mock_ak = MagicMock()
        mock_ak.stock_market_activity_legu.return_value = legu
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            stats = cmd_market_stats(Namespace(market="A"))
        assert stats["source"] == "legu" and stats["trade_date"] == trade_date
        assert (stats["up_count"], stats["down_count"], stats["flat_count"]) == (4362, 747, 113)
        assert (stats["limit_up_count"], stats["limit_down_count"]) == (62, 6)
        assert stats["total_stocks"] == 4362 + 747 + 113
        assert stats["median_change_pct"] is None and stats["total_turnover"] is None
        assert "limit_up_samples" in " ".join(stats["warnings"])

    @pytest.mark.parametrize("bad_rank", [None, {}, {"f3": None}, {"f3": "unavailable"}, "status"])
    def test_hk_breadth_does_not_count_invalid_rank_responses_as_flat(self, monkeypatch, bad_rank):
        def eastmoney(params):
            if params["pz"] == 5:
                return _ranked([2, 1, -1, -2, -3])(params)
            if bad_rank == "status":
                return {"rc": 1, "data": {"total": 5, "diff": [{"f3": 2}]}}
            return {"data": None if bad_rank is None else {"total": 5, "diff": [bad_rank]}}

        def scan(region, body):
            operation = body["filter"][-1]["operation"]
            rows = {"greater": [1, 2], "equal": [0], "less": [-2, -1]}[operation]
            return {
                "totalCount": len(rows),
                "data": [{"d": [str(i + 1), "Stock", value]} for i, value in enumerate(rows)],
            }

        monkeypatch.setattr("_stock_providers._get_json", FakeEastmoney(clist=eastmoney))
        monkeypatch.setattr("_stock_providers._tradingview_scan", scan)
        stats = cmd_market_stats(Namespace(market="HK"))
        assert (stats["source"], stats["up_count"], stats["down_count"], stats["flat_count"]) == (
            "tradingview_rank",
            2,
            2,
            1,
        )

    @pytest.mark.parametrize(
        ("changes", "median", "expected_calls"),
        [
            (list(range(-4, 10)), 3, 4),
            (list(range(-9, 3)), -3, 4),
            ([-1, 0, 0, 0, 1, 2], 0, 3),
        ],
    )
    @pytest.mark.parametrize("malformed_symbol", [False, True])
    def test_hk_stats_fall_back_to_tradingview_rank_queries(
        self, monkeypatch, changes, median, expected_calls, malformed_symbol
    ):
        primary = (
            FakeEastmoney(clist={"data": {"total": 1, "diff": [{"f12": None, "f3": 1.25}]}})
            if malformed_symbol
            else MagicMock(side_effect=ConnectionError("rate limited"))
        )
        monkeypatch.setattr("_stock_providers._get_json", primary)
        calls = []
        listings = [(i, change) for i, change in enumerate([None, *changes], 1)]
        predicates = {"greater": lambda v: v > 0, "less": lambda v: v < 0, "equal": lambda v: v == 0}

        def post(url, json, timeout):
            assert url == "https://scanner.tradingview.com/hongkong/scan"
            filters = {item["left"]: item for item in json["filter"]}
            assert filters["type"]["right"] == "stock" and filters["currency"]["right"] == "HKD"
            pred = predicates[filters["change"]["operation"]]
            matched = [(i, v) for i, v in listings if v is not None and pred(v)]
            matched.sort(key=lambda item: item[1], reverse=json["sort"]["sortOrder"] == "desc")
            offset, end = json["range"]
            assert end - offset <= 5
            calls.append(json)
            return MagicMock(
                json=lambda: {
                    "totalCount": len(matched),
                    "data": [{"d": [str(i), f"Stock {i}", v]} for i, v in matched[offset:end]],
                }
            )

        monkeypatch.setattr("requests.post", post)
        stats = cmd_market_stats(Namespace(market="HK"))
        assert "error" not in stats, stats
        assert stats["total_stocks"] == len(changes)  # The unquoted listing does not count as unchanged.
        assert stats["up_count"] == sum(v > 0 for v in changes)
        assert stats["down_count"] == sum(v < 0 for v in changes)
        assert stats["flat_count"] == changes.count(0)
        assert stats["median_change_pct"] == median
        assert stats["source"] == "tradingview_rank" and stats["turnover_currency"] == "HKD"
        assert stats["avg_change_pct"] is None and stats["total_turnover"] is None
        assert [row["change_pct"] for row in stats["top5_gainers"]] == sorted(
            (v for v in changes if v > 0), reverse=True
        )[:5]
        assert [row["change_pct"] for row in stats["top5_losers"]] == sorted(v for v in changes if v < 0)[:5][::-1]
        assert stats["top5_gainers"][0]["symbol"].endswith(".HK")
        assert len(calls) == expected_calls


class TestCnIndices:
    def test_complete_index_batch_needs_no_backup(self, monkeypatch):
        from _stock_indices import _CN_INDICES

        quotes = {code: {"name": name, "price": 100} for code, name in _CN_INDICES}
        monkeypatch.setattr("_stock_indices._cn_indices_eastmoney", lambda: quotes)
        backup = MagicMock()
        monkeypatch.setattr("_stock_providers._tencent_batch_fields", backup)
        assert len(cmd_market_indices(Namespace(region="cn"))) == len(quotes)
        backup.assert_not_called()

    def test_both_index_sources_unavailable(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._em_ulist", lambda *_: [])
        monkeypatch.setattr("_stock_providers._tencent_batch_fields", MagicMock(side_effect=ConnectionError("offline")))
        assert "error" in cmd_market_indices(Namespace(region="cn"))

    @pytest.mark.parametrize("invalid", [0, True])
    def test_partial_index_batch_only_retries_invalid_prices(self, monkeypatch, invalid):
        from _stock_indices import _CN_INDICES

        rows = [
            {"f12": code[2:], "f13": int(code.startswith("sh")), "f14": name, "f2": 100} for code, name in _CN_INDICES
        ]
        rows[0]["f2"], rows[2]["f2"] = invalid, "nan"
        monkeypatch.setattr("_stock_providers._em_ulist", lambda *_: rows)
        backup = MagicMock(return_value={"sh000001": ["", "上证指数", "", "3000"], "sz399006": ["", "", "", "-1"]})
        monkeypatch.setattr("_stock_providers._tencent_batch_fields", backup)
        result = cmd_market_indices(Namespace(region="cn"))
        backup.assert_called_once_with(["sh000001", "sz399006"])
        assert result[0]["price"] == 3000 and result[1]["price"] == 100
        assert result[2]["note"] == "data unavailable"

    def test_eastmoney_rows_map_to_codes(self, monkeypatch):
        monkeypatch.setattr("_stock_providers._tencent_batch_fields", MagicMock(side_effect=ConnectionError("offline")))
        diff = [{"f12": "000001", "f13": 1, "f14": "上证指数", "f2": 3584.58, "f3": -0.5, "f124": 1796972340}]
        diff.append({"f12": "399001", "f13": 0, "f14": "深证成指", "f2": "-"})
        fake = FakeEastmoney(**{"ulist.np": {"data": {"diff": diff}}})
        monkeypatch.setattr("_stock_providers._get_json", fake)
        rows = cmd_market_indices(Namespace(region="cn"))
        assert "f124" in fake.calls[0][1]["fields"].split(",")
        assert fake.calls[0][1]["secids"] == "1.000001,0.399001,0.399006,1.000688,1.000300,1.000016"
        assert rows[0] == {
            "code": "sh000001",
            "data_as_of": "2026-12-11T06:59:00+00:00",
            "name": "上证指数",
            "price": 3584.58,
            "change_pct": -0.5,
        } | dict.fromkeys(("change", "volume", "turnover", "high", "low", "open", "prev_close"))
        assert rows[1] == {"code": "sz399001", "name": "深证成指", "note": "data unavailable"}

    def test_falls_back_to_one_tencent_batch(self, monkeypatch):

        monkeypatch.setattr("_stock_indices._cn_indices_eastmoney", MagicMock(side_effect=ConnectionError("blocked")))
        fields = [""] * 50
        fields[1], fields[3], fields[32], fields[37] = "上证指数", "3584.58", "-0.50", "69051464"
        fields[30] = "20261211145900"
        body = 'v_sh000001="' + "~".join(fields) + '";\n'
        response = MagicMock(content=body.encode("gbk"))
        with patch("requests.get", return_value=response) as get:
            rows = cmd_market_indices(Namespace(region="cn"))
        get.assert_called_once()
        assert rows[0]["price"] == 3584.58 and rows[0]["turnover"] == 690514640000.0
        assert rows[0]["data_as_of"] == "2026-12-11T14:59:00+08:00"
        assert rows[2] == {"code": "sz399006", "name": "创业板指", "note": "data unavailable"}


class TestKlineYfFailoverExtended:
    @patch("_stock_klines._kline_alphavantage")
    @patch("_stock_klines._kline_longbridge")
    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_falls_through_to_longbridge(self, mock_yf, mock_fh, mock_lb, mock_av):
        mock_yf.side_effect = ValueError("down")
        mock_fh.side_effect = ValueError("down")
        mock_lb.return_value = [{"close": 300}]
        result = kline_yf("AAPL", "daily", 10)
        assert result == [{"close": 300}]
        mock_av.assert_not_called()

    @patch("_stock_klines._kline_tencent", MagicMock(side_effect=ValueError("tencent down")))
    @patch("_stock_klines._kline_alphavantage")
    @patch("_stock_klines._kline_longbridge")
    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_us_stock_includes_alphavantage(self, mock_yf, mock_fh, mock_lb, mock_av):
        mock_yf.side_effect = ValueError("down")
        mock_fh.side_effect = ValueError("down")
        mock_lb.side_effect = ValueError("down")
        mock_av.return_value = [{"close": 400}]
        result = kline_yf("AAPL", "daily", 10)
        assert result == [{"close": 400}]

    @patch("_stock_klines._kline_tencent", MagicMock(side_effect=ValueError("tencent down")))
    @patch("_stock_klines._kline_alphavantage")
    @patch("_stock_klines._kline_longbridge")
    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_hk_stock_no_alphavantage(self, mock_yf, mock_fh, mock_lb, mock_av):
        mock_yf.side_effect = ValueError("down")
        mock_fh.side_effect = ValueError("down")
        mock_lb.side_effect = ValueError("down")
        with pytest.raises(RuntimeError, match="down"):
            kline_yf("0700.HK", "daily", 10)
        mock_av.assert_not_called()


class TestNewMarketKlineChain:
    """JP/KR/TW kline/quote should use yfinance only — finnhub/longbridge/alphavantage don't cover them."""

    @patch("_stock_klines._kline_yfinance", return_value=[{"close": 100}])
    def test_hsi_still_uses_yahoo_index_ticker(self, mock_yf):
        assert kline_yf("^HSI", "daily", 10) == [{"close": 100}]
        mock_yf.assert_called_once_with("^HSI", "daily", 10)

    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_jp_kline_yfinance_only(self, mock_yf, mock_fh):
        mock_yf.return_value = [{"close": 100}]
        result = kline_yf("7203.T", "daily", 10)
        assert result == [{"close": 100}]
        mock_fh.assert_not_called()

    @patch("_stock_klines._kline_finnhub")
    @patch("_stock_klines._kline_yfinance")
    def test_kr_kline_no_finnhub_fallback(self, mock_yf, mock_fh):
        mock_yf.side_effect = ValueError("yf down")
        mock_fh.return_value = [{"close": 200}]
        with pytest.raises(RuntimeError, match="yf down"):
            kline_yf("005930.KS", "daily", 10)
        mock_fh.assert_not_called()

    @patch("_stock_quotes._quote_finnhub")
    @patch("_stock_quotes._quote_yfinance")
    def test_tw_quote_no_finnhub_fallback(self, mock_yf, mock_fh):
        mock_yf.side_effect = ValueError("yf down")
        mock_fh.return_value = {"price": 1000}
        with pytest.raises(RuntimeError, match="yf down"):
            quote_yf("2330.TW")
        mock_fh.assert_not_called()

    @patch("_stock_quotes._quote_finnhub")
    @patch("_stock_quotes._quote_yfinance")
    @patch("_stock_quotes._quote_tencent", side_effect=ValueError("tencent down"))
    def test_hk_quote_still_has_finnhub_fallback(self, mock_tx, mock_yf, mock_fh):
        mock_yf.side_effect = ValueError("yf down")
        mock_fh.return_value = {"price": 500}
        assert quote_yf("0700.HK") == {"price": 500}


class TestAkshareETF:
    """A-share ETFs (51/15xxxx etc.) must route to fund APIs, not stock APIs."""

    def _etf_hist_df(self):
        import pandas as pd

        return pd.DataFrame(
            {
                "日期": ["2026-01-05", "2026-01-06"],
                "开盘": [4.0, 4.1],
                "收盘": [4.05, 4.15],
                "最高": [4.1, 4.2],
                "最低": [3.9, 4.0],
                "成交量": [100000, 200000],
                "成交额": [400000.0, 800000.0],
                "涨跌幅": [1.25, 2.47],
                "换手率": [3.0, 5.0],
            }
        )

    def test_etf_kline_uses_fund_api(self):
        mock_ak = MagicMock()
        mock_ak.fund_etf_hist_em.return_value = self._etf_hist_df()
        mock_ak.stock_zh_a_hist_em.side_effect = AssertionError("stock api must not be called for ETF")
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _kline_akshare("510300", "daily", 2)
        assert len(result) == 2
        assert result[0]["close"] == 4.05
        mock_ak.fund_etf_hist_em.assert_called_once()

    def test_stock_kline_still_uses_stock_api(self):
        mock_ak = MagicMock()
        mock_ak.stock_zh_a_hist_em.return_value = self._etf_hist_df()
        mock_ak.fund_etf_hist_em.side_effect = AssertionError("fund api must not be called for stock")
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _kline_akshare("600519", "daily", 2)
        assert len(result) == 2
        mock_ak.stock_zh_a_hist_em.assert_called_once()


# --------------- sector constituents / stock sectors (issue #18) ---------------


class TestFuzzyMatchSector:
    def test_exact_match_wins(self):
        assert _fuzzy_match_sector("创新药", ["创新药", "创新药ETF"]) == "创新药"

    def test_unique_contains_match(self):
        assert _fuzzy_match_sector("创新", ["创新药", "半导体"]) == "创新药"

    def test_ambiguous_returns_none(self):
        assert _fuzzy_match_sector("创新", ["创新药", "创新材料"]) is None

    def test_no_match_returns_none(self):
        assert _fuzzy_match_sector("不存在的板块", ["半导体"]) is None

    def test_board_suffix_stripped_to_exact(self):
        # 情报关键词「创新药板块」必须命中板块「创新药」
        assert _fuzzy_match_sector("创新药板块", ["创新药", "半导体"]) == "创新药"

    def test_industry_suffix_stripped_to_exact(self):
        assert _fuzzy_match_sector("酿酒行业", ["酿酒", "半导体"]) == "酿酒"

    def test_whitespace_stripped(self):
        assert _fuzzy_match_sector(" 创新药 ", ["创新药", "半导体"]) == "创新药"

    def test_etf_like_query_not_absorbed(self):
        # candidate∈query was removed: 「创新药ETF」 must not be absorbed into the 创新药 board
        assert _fuzzy_match_sector("创新药ETF", ["创新药", "半导体"]) is None

    def test_exact_board_name_beats_suffix_stripping(self):
        # a board literally named 白酒概念 must not be hijacked by the normalized 白酒
        assert _fuzzy_match_sector("白酒概念", ["白酒概念", "白酒"]) == "白酒概念"

    def test_suffix_only_query_returns_none(self):
        assert _fuzzy_match_sector("板块", ["创新药"]) is None


class TestConstituentsEm:
    """Eastmoney board constituents: board searched by name, fuzzy-resolved, fetched by BK code."""

    @pytest.fixture(autouse=True)
    def _search(self, monkeypatch):
        self.keywords = []
        self.rows = []
        monkeypatch.setattr(
            "tools.stock_data._em_codetable", lambda keyword, count: self.keywords.append(keyword) or self.rows
        )

    def _mock_ak(self, industry_names, concept_names, cons_df):
        self.rows = [
            {"code": f"BK{i:04d}", "shortName": name, "market": 90, "securityTypeName": kind}
            for i, (name, kind) in enumerate(
                [(n, "行业") for n in industry_names] + [(n, "概念") for n in concept_names]
            )
        ] + [{"code": "600519", "shortName": "贵州茅台", "market": 1, "securityTypeName": "沪A"}]
        mock_ak = MagicMock()
        mock_ak.stock_board_industry_cons_em.return_value = cons_df
        mock_ak.stock_board_concept_cons_em.return_value = cons_df
        return mock_ak

    def test_industry_exact_match(self):
        import pandas as pd

        cons_df = pd.DataFrame({"代码": ["600276", "688235"], "名称": ["恒瑞医药", "百济神州"]})
        mock_ak = self._mock_ak(["医药生物", "半导体"], ["创新药"], cons_df)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_em("医药生物", "industry")
        assert result["sector"] == "医药生物"
        assert result["board_type"] == "industry"
        assert result["source"] == "eastmoney"
        assert result["count"] == 2
        assert result["constituents"][0] == {"code": "600276", "name": "恒瑞医药"}
        mock_ak.stock_board_industry_cons_em.assert_called_once_with(symbol="BK0000")
        mock_ak.stock_board_industry_name_em.assert_not_called()

    def test_fuzzy_resolves_concept_board(self):
        import pandas as pd

        cons_df = pd.DataFrame({"代码": ["600276"], "名称": ["恒瑞医药"]})
        mock_ak = self._mock_ak(["半导体", "白酒"], ["创新药", "新能源车"], cons_df)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_em("创新", "concept")
        assert result["sector"] == "创新药"
        assert result["board_type"] == "concept"
        mock_ak.stock_board_concept_cons_em.assert_called_once_with(symbol="BK0002")

    def test_intel_phrase_with_suffix_resolves_board(self):
        """Spec scenario: the intel keyword 「创新药板块」 resolves to the board 创新药."""
        import pandas as pd

        cons_df = pd.DataFrame({"代码": ["600276"], "名称": ["恒瑞医药"]})
        mock_ak = self._mock_ak(["半导体"], ["创新药"], cons_df)
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_em("创新药 板块", "concept")
        assert result["sector"] == "创新药"
        assert self.keywords == ["创新药"]
        mock_ak.stock_board_concept_cons_em.assert_called_once_with(symbol="BK0001")

    def test_no_matching_board_raises(self):
        import pandas as pd

        cons_df = pd.DataFrame({"代码": ["600276"], "名称": ["恒瑞医药"]})
        mock_ak = self._mock_ak(["半导体"], ["白酒"], cons_df)
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no eastmoney industry board"),
        ):
            _constituents_em("创新药", "industry")

    def test_board_of_other_kind_is_not_matched(self):
        import pandas as pd

        mock_ak = self._mock_ak([], ["白酒"], pd.DataFrame({"代码": ["600519"], "名称": ["贵州茅台"]}))
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no eastmoney industry board"),
        ):
            _constituents_em("白酒", "industry")

    def test_empty_constituents_raises(self):
        import pandas as pd

        mock_ak = self._mock_ak(["半导体"], [], pd.DataFrame())
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no constituents"),
        ):
            _constituents_em("半导体", "industry")


class TestConstituentsSina:
    def test_fuzzy_match_resolves_label(self):
        import pandas as pd

        mock_ak = MagicMock()
        mock_ak.stock_sector_spot.return_value = pd.DataFrame(
            {"label": ["new_cxy", "new_bdt"], "板块": ["创新药", "半导体"]}
        )
        mock_ak.stock_sector_detail.return_value = pd.DataFrame(
            {"代码": ["600276", "688235"], "名称": ["恒瑞医药", "百济神州"]}
        )
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_sina("创新")
        assert result["sector"] == "创新药"
        assert result["source"] == "sina"
        assert result["board_type"] == "industry"
        assert result["count"] == 2
        mock_ak.stock_sector_detail.assert_called_once_with(sector="new_cxy")

    def test_no_match_raises(self):
        import pandas as pd

        mock_ak = MagicMock()
        mock_ak.stock_sector_spot.return_value = pd.DataFrame({"label": ["new_bdt"], "板块": ["半导体"]})
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(RuntimeError, match="no sina board"),
        ):
            _constituents_sina("创新药")

    def _mock_ak_multi_indicator(self):
        """Industry indicators hold 酿酒行业; only 概念 holds 白酒概念 (real akshare layout)."""
        import pandas as pd

        mock_ak = MagicMock()

        def spot(indicator):
            if indicator == "概念":
                return pd.DataFrame({"label": ["gn_bjgn"], "板块": ["白酒概念"]})
            return pd.DataFrame({"label": ["new_nyhy"], "板块": ["酿酒行业"]})

        mock_ak.stock_sector_spot.side_effect = spot
        mock_ak.stock_sector_detail.return_value = pd.DataFrame({"代码": ["600519"], "名称": ["贵州茅台"]})
        return mock_ak

    def test_concept_board_type_uses_concept_indicator(self):
        mock_ak = self._mock_ak_multi_indicator()
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_sina("白酒", "concept")
        assert result["sector"] == "白酒概念"
        assert result["board_type"] == "concept"
        assert result["source"] == "sina"
        mock_ak.stock_sector_spot.assert_called_once_with(indicator="概念")
        mock_ak.stock_sector_detail.assert_called_once_with(sector="gn_bjgn")

    def test_auto_falls_through_to_concept_indicator(self):
        """auto tries 新浪行业 → 行业 → 概念 → 地域; 白酒 hits only in 概念."""
        mock_ak = self._mock_ak_multi_indicator()
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _constituents_sina("白酒")
        assert result["sector"] == "白酒概念"
        assert result["board_type"] == "concept"
        indicators = [c.kwargs["indicator"] for c in mock_ak.stock_sector_spot.call_args_list]
        assert indicators == ["新浪行业", "行业", "概念"]

    def test_industry_board_type_never_queries_concept_indicator(self):
        mock_ak = self._mock_ak_multi_indicator()
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(RuntimeError, match="no sina board"),
        ):
            _constituents_sina("白酒", "industry")
        indicators = [c.kwargs["indicator"] for c in mock_ak.stock_sector_spot.call_args_list]
        assert indicators == ["新浪行业", "行业"]


class TestSectorConstituentsFailover:
    @patch("tools.stock_data._constituents_sina")
    @patch("tools.stock_data._constituents_em")
    def test_em_success_sina_not_called(self, mock_em, mock_sina):
        mock_em.return_value = {"sector": "创新药", "board_type": "concept", "source": "eastmoney"}
        result = sector_constituents_a("创新药", "auto")
        assert result["source"] == "eastmoney"
        mock_sina.assert_not_called()

    @patch("tools.stock_data._constituents_sina")
    @patch("tools.stock_data._constituents_em")
    def test_em_down_sina_used(self, mock_em, mock_sina):
        mock_em.side_effect = ValueError("em down")
        mock_sina.return_value = {"sector": "创新药", "board_type": "industry", "source": "sina"}
        result = sector_constituents_a("创新药", "auto")
        assert result["source"] == "sina"

    @patch("tools.stock_data._constituents_sina")
    @patch("tools.stock_data._constituents_em")
    def test_all_down_raises_aggregated(self, mock_em, mock_sina):
        mock_em.side_effect = ValueError("em down")
        mock_sina.side_effect = ValueError("sina down")
        with pytest.raises(RuntimeError, match="sina down"):
            sector_constituents_a("创新药", "auto")

    @patch("tools.stock_data._constituents_sina")
    @patch("tools.stock_data._constituents_em")
    def test_board_type_industry_skips_concept(self, mock_em, mock_sina):
        mock_em.return_value = {"sector": "半导体", "board_type": "industry", "source": "eastmoney"}
        sector_constituents_a("半导体", "industry")
        mock_em.assert_called_once_with("半导体", "industry")

    @patch("tools.stock_data._constituents_sina")
    @patch("tools.stock_data._constituents_em")
    def test_board_type_concept_skips_industry(self, mock_em, mock_sina):
        mock_em.return_value = {"sector": "创新药", "board_type": "concept", "source": "eastmoney"}
        sector_constituents_a("创新药", "concept")
        mock_em.assert_called_once_with("创新药", "concept")

    def test_em_down_sina_concept_indicator_hit(self):
        """Smoke scenario: sector_constituents 白酒 --board-type concept with both
        eastmoney sources down must still resolve via sina's 概念 indicator (白酒概念)."""
        import pandas as pd

        mock_ak = MagicMock()

        def spot(indicator):
            if indicator == "概念":
                return pd.DataFrame({"label": ["gn_bjgn"], "板块": ["白酒概念"]})
            return pd.DataFrame({"label": ["new_nyhy"], "板块": ["酿酒行业"]})

        mock_ak.stock_sector_spot.side_effect = spot
        mock_ak.stock_sector_detail.return_value = pd.DataFrame(
            {"代码": ["600519", "000858"], "名称": ["贵州茅台", "五粮液"]}
        )
        with (
            patch("tools.stock_data._constituents_em", side_effect=ValueError("em down")),
            patch.dict(sys.modules, {"akshare": mock_ak}),
        ):
            result = sector_constituents_a("白酒", "concept")
        assert result["source"] == "sina"
        assert result["board_type"] == "concept"
        assert result["sector"] == "白酒概念"
        assert result["count"] == 2


@pytest.fixture
def sector_cache_dir(tmp_path):
    with patch("_stock_providers._DATA_CACHE_DIR", tmp_path):
        yield tmp_path


class TestCmdSectorConstituents:
    def test_success_then_cache_hit(self, sector_cache_dir):
        payload = {
            "sector": "创新药",
            "board_type": "concept",
            "source": "eastmoney",
            "constituents": [{"code": "600276", "name": "恒瑞医药"}],
            "count": 1,
        }
        with patch("tools.stock_data.sector_constituents_a", return_value=payload) as mock_fn:
            args = Namespace(sector="创新药", board_type="auto")
            assert cmd_sector_constituents(args) == payload
            mock_fn.reset_mock()
            assert cmd_sector_constituents(args) == payload
            mock_fn.assert_not_called()

    def test_all_sources_down_returns_error(self, sector_cache_dir):
        with patch("tools.stock_data.sector_constituents_a", side_effect=ValueError("all down")):
            result = cmd_sector_constituents(Namespace(sector="创新药", board_type="auto"))
        assert "error" in result

    def test_error_not_cached(self, sector_cache_dir):
        payload = {"sector": "创新药", "board_type": "concept", "source": "sina", "constituents": [], "count": 0}
        with patch(
            "tools.stock_data.sector_constituents_a",
            side_effect=[ValueError("down"), payload],
        ) as mock_fn:
            args = Namespace(sector="创新药", board_type="auto")
            assert "error" in cmd_sector_constituents(args)
            assert cmd_sector_constituents(args) == payload
            assert mock_fn.call_count == 2

    def test_expired_cache_refetches(self, sector_cache_dir, monkeypatch):
        import os
        import time

        payload = {"sector": "创新药", "board_type": "concept", "source": "sina", "constituents": [], "count": 0}
        with patch("tools.stock_data.sector_constituents_a", return_value=payload) as mock_fn:
            args = Namespace(sector="创新药", board_type="auto")
            cmd_sector_constituents(args)
            for f in sector_cache_dir.glob("*.json"):
                old = time.time() - 25 * 3600
                os.utime(f, (old, old))
            real_now = time.time()
            monkeypatch.setattr("_cache.time.time", lambda: real_now + 8 * 86400)
            mock_fn.reset_mock()
            cmd_sector_constituents(args)
            mock_fn.assert_called_once()

    def test_whitespace_variants_use_distinct_cache_keys(self, sector_cache_dir):
        """「创新药」and「创新 药」must not share a cache file — keys are sha256(sector|board_type),
        not sanitized names, so whitespace/punctuation variants can't collide."""
        payload = {"sector": "创新药", "board_type": "concept", "source": "sina", "constituents": [], "count": 0}
        with patch("tools.stock_data.sector_constituents_a", return_value=payload) as mock_fn:
            cmd_sector_constituents(Namespace(sector="创新药", board_type="auto"))
            cmd_sector_constituents(Namespace(sector="创新 药", board_type="auto"))
            assert mock_fn.call_count == 2


class TestStockBoardsEm:
    def test_returns_industry(self):
        body = {"data": {"f57": "600519", "f58": "贵州茅台", "f127": "酿酒行业"}}
        with patch("_stock_providers._get_json", return_value=body):
            result = _stock_boards_em("600519")
        assert result == [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]

    @pytest.mark.parametrize(
        "body", [{"data": None}, {"rc": 100, "data": None}, {"data": {"f57": "000001", "f127": "银行"}}]
    )
    def test_empty_or_wrong_listing_is_a_data_miss(self, body):
        with (
            patch("_stock_providers._get_json", return_value=body),
            pytest.raises(_DataMiss, match="unavailable"),
        ):
            _stock_boards_em("600519")

    def test_info_map_skips_network(self):
        with patch("_stock_providers._get_json") as fetch:
            result = _stock_boards_em("600519", info_map={"行业": "酿酒行业"})
        assert result == [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        fetch.assert_not_called()

    def test_nan_industry_raises(self):
        """A missing industry field must not become a "nan" board."""
        body = {"data": {"f57": "600519", "f58": "贵州茅台", "f127": float("nan")}}
        with (
            patch("_stock_providers._get_json", return_value=body),
            pytest.raises(_DataMiss, match="no industry"),
        ):
            _stock_boards_em("600519")

    @pytest.mark.parametrize("industry", [float("nan"), " ", "--"])
    def test_missing_industry_in_reused_info_map_raises(self, industry):
        with pytest.raises(ValueError, match="no industry"):
            _stock_boards_em("600519", info_map={"行业": industry})


class TestStockBoardsEfinance:
    @patch("efinance.stock.get_belong_board")
    def test_returns_boards(self, mock_board):
        import pandas as pd

        mock_board.return_value = pd.DataFrame({"板块代码": ["BK0477", "BK0896"], "板块名称": ["酿酒行业", "白酒"]})
        result = _stock_boards_efinance("600519")
        assert [s["name"] for s in result] == ["酿酒行业", "白酒"]
        assert all(s["source"] == "efinance" and s["board_type"] == "concept" for s in result)

    @patch("efinance.stock.get_belong_board")
    def test_empty_raises(self, mock_board):
        import pandas as pd

        mock_board.return_value = pd.DataFrame()
        with pytest.raises(ValueError, match="unavailable"):
            _stock_boards_efinance("600519")

    @patch("efinance.stock.get_belong_board")
    def test_nan_board_names_dropped(self, mock_board):
        """Missing 板块名称 fields arrive as truthy pandas NaN — str(nan) would
        pollute the dedup with a bogus "nan" board, so they are filtered out."""
        import pandas as pd

        mock_board.return_value = pd.DataFrame({"板块名称": ["酿酒行业", float("nan"), " ", "--"]})
        result = _stock_boards_efinance("600519")
        assert result == [{"name": "酿酒行业", "source": "efinance", "board_type": "concept"}]


class TestXqSymbol:
    def test_shanghai_prefixed(self):
        assert _xq_symbol("600519") == "SH600519"

    def test_shenzhen_prefixed(self):
        assert _xq_symbol("000858") == "SZ000858"

    def test_beijing_prefixed(self):
        assert _xq_symbol("832000") == "BJ832000"


class TestStockBoardsXueqiu:
    """The xueqiu source is strictly env-gated: akshare's built-in xq_a_token is
    stale (xueqiu answers error_code 400016), so no XUEQIU_TOKEN → source skipped."""

    def test_no_token_skips_source(self, monkeypatch):
        monkeypatch.delenv("XUEQIU_TOKEN", raising=False)
        mock_ak = MagicMock()
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            assert _stock_boards_xueqiu("600519") == []
        mock_ak.stock_individual_basic_info_xq.assert_not_called()

    def test_with_token_returns_industry(self, monkeypatch):
        import pandas as pd

        monkeypatch.setenv("XUEQIU_TOKEN", "tok123")
        mock_ak = MagicMock()
        mock_ak.stock_individual_basic_info_xq.return_value = pd.DataFrame(
            {
                "item": ["org_short_name", "affiliate_industry"],
                "value": ["比亚迪", {"ind_code": "BK0025", "ind_name": "汽车整车"}],
            }
        )
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _stock_boards_xueqiu("002594")
        mock_ak.stock_individual_basic_info_xq.assert_called_once_with(symbol="SZ002594", token="tok123")
        assert result == [{"name": "汽车整车", "source": "xueqiu", "board_type": "industry"}]

    def test_affiliate_industry_malformed_raises(self, monkeypatch):
        import pandas as pd

        monkeypatch.setenv("XUEQIU_TOKEN", "tok123")
        mock_ak = MagicMock()
        mock_ak.stock_individual_basic_info_xq.return_value = pd.DataFrame(
            {"item": ["org_short_name", "affiliate_industry"], "value": ["比亚迪", None]}
        )
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no industry"),
        ):
            _stock_boards_xueqiu("002594")

    def test_affiliate_industry_nan_raises(self, monkeypatch):
        # pandas NaN is truthy — a NaN ind_name must not pass through as a "nan" board
        import pandas as pd

        monkeypatch.setenv("XUEQIU_TOKEN", "tok123")
        mock_ak = MagicMock()
        mock_ak.stock_individual_basic_info_xq.return_value = pd.DataFrame(
            {
                "item": ["org_short_name", "affiliate_industry"],
                "value": ["比亚迪", {"ind_code": "BK0025", "ind_name": float("nan")}],
            }
        )
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no industry"),
        ):
            _stock_boards_xueqiu("002594")

    def test_empty_raises(self, monkeypatch):
        import pandas as pd

        monkeypatch.setenv("XUEQIU_TOKEN", "tok123")
        mock_ak = MagicMock()
        mock_ak.stock_individual_basic_info_xq.return_value = pd.DataFrame()
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="unavailable"),
        ):
            _stock_boards_xueqiu("002594")


class TestStockBoardsCninfo:
    """cninfo (官方披露站) — the token-free, non-eastmoney fallback leg (issue #35)."""

    def _mock_ak(self, rows):
        import pandas as pd

        mock_ak = MagicMock()
        mock_ak.stock_profile_cninfo.return_value = pd.DataFrame(rows)
        return mock_ak

    def test_returns_industry(self):
        mock_ak = self._mock_ak({"所属行业": ["酒、饮料和精制茶制造业"]})
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = _stock_boards_cninfo("600519")
        assert result == [{"name": "酒、饮料和精制茶制造业", "source": "cninfo", "board_type": "industry"}]

    def test_prefixed_symbol_stripped(self):
        """cninfo takes bare 6-digit codes — sh600519 must arrive as 600519."""
        mock_ak = self._mock_ak({"所属行业": ["酒、饮料和精制茶制造业"]})
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            _stock_boards_cninfo("sh600519")
        mock_ak.stock_profile_cninfo.assert_called_once_with(symbol="600519")

    def test_empty_raises(self):
        mock_ak = self._mock_ak({})
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="unavailable"),
        ):
            _stock_boards_cninfo("600519")

    def test_nan_industry_raises(self):
        """pandas NaN is truthy — a missing 所属行业 must not become a "nan" board."""
        mock_ak = self._mock_ak({"所属行业": [float("nan")]})
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            pytest.raises(ValueError, match="no industry"),
        ):
            _stock_boards_cninfo("600519")


class TestStockBoardsFromCache:
    """The cache reverse lookup scans the sector_constituents disk cache — the last
    fallback when eastmoney blocks the caller's IP and xueqiu has no token."""

    def _payload(self, sector="创新药", board_type="concept", codes=("600276", "688235")):
        return {
            "sector": sector,
            "board_type": board_type,
            "source": "eastmoney",
            "constituents": [{"code": c, "name": "x"} for c in codes],
            "count": len(codes),
        }

    def _seed(self, key, payload):
        from _cache import WEEK, cached

        cached(f"sector-constituents:{key}", WEEK, lambda: payload)

    def test_cold_cache_returns_empty(self):
        assert _stock_boards_from_cache("600276") == []

    def test_hit_returns_board_entry(self):
        self._seed("k1", self._payload())
        assert _stock_boards_from_cache("600276") == [{"name": "创新药", "source": "cache", "board_type": "concept"}]

    def test_symbol_in_multiple_cached_sectors(self):
        self._seed("k1", self._payload())
        self._seed("k2", self._payload(sector="医药生物", board_type="industry"))
        names = {b["name"] for b in _stock_boards_from_cache("600276")}
        assert names == {"创新药", "医药生物"}

    def test_symbol_not_in_constituents_returns_empty(self):
        self._seed("k1", self._payload())
        assert _stock_boards_from_cache("000858") == []

    def test_expired_cache_ignored(self, monkeypatch):
        import time

        import _cache

        self._seed("k1", self._payload())
        now = time.time()
        monkeypatch.setattr(_cache.time, "time", lambda: now + _cache.WEEK + 1)
        assert _stock_boards_from_cache("600276") == []

    def test_bad_json_tolerated(self):
        import _cache

        self._seed("k1", self._payload())
        prefix = _cache._namespace_prefix("sector-constituents")
        (_cache.CACHE_DIR / f"{prefix}-corrupt.json").write_text("not json", encoding="utf-8")
        (_cache.CACHE_DIR / f"{prefix}-list.json").write_text("[1, 2]", encoding="utf-8")
        assert _stock_boards_from_cache("600276")[0]["name"] == "创新药"

    def test_temp_dir_payloads_are_not_trusted(self, sector_cache_dir):
        (sector_cache_dir / "planted.json").write_text(json.dumps(self._payload()), encoding="utf-8")
        assert _stock_boards_from_cache("600276") == []


class TestResolveStockSectors:
    # _stock_boards_xueqiu/_stock_boards_cninfo are patched to [] in every A-share
    # test so a dev machine with XUEQIU_TOKEN set doesn't silently make a real
    # network call; same for _stock_boards_from_cache vs a warm sector cache in the
    # real tempdir. The failure-marker disk cache is isolated per test by the
    # autouse _sticky_isolation fixture.
    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_merges_and_dedupes(self, mock_em, mock_ef, _mock_xq, _mock_cn, _mock_cache):
        mock_em.return_value = [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        mock_ef.return_value = [
            {"name": "酿酒行业", "source": "efinance", "board_type": "concept"},
            {"name": "白酒", "source": "efinance", "board_type": "concept"},
        ]
        result = resolve_stock_sectors("600519")
        assert result["symbol"] == "600519"
        assert result["market"] == "A"
        names = [s["name"] for s in result["sectors"]]
        assert names == ["酿酒行业", "白酒"]
        assert result["sectors"][0]["source"] == "eastmoney"

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_em_down_efinance_degrades(self, mock_em, mock_ef, _mock_xq, _mock_cn, _mock_cache):
        mock_em.side_effect = ValueError("em down")
        mock_ef.return_value = [{"name": "白酒", "source": "efinance", "board_type": "concept"}]
        result = resolve_stock_sectors("600519")
        assert "error" not in result
        assert [s["name"] for s in result["sectors"]] == ["白酒"]

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu")
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_eastmoney_sources_down_xueqiu_degrades(self, mock_em, mock_ef, mock_xq, _mock_cn, _mock_cache):
        """xueqiu is the non-eastmoney fallback: em + efinance both down still yields boards."""
        mock_em.side_effect = ValueError("em down")
        mock_ef.side_effect = ValueError("ef down")
        mock_xq.return_value = [{"name": "汽车整车", "source": "xueqiu", "board_type": "industry"}]
        result = resolve_stock_sectors("002594")
        assert "error" not in result
        assert result["sectors"] == [{"name": "汽车整车", "source": "xueqiu", "board_type": "industry"}]

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_both_down_returns_error(self, mock_em, mock_ef, _mock_xq, _mock_cn, _mock_cache):
        mock_em.side_effect = ValueError("em down")
        mock_ef.side_effect = ValueError("ef down")
        result = resolve_stock_sectors("600519")
        assert "error" in result
        assert "sectors" not in result
        # all live sources empty + cold cache → the error must tell the user how to recover
        assert "get_sector_constituents" in result["error"]
        assert "XUEQIU_TOKEN" in result["error"]

    @patch("tools.stock_data._stock_boards_from_cache")
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_live_sources_down_cache_degrades(self, mock_em, mock_ef, _mock_xq, _mock_cn, mock_cache):
        """The cache reverse lookup is the last resort when eastmoney blocks the IP."""
        mock_em.side_effect = ValueError("em down")
        mock_ef.side_effect = ValueError("ef down")
        mock_cache.return_value = [{"name": "酿酒行业", "source": "cache", "board_type": "industry"}]
        result = resolve_stock_sectors("600519")
        assert "error" not in result
        assert result["sectors"] == [{"name": "酿酒行业", "source": "cache", "board_type": "industry"}]

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo")
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_a_share_eastmoney_sources_down_cninfo_degrades(self, mock_em, mock_ef, _mock_xq, mock_cn, _mock_cache):
        """cninfo is the token-free non-eastmoney leg (issue #35): em + efinance both
        down (and no XUEQIU_TOKEN) still yields an industry board."""
        mock_em.side_effect = ValueError("em down")
        mock_ef.side_effect = ValueError("ef down")
        mock_cn.return_value = [{"name": "酒、饮料和精制茶制造业", "source": "cninfo", "board_type": "industry"}]
        result = resolve_stock_sectors("600519")
        assert "error" not in result
        assert result["sectors"] == [{"name": "酒、饮料和精制茶制造业", "source": "cninfo", "board_type": "industry"}]

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance")
    @patch("tools.stock_data._stock_boards_em")
    def test_failed_leg_skipped_within_ttl(self, mock_em, mock_ef, _mock_xq, _mock_cn, _mock_cache):
        """A leg that failed is skipped on the next call (negative cache, issue #35)
        instead of burning another eastmoney timeout; merge semantics are unchanged."""
        mock_em.side_effect = ValueError("em down")
        mock_ef.return_value = [{"name": "白酒", "source": "efinance", "board_type": "concept"}]
        first = resolve_stock_sectors("600519")
        second = resolve_stock_sectors("600519")
        assert mock_em.call_count == 1  # second call skipped the marked-down leg
        assert mock_ef.call_count == 2  # partial merged mapping is not cached; healthy sources keep running
        for result in (first, second):
            assert "error" not in result
            assert [s["name"] for s in result["sectors"]] == ["白酒"]
        assert _resolve_leg_down("eastmoney")

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance", return_value=[])
    @patch("tools.stock_data._stock_boards_em")
    def test_expired_marker_reruns_leg_and_success_clears_it(self, mock_em, _mock_ef, _mock_xq, _mock_cn, _mock_cache):
        """A stale marker costs one retried attempt (self-healing); a success clears
        it so the network having recovered is picked up immediately."""
        import time

        _disk_cache_set("resolve-down-eastmoney", time.time() - _RESOLVE_DOWN_TTL - 1)
        mock_em.return_value = [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        result = resolve_stock_sectors("600519")
        assert mock_em.call_count == 1
        assert [s["name"] for s in result["sectors"]] == ["酿酒行业"]
        assert _disk_cache_get("resolve-down-eastmoney") == 0  # marker cleared

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance", return_value=[])
    @patch("tools.stock_data._stock_boards_em")
    def test_em_leg_with_info_map_bypasses_negative_cache(self, mock_em, _mock_ef, _mock_xq, _mock_cn, _mock_cache):
        """cmd_stock_info passes an already-fetched info_map: the em leg then needs no
        network, so a fresh failure marker must not skip it, and a lookup miss in the
        map must not re-mark a leg whose failure wasn't a network problem."""
        import time

        _disk_cache_set("resolve-down-eastmoney", time.time())
        mock_em.return_value = [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        result = resolve_stock_sectors("600519", info_map={"行业": "酿酒行业"})
        mock_em.assert_called_once_with("600519", {"行业": "酿酒行业"})
        assert [s["name"] for s in result["sectors"]] == ["酿酒行业"]

        mock_em.reset_mock()
        mock_em.side_effect = ValueError("no industry")
        ts_before = _disk_cache_get("resolve-down-eastmoney")
        result = resolve_stock_sectors("000858", info_map={"行业": float("nan")})
        assert "error" in result
        assert _disk_cache_get("resolve-down-eastmoney") == ts_before  # not refreshed by an offline-data failure

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance", return_value=[])
    @patch("tools.stock_data._stock_boards_em")
    def test_info_map_call_uses_sector_cache(self, mock_em, mock_ef, _mock_xq, _mock_cn, _mock_cache):
        """stock_info always passes info_map; the slow efinance leg must still be cached."""
        mock_em.return_value = [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        first = resolve_stock_sectors("sh600519", info_map={"行业": "酿酒行业"})
        second = resolve_stock_sectors("600519", info_map={"行业": "酿酒行业"})
        assert first["symbol"] == "sh600519" and second["symbol"] == "600519"
        assert first["sectors"] == second["sectors"]
        mock_em.assert_called_once_with("600519", {"行业": "酿酒行业"})
        mock_ef.assert_called_once_with("600519")

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo", return_value=[])
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance", return_value=[])
    @patch("tools.stock_data._stock_boards_em")
    def test_data_miss_does_not_mark_leg_down(self, mock_em, _mock_ef, _mock_xq, _mock_cn, _mock_cache):
        """A per-symbol miss (an ETF/BSE code the provider doesn't cover) is not an
        outage — neither the "no industry" nor the empty-frame "unavailable" branch
        may poison the leg for other symbols."""
        mock_em.side_effect = _DataMiss("eastmoney individual info has no industry")
        resolve_stock_sectors("600519")
        resolve_stock_sectors("000858")
        assert mock_em.call_count == 2  # not skipped on the second symbol
        assert not _resolve_leg_down("eastmoney")

        mock_em.reset_mock()
        mock_em.side_effect = _DataMiss("eastmoney individual info unavailable")
        resolve_stock_sectors("600519")
        resolve_stock_sectors("000858")
        assert mock_em.call_count == 2
        assert not _resolve_leg_down("eastmoney")

    @patch("tools.stock_data._stock_boards_from_cache", return_value=[])
    @patch("tools.stock_data._stock_boards_cninfo")
    @patch("tools.stock_data._stock_boards_xueqiu", return_value=[])
    @patch("tools.stock_data._stock_boards_efinance", return_value=[])
    @patch("tools.stock_data._stock_boards_em")
    def test_cninfo_skipped_when_other_legs_deliver(self, mock_em, _mock_ef, _mock_xq, mock_cn, _mock_cache):
        """cninfo's CSRC industry naming can't resolve against eastmoney/sina board
        lists, so it runs only when every other active leg came up empty."""
        mock_em.return_value = [{"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"}]
        result = resolve_stock_sectors("600519")
        mock_cn.assert_not_called()
        assert [s["name"] for s in result["sectors"]] == ["酿酒行业"]

    def test_hk_returns_gics(self, mock_yfinance):
        mock_ticker = MagicMock()
        mock_yfinance.Ticker.return_value = mock_ticker
        mock_ticker.info = {"sector": "Technology", "industry": "Consumer Electronics"}
        result = resolve_stock_sectors("00700.HK")
        assert result["market"] == "HK"
        names = {s["name"] for s in result["sectors"]}
        assert names == {"Technology", "Consumer Electronics"}
        assert all(s["source"] == "yfinance" and s["board_type"] == "gics" for s in result["sectors"])

    def test_hk_no_info_returns_error(self, mock_yfinance):
        mock_ticker = MagicMock()
        mock_yfinance.Ticker.return_value = mock_ticker
        mock_ticker.info = {}
        result = resolve_stock_sectors("00700.HK")
        assert "error" in result

    def test_unsupported_market_returns_error(self):
        result = resolve_stock_sectors("AAPL")
        assert result["market"] == "US"
        assert "error" in result

    def test_hk_leading_zero_stripped_for_yfinance(self, mock_yfinance):
        """Yahoo 404s on 5-digit HK codes: 01801.HK must be queried as 1801.HK,
        while the returned symbol keeps the user's original input."""
        mock_ticker = MagicMock()
        mock_yfinance.Ticker.return_value = mock_ticker
        mock_ticker.info = {"sector": "Health Care", "industry": "Biotechnology"}
        result = resolve_stock_sectors("01801.HK")
        mock_yfinance.Ticker.assert_called_once_with("1801.HK")
        assert result["symbol"] == "01801.HK"
        assert result["market"] == "HK"
        assert {s["name"] for s in result["sectors"]} == {"Health Care", "Biotechnology"}


class TestResolveLegDown:
    """The per-leg negative cache (issue #35): fresh marker skips, expired or
    malformed markers don't."""

    def test_no_marker_is_up(self):
        assert _resolve_leg_down("eastmoney") is False

    def test_fresh_marker_is_down(self):
        import time

        _disk_cache_set("resolve-down-eastmoney", time.time())
        assert _resolve_leg_down("eastmoney") is True

    def test_expired_marker_is_up(self):
        import time

        _disk_cache_set("resolve-down-eastmoney", time.time() - _RESOLVE_DOWN_TTL - 1)
        assert _resolve_leg_down("eastmoney") is False

    def test_malformed_marker_is_up(self):
        _disk_cache_set("resolve-down-eastmoney", "not-a-timestamp")
        assert _resolve_leg_down("eastmoney") is False


class TestYfHkSymbol:
    def test_five_digit_leading_zero_stripped(self):
        assert _yf_hk_symbol("01801.HK") == "1801.HK"

    def test_four_digit_preserved(self):
        assert _yf_hk_symbol("0700.HK") == "0700.HK"

    def test_short_code_padded(self):
        assert _yf_hk_symbol("5.HK") == "0005.HK"

    def test_lowercase_suffix_normalized(self):
        assert _yf_hk_symbol("01801.hk") == "1801.HK"

    def test_non_hk_unchanged(self):
        assert _yf_hk_symbol("AAPL") == "AAPL"


class TestYfHkNormalizationApplied:
    """Every yfinance call site must route HK symbols through _yf_hk_symbol:
    Yahoo 404s on 5-digit HK codes (01801.HK), while 4-digit codes (0700.HK)
    must NOT be rewritten."""

    def _kline_df(self):
        import pandas as pd

        return pd.DataFrame(
            {
                "Date": pd.date_range("2026-01-01", periods=2),
                "Open": [10.0, 11.0],
                "High": [11.0, 12.0],
                "Low": [9.0, 10.0],
                "Close": [10.5, 11.5],
                "Volume": [1000, 2000],
            }
        )

    def test_quote_strips_leading_zero(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.info = {"regularMarketPrice": 10.0}
        result = _quote_yfinance("01801.HK")
        mock_yfinance.Ticker.assert_called_with("1801.HK")
        assert result["symbol"] == "01801.HK"  # caller keeps the user's original symbol

    def test_kline_strips_leading_zero(self, mock_yfinance):
        mock_yfinance.download.return_value = self._kline_df()
        _kline_yfinance("01801.HK", "daily", 2)
        assert mock_yfinance.download.call_args[0][0] == "1801.HK"

    def test_financials_strips_leading_zero(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.info = {"shortName": "Innovent"}
        financials_yf("01801.HK")
        mock_yfinance.Ticker.assert_called_with("1801.HK")

    def test_stock_info_strips_leading_zero(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.info = {"shortName": "Innovent"}
        cmd_stock_info(Namespace(symbol="01801.HK"))
        mock_yfinance.Ticker.assert_called_with("1801.HK")

    def test_news_strips_leading_zero(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.news = [
            {"title": "t", "publisher": "p", "link": "u", "providerPublishTime": 1, "type": "STORY"}
        ]
        result = cmd_news(Namespace(symbol="01801.HK", days=3))
        mock_yfinance.Ticker.assert_called_with("1801.HK")
        assert result[0]["title"] == "t"

    def test_news_reads_nested_content_shape(self, mock_yfinance):
        """yfinance >= 0.2.50 nests news fields under `content`."""
        mock_yfinance.Ticker.return_value.news = [
            {
                "id": "x",
                "content": {
                    "title": "Nested",
                    "canonicalUrl": {"url": "https://n.example"},
                    "provider": {"displayName": "Reuters"},
                    "pubDate": "2026-11-11T08:00:00Z",
                    "contentType": "STORY",
                },
            }
        ]
        result = cmd_news(Namespace(symbol="AAPL", days=3))
        assert result == [
            {
                "title": "Nested",
                "publisher": "Reuters",
                "url": "https://n.example",
                "published": "2026-11-11T08:00:00Z",
                "type": "STORY",
            }
        ]

    def test_news_without_titles_falls_back_to_search(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.news = [{"id": "x", "content": {}}]
        fallback = [{"title": "s", "url": "u", "source": "search"}]
        with patch("tools.stock_data._news_search_intel_fallback", return_value=fallback):
            assert cmd_news(Namespace(symbol="AAPL", days=3)) == fallback


class TestStockSectorsHkRetry:
    """HK lookups ride the shared _akshare_retry policy (2 retries, 1s delay) —
    one integration-style check that a transient Yahoo failure recovers."""

    def test_first_failure_retries_and_succeeds(self, mock_yfinance):
        mock_ticker = MagicMock()
        mock_ticker.info = {"sector": "Technology", "industry": "Consumer Electronics"}
        mock_yfinance.Ticker.side_effect = [ConnectionError("boom"), mock_ticker]
        with patch("tools.stock_data.time.sleep") as mock_sleep:
            result = _stock_sectors_hk("00700.HK")
        assert mock_yfinance.Ticker.call_count == 2
        mock_sleep.assert_called_once_with(1)
        assert {s["name"] for s in result} == {"Technology", "Consumer Electronics"}


class TestCmdStockInfoBoards:
    """Regression: boards was dead code — stock_board_industry_cons_em was called with a
    stock code instead of a board name and the exception was swallowed forever."""

    @pytest.mark.parametrize(
        "symbol,secid",
        [
            ("sh510300", "1.510300"),
            ("510300", "1.510300"),
            ("sz159915", "0.159915"),
            ("sh600519", "1.600519"),
            ("sz000001", "0.000001"),
            ("bj920001", "0.920001"),
        ],
    )
    def test_basic_and_sector_requests_use_the_listing_exchange(self, symbol, secid, monkeypatch, capsys):
        from tools import stock_data

        response = MagicMock()
        response.json.return_value = {
            "rc": 0,
            "rt": 0,
            "svr": 0,
            "lt": 0,
            "full": 1,
            "data": {
                "f57": secid[2:],
                "f58": "示例",
                "f127": "示例行业",
                "f189": 20251231,
                "f84": 100,
                "f85": 80,
                "f116": 300,
                "f117": 240,
            },
        }
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "stock_info", symbol])
        with (
            patch("requests.sessions.Session.request", return_value=response) as request,
            patch("tools.stock_data._etf_nav_a", return_value={}),
            patch("tools.stock_data._stock_boards_efinance", return_value=[]),
            patch("tools.stock_data._stock_boards_xueqiu", return_value=[]),
            patch("tools.stock_data._stock_boards_from_cache", return_value=[]),
            patch("tools.stock_data._stock_boards_cninfo", return_value=[]),
        ):
            sectors = resolve_stock_sectors(symbol)
            assert sectors["sectors"][0]["name"] == "示例行业"
            stock_data.main()
        assert request.call_count == 2
        for call in request.call_args_list:
            assert (call.kwargs.get("url") or call.args[1]).endswith("/stock/get")
            assert call.kwargs["params"]["secid"] == secid
        result = json.loads(capsys.readouterr().out)
        assert result["symbol"] == symbol and result["name"] == "示例"
        assert result["listing_date"] == "20251231" and result["industry"] == "示例行业"
        assert (result["total_shares"], result["float_shares"]) == (100, 80)
        assert (result["total_market_cap"], result["float_market_cap"]) == (300, 240)

    INFO = {"data": {"f57": "600519", "f58": "贵州茅台", "f127": "酿酒行业", "f189": 20010827}}

    def test_boards_filled_from_resolve(self):
        resolved = {
            "symbol": "600519",
            "market": "A",
            "sectors": [
                {"name": "酿酒行业", "source": "eastmoney", "board_type": "industry"},
                {"name": "白酒", "source": "efinance", "board_type": "concept"},
            ],
        }
        with (
            patch("_stock_providers._get_json", return_value=self.INFO),
            patch("tools.stock_data.resolve_stock_sectors", return_value=resolved),
        ):
            result = cmd_stock_info(Namespace(symbol="600519"))
        assert result["boards"] == ["酿酒行业", "白酒"]
        assert result["industry"] == "酿酒行业"

    def test_boards_absent_when_resolve_fails(self):
        with (
            patch("_stock_providers._get_json", return_value=self.INFO),
            patch("tools.stock_data.resolve_stock_sectors", side_effect=Exception("all sources down")),
        ):
            result = cmd_stock_info(Namespace(symbol="600519"))
        assert "boards" not in result
        assert "error" not in result and result["warnings"]
        assert result["industry"] == "酿酒行业"

    def test_zero_shares_are_data_even_with_nullable_labels(self):
        body = {"data": {"f57": "600519", "f58": None, "f189": None, "f85": 0}}
        with (
            patch("_stock_providers._get_json", return_value=body),
            patch("tools.stock_data.resolve_stock_sectors", return_value={"error": "down"}),
        ):
            result = cmd_stock_info(Namespace(symbol="sh600519"))
        assert "error" not in result
        assert result["float_shares"] == 0
        assert result["name"] is None and result["listing_date"] == ""

    def test_boards_reuse_info_map_single_fetch(self):
        """cmd_stock_info hands its already-parsed info_map down to the boards
        reverse map — eastmoney individual info must be fetched exactly once."""
        with (
            patch("_stock_providers._get_json", return_value=self.INFO) as fetch,
            patch(
                "tools.stock_data._stock_boards_efinance",
                return_value=[{"name": "白酒", "source": "efinance", "board_type": "concept"}],
            ),
            patch("tools.stock_data._stock_boards_xueqiu", return_value=[]),
            patch("tools.stock_data._stock_boards_from_cache", return_value=[]),
        ):
            result = cmd_stock_info(Namespace(symbol="600519"))
        assert fetch.call_count == 1
        assert result["industry"] == "酿酒行业"
        assert result["boards"] == ["酿酒行业", "白酒"]

    def test_boards_refetch_when_info_fetch_failed(self):
        """First fetch failed → info_map is None → resolve_stock_sectors fetches
        the individual info itself (standalone behavior unchanged)."""
        with (
            patch("_stock_providers._get_json", side_effect=[ValueError("blocked"), self.INFO]) as fetch,
            patch("tools.stock_data._stock_boards_efinance", return_value=[]),
            patch("tools.stock_data._stock_boards_xueqiu", return_value=[]),
            patch("tools.stock_data._stock_boards_from_cache", return_value=[]),
        ):
            result = cmd_stock_info(Namespace(symbol="600519"))
        assert fetch.call_count == 2
        assert "error" not in result and result["warnings"]
        assert result["boards"] == ["酿酒行业"]


class TestCmdStockInfoETF:
    """A missing NAV warns and leaves any usable stock information intact."""

    def _fund_info_df(self):
        import pandas as pd

        return pd.DataFrame(
            {
                "净值日期": [date(2026, 9, 18), date(2026, 9, 21)],
                "单位净值": [4.0, 4.05],
                "累计净值": [4.1, 4.15],
                "日增长率": [1.0, 1.25],
                "申购状态": ["开放申购", "开放申购"],
                "赎回状态": ["开放赎回", "开放赎回"],
            }
        )

    ETF_INFO = {"data": {"f57": "510300", "f58": "沪深300ETF", "f189": 20120528}}

    def test_etf_stock_info_has_nav_fields(self):
        mock_ak = MagicMock()
        mock_ak.fund_exchange_nav_hist_em.return_value = self._fund_info_df()
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            patch("_stock_providers._get_json", return_value=self.ETF_INFO),
            patch("tools.stock_data.resolve_stock_sectors", return_value={"symbol": "510300", "market": "A"}),
        ):
            result = cmd_stock_info(Namespace(symbol="510300"))
        assert result["name"] == "沪深300ETF"
        assert result["is_etf"] is True
        assert result["nav"] == 4.05  # latest row wins
        assert result["accumulated_nav"] == 4.15
        assert result["nav_date"] == "2026-09-21"
        mock_ak.fund_exchange_nav_hist_em.assert_called_once()
        assert mock_ak.fund_exchange_nav_hist_em.call_args.kwargs["fund"] == "510300"

    def test_etf_nav_alone_is_usable_for_prefixed_symbol(self):
        import pandas as pd

        mock_ak = MagicMock()
        mock_ak.fund_exchange_nav_hist_em.return_value = pd.DataFrame({"单位净值": [pd.NA], "累计净值": [4.15]})
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            patch("_stock_providers._get_json", return_value={"data": None}) as fetch,
            patch("tools.stock_data.resolve_stock_sectors", return_value={"error": "down"}),
        ):
            result = cmd_stock_info(Namespace(symbol="sh510300"))
        assert "error" not in result and result["warnings"]
        assert result["symbol"] == "sh510300" and result["nav"] is None
        assert result["accumulated_nav"] == 4.15
        assert fetch.call_args.args[1]["secid"] == "1.510300"
        assert mock_ak.fund_exchange_nav_hist_em.call_args.kwargs["fund"] == "510300"

    @pytest.mark.parametrize("name", ["   ", "沪深300ETF"])
    def test_etf_nav_date_without_values_reports_missing_nav(self, name, monkeypatch, capsys):
        import pandas as pd

        from tools import stock_data

        info = {"data": {"f57": "510300", "f189": None, "f58": name}}
        nav = pd.DataFrame({"净值日期": ["2026-09-21"], "单位净值": [float("nan")]})
        monkeypatch.setattr(sys, "argv", ["stock_data.py", "stock_info", "sh510300"])
        mock_ak = MagicMock()
        mock_ak.fund_exchange_nav_hist_em.side_effect = [nav, self._fund_info_df()]
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            patch("_stock_providers._get_json", side_effect=[info, self.ETF_INFO]) as fetch,
            patch("tools.stock_data.resolve_stock_sectors", return_value={"sectors": [{"name": " "}]}),
        ):
            if name.strip():
                stock_data.main()
            else:
                with pytest.raises(SystemExit) as exc:
                    stock_data.main()
                assert exc.value.code == 1
            recovered = cmd_stock_info(Namespace(symbol="510300"))
            repeated = cmd_stock_info(Namespace(symbol="sh510300"))
        result = json.loads(capsys.readouterr().out)
        assert "ETF NAV unavailable" in result["warnings"]
        assert "boards" not in result
        if name.strip():
            assert "error" not in result and result["name"] == name
        else:
            assert result["error"] and "basic information unavailable" in result["warnings"]
        assert recovered["name"] == "沪深300ETF"
        assert recovered["nav"] == repeated["nav"] == 4.05
        assert fetch.call_count == (1 if name.strip() else 2)
        assert mock_ak.fund_exchange_nav_hist_em.call_count == 2

    def test_etf_stock_info_nav_failure_degrades(self):
        """A failed nav fetch must not lose the rest of the info payload."""
        mock_ak = MagicMock()
        mock_ak.fund_exchange_nav_hist_em.side_effect = ConnectionError("blocked")
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            patch("_stock_providers._get_json", return_value=self.ETF_INFO),
            # skip the retry sleeps — the failure path is what is under test
            patch("_stock_providers._akshare_retry", side_effect=lambda fn, *args, **kw: fn(*args, **kw)),
            patch("tools.stock_data.resolve_stock_sectors", return_value={"symbol": "510300", "market": "A"}),
        ):
            result = cmd_stock_info(Namespace(symbol="510300"))
        assert result["is_etf"] is True
        assert result["name"] == "沪深300ETF"
        assert "error" not in result and result["warnings"]
        assert "nav" not in result
        assert "nav_date" not in result

    def test_stock_stock_info_has_no_etf_fields(self):
        """Plain A-share stock_info is unchanged: no fund nav call, no ETF-only keys."""
        mock_ak = MagicMock()
        mock_ak.fund_exchange_nav_hist_em.side_effect = AssertionError("fund api must not be called for stock")
        with (
            patch.dict(sys.modules, {"akshare": mock_ak}),
            patch("_stock_providers._get_json", return_value={"data": {"f57": "600519", "f58": "贵州茅台"}}),
            patch("tools.stock_data.resolve_stock_sectors", return_value={"symbol": "600519", "market": "A"}),
        ):
            result = cmd_stock_info(Namespace(symbol="600519"))
        assert result["name"] == "贵州茅台"
        for key in ("is_etf", "nav", "accumulated_nav", "nav_date"):
            assert key not in result
        mock_ak.fund_exchange_nav_hist_em.assert_not_called()


# --------------- tencent / sina providers + sticky ordering (issue #25) ---------------


def _tencent_quote_payload(fields: dict, vname: str = "sh600519") -> bytes:
    """Build a gtimg `v_<vname>="..."` body with the given field indices set."""
    f = [""] * max(50, max(fields) + 1)
    f[0] = "1"
    for idx, val in fields.items():
        f[idx] = val
    return f'v_{vname}="{"~".join(f)}";'.encode("gbk")


class TestQuoteTencent:
    _FIELDS = {
        1: "贵州茅台",
        2: "600519",
        3: "1258.75",
        4: "1272.75",
        5: "1273.93",
        6: "23438",
        30: "20260916143406",
        31: "-14.00",
        32: "-1.10",
        33: "1274.98",
        34: "1254.10",
        37: "295576",  # 万元
        38: "0.19",
        39: "19.32",
        43: "1.64",
        45: "15735.40",  # 亿元
        46: "6.26",
    }

    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(content=_tencent_quote_payload(self._FIELDS))
        result = _quote_tencent("600519")
        assert result["name"] == "贵州茅台"
        assert result["price"] == 1258.75
        assert result["change"] == -14.0
        assert result["change_pct"] == -1.1
        assert result["volume"] == 23438
        assert result["turnover"] == 295576e4  # 万元 → 元
        assert result["market_cap"] == 15735.40e8  # 亿元 → 元
        assert result["pe"] == 19.32
        assert result["pe_basis"] == "unknown"
        assert result["pb"] == 6.26
        assert result["prev_close"] == 1272.75

    @patch("requests.get")
    def test_uses_exchange_prefixed_code(self, mock_get):
        mock_get.return_value = MagicMock(content=_tencent_quote_payload(self._FIELDS))
        _quote_tencent("000858")
        assert "q=sz000858" in mock_get.call_args[0][0]

    @patch("requests.get")
    def test_short_payload_no_index_error(self, mock_get):
        """Short payloads (e.g. indices) lack the pb tail — padding must prevent IndexError."""
        fields = ["1", "上证指数", "000001", "3891.60", "3864.28", "3861.75", "459125108"] + ["0.00"] * 28
        mock_get.return_value = MagicMock(content=f'v_sh000001="{"~".join(fields)}";'.encode("gbk"))
        result = _quote_tencent("sh000001")
        assert result["name"] == "上证指数"
        assert result["price"] == 3891.6
        assert result["pb"] is None

    @patch("requests.get")
    def test_etf_flag_set(self, mock_get):
        """Parity with _quote_eastmoney: ETF quotes carry is_etf on every leg."""
        mock_get.return_value = MagicMock(content=_tencent_quote_payload(self._FIELDS))
        assert _quote_tencent("510300")["is_etf"] is True
        assert "is_etf" not in _quote_tencent("600519")

    @patch("requests.get")
    def test_etf_carries_iopv_and_premium(self, mock_get):
        """Tencent ETF payloads carry IOPV at f[78] — the single-symbol leg keeps the
        fund_etf_spot_em contract (premium positive = 溢价) without the full-market page."""
        fields = {**self._FIELDS, 3: "4.114", 73: "45817687700", 78: "4.1178"}
        mock_get.return_value = MagicMock(content=_tencent_quote_payload(fields, "sh510300"))
        result = _quote_tencent("510300")
        assert result["iopv"] == 4.1178
        assert result["fund_shares"] == 45817687700  # get_etf_details reads this when Tencent answers
        assert result["premium_discount_rate"] == pytest.approx((4.114 - 4.1178) / 4.1178 * 100, abs=1e-4)
        mock_get.return_value = MagicMock(content=_tencent_quote_payload({**fields, 78: ""}, "sh511880"))
        money = _quote_tencent("511880")
        assert money["iopv"] is None and money["premium_discount_rate"] is None
        mock_get.return_value = MagicMock(content=_tencent_quote_payload(self._FIELDS))
        assert "iopv" not in _quote_tencent("600519")

    @patch("requests.get")
    def test_unknown_symbol_raises(self, mock_get):
        mock_get.return_value = MagicMock(content=b'v_pv_none_match="1";')
        with pytest.raises(ValueError, match="no quote"):
            _quote_tencent("999999")


@pytest.mark.parametrize("symbol", ["00700.HK", "0700.HK", "700.hk", "000700.HK"])
def test_hk_quote_tencent_fallback_without_keys(monkeypatch, symbol):
    """Captured HK quote: shares and HKD, unlike A-share lots and ten-thousand CNY."""
    payload = (
        'v_r_hk00700="100~腾讯控股~00700~420.800~425.800~421.000~5387197.0~0~0~420.800~0~0~0~0~0~0~0~0~0~'
        "420.800~0~0~0~0~0~0~0~0~0~5387197.0~2026/10/13 10:55:14~-5.000~-1.17~425.000~419.800~420.800~"
        "5387197.0~2275850477.730~0~15.37~~0~0~1.22~38261.7127~38261.7127~TENCENT~1.26~658.700~411.000~"
        "1.20~12.71~0~0~0~0~0~14.11~2.94~0.06~100~-29.12~-1.73~GP~20.41~11.00~-4.32~-2.28~-11.93~"
        '9092612336.00~9092612336.00~14.56~5.315~422.455~-30.41~HKD~1~30";'
    ).encode("gbk")
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    monkeypatch.delenv("LONGBRIDGE_APP_KEY", raising=False)
    with (
        patch("_stock_quotes._quote_yfinance", side_effect=ValueError("Too Many Requests")),
        patch("requests.get", return_value=MagicMock(content=payload)) as get,
        patch("_stock_quotes._quote_finnhub", side_effect=AssertionError("should not need a key")) as fh,
        patch("_stock_quotes._quote_longbridge", side_effect=AssertionError("should not need a key")) as lb,
    ):
        result = quote_yf(symbol)
    get.assert_called_once_with("https://qt.gtimg.cn/q=r_hk00700", timeout=10)
    fh.assert_not_called()
    lb.assert_not_called()
    assert result == {
        "symbol": symbol,
        "data_as_of": "2026-10-13T10:55:14+08:00",
        "name": "腾讯控股",
        "price": 420.8,
        "change": -5.0,
        "change_pct": -1.17,
        "volume": 5387197.0,
        "turnover": 2275850477.73,
        "high": 425.0,
        "low": 419.8,
        "open": 421.0,
        "prev_close": 425.8,
        "market_cap": pytest.approx(3826171270000.0),
        "pe": 15.37,
        "pe_basis": "unknown",
        "pb": None,  # f[47] is dividend yield in Tencent's official HK_SQT_MAP, not PB
        "turnover_rate": None,
        "volume_ratio": None,
        "amplitude": 1.22,
    }


@pytest.mark.parametrize("symbol", ["00700.HK", "AAPL", "7203.T", "005930.KS", "2330.TW"])
def test_quote_yfinance_success_does_not_call_tencent(symbol):
    with (
        patch("_stock_quotes._quote_yfinance", return_value={"price": 420.2}),
        patch("requests.get") as get,
    ):
        assert quote_yf(symbol) == {"price": 420.2}
    get.assert_not_called()


@pytest.mark.parametrize("symbol", ["7203.T", "005930.KS", "2330.TW"])
def test_non_hk_quote_failure_does_not_call_tencent(symbol):
    with (
        patch("_stock_quotes._quote_yfinance", side_effect=ValueError("yf down")),
        patch("_stock_quotes._quote_finnhub", side_effect=ValueError("fh down")),
        patch("_stock_quotes._quote_longbridge", side_effect=ValueError("lb down")),
        patch("_stock_quotes._quote_alphavantage", side_effect=ValueError("av down")),
        patch("requests.get") as get,
        pytest.raises(RuntimeError, match="yf down"),
    ):
        quote_yf(symbol)
    get.assert_not_called()


@pytest.mark.parametrize("failure", ["missing", "0", "N/A", "nan", "inf", "http_error"])
def test_hk_unusable_tencent_quote_continues_to_longbridge(failure):
    response = MagicMock(content=b'v_pv_none_match="1";')
    if failure in ("0", "N/A", "nan", "inf"):
        response.content = _tencent_quote_payload({1: "腾讯控股", 2: "00700", 3: failure}, "hk00700")
    if failure == "http_error":
        import requests

        response.raise_for_status.side_effect = requests.HTTPError("503 Service Unavailable")
    with (
        patch("_stock_quotes._quote_yfinance", side_effect=ValueError("yf down")),
        patch("requests.get", return_value=response),
        patch("_stock_quotes._quote_finnhub", side_effect=ValueError("fh down")),
        patch("_stock_quotes._quote_longbridge", return_value={"price": 420.2}) as lb,
    ):
        assert quote_yf("00700.HK") == {"price": 420.2}
    lb.assert_called_once_with("00700.HK")


@pytest.mark.parametrize("symbol", ["foo.HK", "123456.HK", "700,sh600519.HK"])
def test_tencent_invalid_hk_symbol_does_not_request(symbol):
    with patch("requests.get") as get, pytest.raises(ValueError, match="invalid HK symbol"):
        _quote_tencent(symbol)
    get.assert_not_called()


def test_tencent_short_hk_quote_has_null_optional_fields():
    fields = ["100", "腾讯控股", "00700", "420.200"] + [""] * 31
    with patch("requests.get", return_value=MagicMock(content=f'v_hk00700="{"~".join(fields)}";'.encode("gbk"))):
        result = _quote_tencent("00700.HK")
    assert result["price"] == 420.2
    assert result["pb"] is None
    assert result["market_cap"] is None
    assert result["turnover"] is None


def _tencent_us_quote():
    fields = {1: "苹果", 2: "AAPL.OQ", 3: "354.88", 4: "355.36", 5: "357.81", 6: "31874978"}
    fields.update({30: "2026-11-12 16:00:01", 31: "-0.48", 32: "-0.14", 33: "359.37", 34: "354.41"})
    fields.update({37: "11361383723", 38: "0.22", 39: "39.52", 45: "51571.80748", 46: "Apple Inc."})
    return MagicMock(content=_tencent_quote_payload(fields, "usAAPL"))


def test_tencent_us_quote_uses_dollar_units_and_new_york_time():
    with patch("requests.get", return_value=_tencent_us_quote()) as get:
        result = _quote_tencent("AAPL")
    get.assert_called_once_with("https://qt.gtimg.cn/q=usAAPL", timeout=10)
    assert (result["price"], result["change_pct"], result["prev_close"]) == (354.88, -0.14, 355.36)
    assert result["turnover"] == 11361383723
    assert result["market_cap"] == pytest.approx(5.157180748e12)
    assert (result["pb"], result["turnover_rate"], result["volume_ratio"]) == (None, None, None)
    assert result["data_as_of"] == "2026-11-12T16:00:01-05:00"


def test_tencent_us_class_share_uses_dot():
    with patch("requests.get", return_value=_tencent_us_quote()) as get:
        _quote_tencent("BRK-B")
    assert get.call_args.args[0] == "https://qt.gtimg.cn/q=usBRK.B"


@pytest.mark.parametrize("symbol", ["^GSPC", "AAPL,sh600519", "TOOLONGNAME"])
def test_tencent_invalid_us_symbol_does_not_request(symbol):
    with patch("requests.get") as get, pytest.raises(ValueError, match="invalid US symbol"):
        _quote_tencent(symbol)
    get.assert_not_called()


def test_tencent_hk_kline_reads_forward_adjusted_endpoint():
    body = {
        "code": 0,
        "data": {"hk00700": {"qfqday": [["2026-11-13", "393.0", "386.6", "395.2", "385.6", "31493353"]]}},
    }
    with patch("requests.get", return_value=MagicMock(json=lambda: body)) as get:
        result = _kline_tencent("0700.HK", "daily", 1)
    assert get.call_args.args[0] == "https://web.ifzq.gtimg.cn/appstock/app/hkfqkline/get"
    assert get.call_args.kwargs["params"]["param"] == "hk00700,day,,,1,qfq"
    assert result == [
        {
            "date": "2026-11-13",
            "open": 393.0,
            "high": 395.2,
            "low": 385.6,
            "close": 386.6,
            "volume": 31493353.0,
            "adjusted": "qfq",
        }
    ]


def test_tencent_hk_kline_rejects_raw_only_series():
    body = {"code": 0, "data": {"hk00700": {"day": [["2026-11-13", "393.0", "386.6", "395.2", "385.6", "1"]]}}}
    with patch("requests.get", return_value=MagicMock(json=lambda: body)), pytest.raises(ValueError):
        _kline_tencent("00700.HK", "daily", 1)


def test_tencent_us_kline_uses_exchange_code_from_quote():
    rows = [["2026-11-12", "357.81", "354.88", "359.37", "354.41", "31874978", {"FHcontent": "每股分配0.27美元"}]]
    kline = MagicMock(json=lambda: {"code": 0, "data": {"usAAPL.OQ": {"qfqweek": rows}}})
    with patch("requests.get", side_effect=[_tencent_us_quote(), kline]) as get:
        result = _kline_tencent("AAPL", "weekly", 1)
    assert get.call_args.args[0] == "https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get"
    assert get.call_args.kwargs["params"]["param"] == "usAAPL.OQ,week,,,1,qfq"
    assert (result[0]["close"], result[0]["adjusted"]) == (354.88, "qfq")


def test_hk_kline_falls_back_to_tencent_before_keyed_sources():
    with (
        patch("_stock_klines._kline_yfinance", side_effect=ValueError("yf down")),
        patch("_stock_klines._kline_tencent", return_value=[{"close": 386.6, "adjusted": "qfq"}]) as tx,
        patch("_stock_klines._kline_finnhub") as fh,
    ):
        result = cmd_kline(Namespace(symbol="00700.HK", period="daily", count=1))
    tx.assert_called_once_with("00700.HK", "daily", 60)
    fh.assert_not_called()
    assert (result[0]["source"], result[0]["adjusted"]) == ("tencent", "qfq")


def test_us_chain_tries_tencent_after_keyed_sources_and_before_alphavantage():
    with (
        patch("_stock_quotes._quote_yfinance", side_effect=ValueError("yf down")),
        patch("_stock_quotes._quote_finnhub", side_effect=ValueError("fh down")) as fh,
        patch("_stock_quotes._quote_longbridge", side_effect=ValueError("lb down")) as lb,
        patch("_stock_quotes._quote_tencent", return_value={"price": 354.88}) as tx,
        patch("_stock_quotes._quote_alphavantage") as av,
    ):
        assert quote_yf("AAPL") == {"price": 354.88}
    fh.assert_called_once()
    lb.assert_called_once()
    tx.assert_called_once_with("AAPL")
    av.assert_not_called()


class TestKlineTencent:
    def _response(self, key="qfqday", code="sh600519"):
        return {
            "code": 0,
            "msg": "",
            "data": {
                code: {
                    key: [
                        ["2026-09-15", "1281.000", "1272.750", "1284.500", "1271.280", "13762.000"],
                        ["2026-09-16", "1273.93", "1258.75", "1274.98", "1254.10", "23438"],
                    ]
                }
            },
        }

    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: self._response())
        result = _kline_tencent("600519", "daily", 5)
        assert len(result) == 2
        # tencent row order is [date, open, close, high, low, volume]
        assert result[0] == {
            "date": "2026-09-15",
            "open": 1281.0,
            "high": 1284.5,
            "low": 1271.28,
            "close": 1272.75,
            "volume": 13762.0,
        }

    @patch("requests.get")
    def test_weekly_uses_week_param(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: self._response(key="qfqweek"))
        result = _kline_tencent("600519", "weekly", 5)
        assert len(result) == 2
        assert ",week," in mock_get.call_args.kwargs["params"]["param"]

    @patch("requests.get")
    def test_rejects_raw_stock_key(self, mock_get):
        """BSE codes have no qfq series — the endpoint answers with a plain `day` key."""
        mock_get.return_value = MagicMock(json=lambda: self._response(key="day", code="bj920001"))
        with pytest.raises(ValueError, match="required adjustment"):
            _kline_tencent("920001", "daily", 5)

    @patch("requests.get")
    def test_api_error_raises(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: {"code": 1, "msg": "bad param"})
        with pytest.raises(ValueError, match="^tencent kline failed$"):
            _kline_tencent("600519", "daily", 5)

    @patch("requests.get")
    def test_empty_rows_raise(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: {"code": 0, "data": {"sh600519": {}}})
        with pytest.raises(ValueError, match="empty data"):
            _kline_tencent("600519", "daily", 5)


class TestQuoteSina:
    _PAYLOAD = (
        "贵州茅台,1273.930,1272.750,1258.750,1274.980,1254.100,1258.750,1258.800,2343752,2955763682.000,"
        + ",".join(["100"] * 20)
        + ",2026-09-16,14:34:06,00,"
    )

    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(content=f'var hq_str_sh600519="{self._PAYLOAD}";'.encode("gbk"))
        result = _quote_sina("600519")
        assert result["name"] == "贵州茅台"
        assert result["price"] == 1258.75
        assert result["prev_close"] == 1272.75
        assert result["change"] == pytest.approx(-14.0)
        assert result["change_pct"] == pytest.approx(-1.1, abs=0.01)
        assert result["volume"] == 23437.52  # 股 → 手
        assert result["turnover"] == 2955763682.0  # already 元
        assert result["open"] == 1273.93
        assert result["high"] == 1274.98

    @patch("requests.get")
    def test_sends_referer_header(self, mock_get):
        """hq.sinajs.cn answers 403 without a finance.sina.com.cn Referer."""
        mock_get.return_value = MagicMock(content=f'var hq_str_sh600519="{self._PAYLOAD}";'.encode("gbk"))
        _quote_sina("600519")
        assert mock_get.call_args.kwargs["headers"]["Referer"] == "https://finance.sina.com.cn"

    @patch("requests.get")
    def test_empty_payload_raises(self, mock_get):
        mock_get.return_value = MagicMock(content=b'var hq_str_sh999999="";')
        with pytest.raises(ValueError, match="no quote"):
            _quote_sina("999999")


class TestKlineSina:
    _JSONP = (
        "/*<script>location.href='//sina.com';</script>*/\n"
        'var _k=([{"day":"2026-09-15","open":"1281.000","high":"1284.500","low":"1271.280",'
        '"close":"1272.750","volume":"1376172"},'
        '{"day":"2026-09-16","open":"1273.93","high":"1274.98","low":"1254.10",'
        '"close":"1258.75","volume":"2343752"}]);'
    )

    @patch("requests.get")
    def test_parses_jsonp_with_comment_prefix(self, mock_get):
        mock_get.return_value = MagicMock(text=self._JSONP)
        result = _kline_sina("600519", "daily", 5)
        assert len(result) == 2
        assert result[0]["date"] == "2026-09-15"
        assert result[0]["close"] == 1272.75
        assert result[0]["volume"] == 13761.72  # 股 → 手

    @patch("requests.get")
    def test_non_daily_raises_without_http(self, mock_get):
        with pytest.raises(ValueError, match="daily"):
            _kline_sina("600519", "weekly", 5)
        mock_get.assert_not_called()

    @patch("requests.get")
    def test_empty_raises(self, mock_get):
        mock_get.return_value = MagicMock(text="var _k=([]);")
        with pytest.raises(ValueError, match="empty data"):
            _kline_sina("600519", "daily", 5)

    @patch("requests.get")
    def test_unparseable_raises(self, mock_get):
        mock_get.return_value = MagicMock(text="<html>403</html>")
        with pytest.raises(ValueError, match="unparseable"):
            _kline_sina("600519", "daily", 5)


class TestStickyFailover:
    """Sticky ordering: the last winning source is tried first next time (and next
    process — the record lives on disk), so a chronically-dead provider stops adding
    latency to every call."""

    def _make_fn(self, calls, name, ok):
        def fn():
            calls.append(name)
            if not ok:
                raise ValueError(f"{name} down")
            return {"src": name}

        return fn

    def test_winner_recorded_and_promoted_next_call(self):
        calls = []
        sources = [("a", self._make_fn(calls, "a", False)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote_a:x") == {"src": "b"}
        assert calls == ["a", "b"]

        # next call: b jumps the queue even though listed second
        calls.clear()
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote_a:x") == {"src": "b"}
        assert calls == ["b"]

    def test_dead_sticky_falls_through_and_new_winner_replaces(self):
        calls = []
        sources = [("a", self._make_fn(calls, "a", False)), ("b", self._make_fn(calls, "b", True))]
        _failover(sources, label="quote_a:x")

        # b (sticky) now dies; a recovers → a wins and becomes the new sticky source
        calls.clear()
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", False))]
        assert _failover(sources, label="quote_a:x") == {"src": "a"}
        assert calls == ["b", "a"]

        calls.clear()
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote_a:x") == {"src": "a"}
        assert calls == ["a"]

    @pytest.mark.parametrize("sticky", ["akshare", "efinance", "sina"])
    def test_sticky_does_not_preempt_single_symbol_tencent(self, tmp_path, sticky):
        (tmp_path / "sticky-quote_a.json").write_text(json.dumps(sticky), encoding="utf-8")
        calls = []
        sources = [
            ("tencent", self._make_fn(calls, "tencent", True)),
            (sticky, self._make_fn(calls, sticky, True)),
        ]
        assert _failover(sources, label="quote_a:600519") == {"src": "tencent"}
        assert calls == ["tencent"]

    def test_sticky_persisted_to_disk(self, tmp_path):

        _failover([("a", lambda: None), ("b", lambda: {"ok": 1})], label="quote_a:x")
        assert json.loads((tmp_path / "sticky-quote_a.json").read_text(encoding="utf-8")) == "b"

    def test_chain_key_ignores_symbol(self):
        """quote_a:600519 and quote_a:000858 share one sticky entry — the point is
        remembering which *provider* is reachable from this network, not per-stock."""
        calls = []
        sources = [("a", self._make_fn(calls, "a", False)), ("b", self._make_fn(calls, "b", True))]
        _failover(sources, label="quote_a:600519")
        calls.clear()
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote_a:000858") == {"src": "b"}
        assert calls == ["b"]

    def test_unknown_sticky_entry_keeps_declared_order(self, tmp_path):
        (tmp_path / "sticky-quote_a.json").write_text(json.dumps("gone"), encoding="utf-8")
        calls = []
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote_a:x") == {"src": "a"}
        assert calls == ["a"]

    def test_corrupt_sticky_file_ignored(self, tmp_path):
        (tmp_path / "sticky-quote_a.json").write_text("not json", encoding="utf-8")
        result = _failover([("a", lambda: {"ok": 1})], label="quote_a:x")
        assert result == {"ok": 1}

    def test_yf_chains_are_not_sticky(self, tmp_path):
        """HK/US chains (label `quote:`/`kline:`) keep declared order: a transient
        yfinance blip must not promote a sparser fallback for the rest of the day."""
        calls = []
        sources = [("a", self._make_fn(calls, "a", False)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote:AAPL") == {"src": "b"}
        assert not list(tmp_path.glob("sticky-*.json")), "no sticky entry written for yf chains"

        calls.clear()
        sources = [("a", self._make_fn(calls, "a", True)), ("b", self._make_fn(calls, "b", True))]
        assert _failover(sources, label="quote:AAPL") == {"src": "a"}
        assert calls == ["a"]

    def test_etf_quote_chain_is_not_sticky(self, tmp_path):
        """The ETF fund-spot source carries iopv/fund_shares — a one-off fallback win
        must not demote it for the rest of the TTL."""
        calls = []
        sources = [("fund", self._make_fn(calls, "fund", False)), ("alt", self._make_fn(calls, "alt", True))]
        assert _failover(sources, label="quote_a_etf:510300") == {"src": "alt"}
        assert not list(tmp_path.glob("sticky-*.json"))

        calls.clear()
        sources = [("fund", self._make_fn(calls, "fund", True)), ("alt", self._make_fn(calls, "alt", True))]
        assert _failover(sources, label="quote_a_etf:510300") == {"src": "fund"}
        assert calls == ["fund"]

    def test_sticky_marker_not_refreshed_when_winner_unchanged(self, tmp_path):
        """Re-writing the marker on every sticky win would reset its mtime forever, so a
        stale preference could never age out; only a changed winner is written."""
        _failover([("a", lambda: None), ("b", lambda: {"ok": 1})], label="quote_a:x")
        marker = tmp_path / "sticky-quote_a.json"
        with patch("_stock_providers._disk_cache_set") as mock_set:
            _failover([("a", lambda: {"ok": 1}), ("b", lambda: {"ok": 1})], label="quote_a:x")
        mock_set.assert_not_called()
        assert json.loads(marker.read_text(encoding="utf-8")) == "b"

    def test_short_term_data_chains_are_sticky(self):
        """sector_rankings/dragon_tiger/hot_stocks lead with eastmoney, whose
        rate-limiting is chronic — the winner must jump the queue on the next call."""
        for label in ("hot_stocks", "dragon_tiger:2026-09-17", "sector_rankings:concept"):
            calls = []
            sources = [("em", self._make_fn(calls, "em", False)), ("alt", self._make_fn(calls, "alt", True))]
            assert _failover(sources, label=label) == {"src": "alt"}
            assert calls == ["em", "alt"]

            calls.clear()
            sources = [("em", self._make_fn(calls, "em", True)), ("alt", self._make_fn(calls, "alt", True))]
            assert _failover(sources, label=label) == {"src": "alt"}
            assert calls == ["alt"], label


class TestCnCode:
    def test_stock_prefixes(self):
        assert _cn_code("600519") == "sh600519"
        assert _cn_code("000858") == "sz000858"
        assert _cn_code("920001") == "bj920001"

    def test_ambiguous_bare_codes_stay_shenzhen_stocks(self):
        assert _cn_code("000001") == "sz000001"
        assert _cn_code("000016") == "sz000016"

    def test_explicit_index_prefix_is_preserved(self):
        assert _cn_code("sh000001") == "sh000001"
        assert _cn_code("sz399006") == "sz399006"


class TestCmdQuoteStaleMarker:
    """Quotes carry no date of their own — outside a live session cmd_quote annotates
    the payload with as_of/stale so the last trading day's close can't pass as live."""

    def _patch_calendar(self, monkeypatch, phase, date="2026-09-19", prev="2026-09-18"):
        monkeypatch.setattr(
            "trading_calendar.market_phase",
            lambda market: {"market": market, "date": date, "phase": phase},
        )
        monkeypatch.setattr(
            "trading_calendar.prev_trading_days", lambda market, count=1, from_date=None: [prev] if prev else []
        )

    def test_closed_market_annotates_as_of(self, monkeypatch):
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"symbol": symbol, "price": 1257.12})
        self._patch_calendar(monkeypatch, "closed")
        result = cmd_quote(Namespace(symbol="600519"))
        assert result["stale"] is True
        assert result["as_of"] == "2026-09-18"
        assert result["price"] == 1257.12
        assert "note" in result

    @pytest.mark.parametrize("phase", ["morning", "lunch_break", "afternoon", "intraday", "post_market"])
    def test_live_or_same_day_phases_have_no_marker(self, monkeypatch, phase):
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"symbol": symbol, "price": 1257.12})
        self._patch_calendar(monkeypatch, phase, date="2026-09-18")
        result = cmd_quote(Namespace(symbol="600519"))
        assert "stale" not in result
        assert "as_of" not in result

    def test_pre_market_annotates_previous_trading_day(self, monkeypatch):
        monkeypatch.setattr("_stock_quotes.quote_yf", lambda symbol, **_kw: {"symbol": symbol, "price": 336.13})
        self._patch_calendar(monkeypatch, "pre_market", date="2026-09-21", prev="2026-09-18")
        result = cmd_quote(Namespace(symbol="AAPL"))
        assert result["stale"] is True
        assert result["as_of"] == "2026-09-18"

    def test_no_previous_trading_day_no_marker(self, monkeypatch):
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"symbol": symbol, "price": 1257.12})
        self._patch_calendar(monkeypatch, "closed", prev=None)
        result = cmd_quote(Namespace(symbol="600519"))
        assert "stale" not in result
        assert "as_of" not in result

    def test_calendar_unavailable_keeps_quote_clean(self, monkeypatch):
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"symbol": symbol, "price": 1257.12})
        monkeypatch.setattr("trading_calendar.market_phase", lambda market: {"market": market, "error": "no calendar"})
        result = cmd_quote(Namespace(symbol="600519"))
        assert "stale" not in result
        assert result["price"] == 1257.12

    def test_a_share_maps_to_cn_calendar(self, monkeypatch):
        seen = {}
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"symbol": symbol, "price": 1.0})

        def fake_phase(market):
            seen["market"] = market
            return {"market": market, "date": "2026-09-18", "phase": "morning"}

        monkeypatch.setattr("trading_calendar.market_phase", fake_phase)
        cmd_quote(Namespace(symbol="600519"))
        assert seen["market"] == "CN"

    def test_error_result_not_annotated(self, monkeypatch):
        monkeypatch.setattr("_stock_quotes.quote_a", lambda symbol, **_kw: {"error": "all sources down"})
        self._patch_calendar(monkeypatch, "closed")
        result = cmd_quote(Namespace(symbol="600519"))
        assert result == {"error": "all sources down"}


class TestChainSocketTimeout:
    """kline_a/quote_a wrap their failover chains in socket_timeout(25) — akshare's
    spot/hist calls carry no per-request timeout, so without the guard a blackholed
    eastmoney leg hangs until the kernel TCP timeout and eats the whole budget."""

    def test_socket_timeout_restores_on_exception(self, record_socket_timeout):
        from tools._subproc import socket_timeout

        seen = record_socket_timeout()
        with pytest.raises(ValueError, match="boom"), socket_timeout(25):
            raise ValueError("boom")
        assert seen == [25, None]

    def test_kline_a_bounds_and_restores(self, record_socket_timeout):
        seen = record_socket_timeout()
        with patch("_stock_providers._failover", return_value=[{"close": 1}]):
            assert kline_a("600519", "daily", 5) == [{"close": 1}]
        assert seen == [25, None]

    def test_kline_a_restores_when_all_legs_fail(self, record_socket_timeout):
        seen = record_socket_timeout()
        with (
            patch("_stock_providers._failover", side_effect=RuntimeError("all down")),
            pytest.raises(RuntimeError, match="all down"),
        ):
            kline_a("600519", "daily", 5)
        assert seen == [25, None]

    def test_quote_a_bounds_and_restores(self, record_socket_timeout):
        seen = record_socket_timeout()
        with patch("_stock_providers._failover", return_value={"price": 100}):
            assert quote_a("600519") == {"price": 100}
        assert seen == [25, None]

    def test_quote_a_restores_when_all_legs_fail(self, record_socket_timeout):
        seen = record_socket_timeout()
        with (
            patch("_stock_providers._failover", side_effect=RuntimeError("all down")),
            pytest.raises(RuntimeError, match="all down"),
        ):
            quote_a("600519")
        assert seen == [25, None]

    def test_prefixed_quote_chain_also_bounded(self, record_socket_timeout):
        seen = record_socket_timeout()
        with patch("_stock_providers._failover", return_value={"price": 3891.6}):
            assert quote_a("sh000001") == {"price": 3891.6}
        assert seen == [25, None]

    def test_snapshot_uses_shared_guard(self, record_socket_timeout):
        from tools.stock_data import cmd_market_snapshot

        seen = record_socket_timeout()
        with patch("_stock_providers._failover", return_value=(1, [{"symbol": "600519"}])):
            assert cmd_market_snapshot(Namespace(market="A", filters="{}"))["rows"] == [{"symbol": "600519"}]
        assert seen == [25, None]


class TestCapitalFlowMarketDetection:
    """cmd_capital_flow must route through _cn_code: bare 9/5-prefix SH codes, BSE
    (43/81-83/87/88/92) and prefixed input (sh600519) all resolve; akshare wants the
    bare 6-digit stock plus market ∈ {sh, sz, bj}."""

    def _capture(self, monkeypatch):
        import pandas as pd

        captured = {}

        def fake_retry(fn, *args, **kw):
            captured.update(zip(("stock", "market"), args), **kw)
            return pd.DataFrame({"日期": ["2026-09-18"], "主力净流入-净额": [1.0e6]})

        monkeypatch.setattr("_stock_providers._akshare_retry", fake_retry)
        return captured

    @pytest.mark.parametrize(
        ("symbol", "market", "stock"),
        [
            ("600519", "sh", "600519"),
            ("900901", "sh", "900901"),  # 9-prefix Shanghai
            ("510300", "sh", "510300"),  # 5-prefix Shanghai fund
            ("000858", "sz", "000858"),
            ("430047", "bj", "430047"),  # BSE
            ("920001", "bj", "920001"),
            ("sh600519", "sh", "600519"),  # prefixed input
            ("SZ000858", "sz", "000858"),
        ],
    )
    def test_market_and_bare_stock(self, monkeypatch, symbol, market, stock):
        captured = self._capture(monkeypatch)
        result = cmd_capital_flow(Namespace(symbol=symbol, mode="detail"))
        assert captured == {"stock": stock, "market": market}
        assert result[0]["main_net_inflow"] == 1.0e6


class TestFinancialsAKeys:
    """financials_a's empty-data and exception branches used different keys
    (error vs note) — both branches now carry both keys so either consumer works."""

    def test_empty_data_has_error_and_note(self, monkeypatch):
        import pandas as pd

        mock_ak = MagicMock()
        mock_ak.stock_financial_analysis_indicator.return_value = pd.DataFrame()
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            from tools.stock_data import financials_a

            result = financials_a("600519")
        assert result["error"] == "No financial data"
        assert result["note"] == "No financial data"

    def test_exception_has_error_and_note(self, monkeypatch):
        monkeypatch.setattr("tools.stock_data.time.sleep", lambda s, **_kw: None)
        mock_ak = MagicMock()
        mock_ak.stock_financial_analysis_indicator.side_effect = ConnectionError("blocked")
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            from tools.stock_data import financials_a

            result = financials_a("600519")
        assert result["error"] == "Financial data unavailable"
        assert result["note"] == "Financial data unavailable"


def _financials_a_df():
    import pandas as pd

    return pd.DataFrame(
        {
            "日期": ["2025-03-31", "2024-12-31", "2024-09-30"],
            "净资产收益率(%)": [10.0, 9.0, 8.0],
            "销售净利率(%)": [50.0, 49.0, 48.0],
            "销售毛利率(%)": [90.0, 89.0, 88.0],
            "资产负债率(%)": [20.0, 21.0, 22.0],
            "流动比率": [3.0, 2.9, 2.8],
        }
    )


class TestFinancialsAStartYear:
    """Sina pages are per report year: fetch from the current year back only as far as periods need."""

    def _run(self, monkeypatch, published, **kwargs):
        import pandas as pd

        from tools import stock_data

        starts = []

        def fake(symbol, start_year):
            starts.append(int(start_year))
            return pd.DataFrame(
                {"日期": [d for d in published if int(d[:4]) >= int(start_year)], "净资产收益率(%)": 1.0}
            )

        mock_ak = MagicMock()
        mock_ak.stock_financial_analysis_indicator.side_effect = fake
        monkeypatch.setattr("_stock_providers._cn_now", lambda: datetime(2026, 11, 17))
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            result = stock_data.financials_a("600519", **kwargs)
        return starts, result

    def test_falls_back_one_year_when_current_year_not_out(self, monkeypatch):
        starts, result = self._run(monkeypatch, ["2025-09-30", "2025-06-30"])
        assert starts == [2026, 2025]
        assert result["report_date"] == "2025-09-30"

    def test_default_fetches_current_year_only(self, monkeypatch):
        starts, result = self._run(monkeypatch, ["2026-09-30", "2026-06-30", "2025-12-31"])
        assert starts == [2026]
        assert result["report_date"] == "2026-09-30"

    def test_quarterly_periods_span_years(self, monkeypatch):
        starts, result = self._run(
            monkeypatch,
            ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"]
            + ["2025-06-30", "2025-03-31", "2024-12-31"],
            periods=8,
        )
        assert starts == [2025, 2024]
        assert result["available_periods"] == 8

    def test_annual_steps_back_until_report_published(self, monkeypatch):
        starts, result = self._run(monkeypatch, ["2026-03-31", "2025-09-30", "2024-12-31"], annual=True)
        assert starts == [2025, 2024]
        assert result["report_date"] == "2024-12-31"


class TestFinancialsPeriodsA:
    """--periods N>1 accumulates a `periods` list (latest first) from the
    multi-period akshare DataFrame; the default single-period output must
    stay byte-for-byte compatible (no `periods` key)."""

    def _run(self, periods=1):
        mock_ak = MagicMock()
        mock_ak.stock_financial_analysis_indicator.return_value = _financials_a_df()
        with patch.dict(sys.modules, {"akshare": mock_ak}):
            from tools.stock_data import financials_a

            return financials_a("600519", periods=periods)

    def test_default_single_period_has_no_periods_key(self):
        result = self._run()
        assert "periods" not in result
        assert result["symbol"] == "600519"
        assert result["report_date"] == "2025-03-31"
        assert result["roe"] == 10.0

    def test_explicit_periods_1_has_no_periods_key(self):
        result = self._run(periods=1)
        assert "periods" not in result
        assert result["report_date"] == "2025-03-31"

    def test_multi_period_list_latest_first(self):
        result = self._run(periods=3)
        periods = result["periods"]
        assert len(periods) == 3
        assert [p["report_date"] for p in periods] == ["2025-03-31", "2024-12-31", "2024-09-30"]
        assert [p["roe"] for p in periods] == [10.0, 9.0, 8.0]
        assert periods[0]["net_profit_margin"] == 50.0
        assert periods[0]["gross_margin"] == 90.0
        assert periods[0]["debt_ratio"] == 20.0
        assert periods[0]["current_ratio"] == 3.0
        # per-period entries carry no symbol; the top-level single-period keys
        # still describe the latest period
        assert "symbol" not in periods[0]
        assert result["report_date"] == "2025-03-31"
        assert result["roe"] == 10.0

    def test_periods_capped_at_available_rows(self):
        result = self._run(periods=10)
        assert len(result["periods"]) == 3


class TestFinancialsPeriodsYf:
    """yfinance has no multi-period `info`; best-effort annual periods come from
    `t.financials` and degrade silently (no `periods` key) on failure."""

    def _income_stmt(self):
        import pandas as pd

        return pd.DataFrame(
            [[100.0, 90.0, 80.0], [10.0, 9.0, 8.0]],
            index=["Total Revenue", "Net Income"],
            columns=pd.to_datetime(["2024-12-31", "2023-12-31", "2022-12-31"]),
        )

    def test_default_single_period_unchanged(self, mock_yfinance):
        mock_yfinance.Ticker.return_value.info = {"shortName": "Apple", "totalRevenue": 100.0}
        result = financials_yf("AAPL")
        assert "periods" not in result
        assert result["name"] == "Apple"
        assert result["total_revenue"] == 100.0
        assert result["snapshot_units"] == {
            "pe": "trailing",
            "roe": "ratio",
            "profit_margin": "ratio",
            "debt_to_equity": "percent",
            "dividend_yield": "ratio",
        }

    def test_multi_period_from_annual_income_statement(self, mock_yfinance):
        ticker = mock_yfinance.Ticker.return_value
        ticker.info = {"shortName": "Apple"}
        ticker.financials = self._income_stmt()
        result = financials_yf("AAPL", periods=2)
        periods = result["periods"]
        assert len(periods) == 2
        assert periods[0] == {
            "period_end": "2024-12-31",
            "total_revenue": 100.0,
            "net_income": 10.0,
            "net_profit_margin": 10.0,
            "gross_margin": None,
        }
        assert periods[1] == {
            "period_end": "2023-12-31",
            "total_revenue": 90.0,
            "net_income": 9.0,
            "net_profit_margin": 10.0,
            "gross_margin": None,
        }
        assert result["name"] == "Apple"

    def test_empty_financials_degrades_silently(self, mock_yfinance):
        import pandas as pd

        ticker = mock_yfinance.Ticker.return_value
        ticker.info = {"shortName": "Apple"}
        ticker.financials = pd.DataFrame()
        result = financials_yf("AAPL", periods=3)
        assert "periods" not in result
        assert result["name"] == "Apple"

    def test_financials_exception_degrades_silently(self, mock_yfinance):
        class _BoomTicker:
            info = {"shortName": "Apple"}

            @property
            def financials(self):
                raise ConnectionError("yahoo blocked")

        mock_yfinance.Ticker.return_value = _BoomTicker()
        result = financials_yf("AAPL", periods=3)
        assert "periods" not in result
        assert result["name"] == "Apple"


class TestFinancialsPeriodsCli:
    def test_periods_zero_is_an_error(self):
        from tools.stock_data import cmd_financials

        result = cmd_financials(Namespace(symbol="600519", periods=0))
        assert "error" in result

    def test_periods_negative_is_an_error(self):
        from tools.stock_data import cmd_financials

        result = cmd_financials(Namespace(symbol="AAPL", periods=-2))
        assert "error" in result


@patch("requests.get")
def test_hk_tencent_retains_slash_formatted_provider_time(mock_get):
    mock_get.return_value = MagicMock(
        content=_tencent_quote_payload({1: "Tencent", 3: "10", 30: "2026/10/14 16:08:31"}, vname="r_hk00700")
    )
    assert _quote_tencent("00700.HK")["data_as_of"] == "2026-10-14T16:08:31+08:00"


@patch("requests.get")
def test_sina_retains_provider_date_and_time(mock_get):
    fields = ["0"] * 32
    fields[0], fields[3], fields[30], fields[31] = "测试", "10", "2026-10-14", "15:34:59"
    mock_get.return_value = MagicMock(content=('var hq_str_sh600519="' + ",".join(fields) + '";').encode("gbk"))
    assert _quote_sina("600519")["data_as_of"] == "2026-10-14T15:34:59+08:00"


@pytest.mark.parametrize(
    "timestamp,expected",
    [
        (1600000000, "2020-09-13T12:26:40+00:00"),
        (None, None),
        (0, None),
        (True, None),
        (float("inf"), None),
        ("bad", None),
    ],
)
def test_finnhub_quote_keeps_provider_time_through_cli(monkeypatch, mock_yfinance, mock_finnhub, timestamp, expected):
    from tools import stock_data

    mock_yfinance.Ticker.side_effect = ValueError("fixture unavailable")
    monkeypatch.setenv("FINNHUB_API_KEY", "fixture")
    mock_finnhub.Client.return_value.quote.return_value = {
        "c": 100,
        "d": 1,
        "dp": 1,
        "h": 101,
        "l": 99,
        "o": 99,
        "pc": 99,
        "t": timestamp,
    }
    monkeypatch.setattr(
        "trading_calendar.market_phase",
        lambda market: {"phase": "trading", "date": "2026-10-14", "timezone": "America/New_York"},
    )
    result = stock_data.cmd_quote(Namespace(symbol="AAPL"))
    assert result["price"] == 100
    assert result["source"] == "finnhub"
    assert result["data_as_of"] == expected
    if expected:
        assert result["as_of"] == expected
        assert result["stale"] is True
        assert result["as_of_basis"] == "provider"


@pytest.mark.parametrize(
    "trading_day,expected",
    [("2020-09-11", "2020-09-11"), ("2026-10-14", "2026-10-14"), (None, None), ("bad", None), ("2020-02-30", None)],
)
def test_alphavantage_quote_keeps_date_precision_through_cli(monkeypatch, mock_yfinance, trading_day, expected):
    from tools import stock_data

    mock_yfinance.Ticker.side_effect = ValueError("fixture unavailable")
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    monkeypatch.delenv("LONGBRIDGE_APP_KEY", raising=False)
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "fixture")
    with patch(
        "requests.get",
        return_value=MagicMock(
            json=lambda: {"Global Quote": {"05. price": "100", "07. latest trading day": trading_day}}
        ),
    ):
        monkeypatch.setattr(
            "trading_calendar.market_phase",
            lambda market: {"phase": "trading", "date": "2026-10-14", "timezone": "America/New_York"},
        )
        result = stock_data.cmd_quote(Namespace(symbol="AAPL"))
    assert result["price"] == 100
    assert result["source"] == "alphavantage"
    assert result["data_as_of"] == expected
    if expected:
        assert result["as_of"] == expected
        assert result.get("stale", False) is (trading_day < "2026-10-14")
        assert result["as_of_basis"] == "provider"


@pytest.mark.parametrize(
    "stamp,expected",
    [("2020-09-11T16:00:00-04:00", "2020-09-11T16:00:00-04:00"), ("2020-09-11T16:00:00", None), (None, None)],
)
def test_longbridge_quote_keeps_aware_time_through_cli(monkeypatch, mock_yfinance, stamp, expected):
    from datetime import datetime
    from types import SimpleNamespace

    from tools import stock_data

    mock_yfinance.Ticker.side_effect = ValueError("fixture unavailable")
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    for key in ("LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN"):
        monkeypatch.setenv(key, "fixture")
    quote = SimpleNamespace(
        symbol="AAPL",
        last_done=100,
        prev_close=99,
        volume=1000,
        high=101,
        low=99,
        open=99,
        timestamp=datetime.fromisoformat(stamp) if stamp else None,
    )
    sdk = MagicMock(QuoteContext=MagicMock(return_value=SimpleNamespace(quote=lambda symbols: [quote])))
    with patch.dict(sys.modules, {"longport": MagicMock(), "longport.openapi": sdk}):
        monkeypatch.setattr(
            "trading_calendar.market_phase",
            lambda market: {"phase": "trading", "date": "2026-10-14", "timezone": "America/New_York"},
        )
        result = stock_data.cmd_quote(Namespace(symbol="AAPL"))
    assert result["price"] == 100
    assert result["source"] == "longbridge"
    assert result["data_as_of"] == expected
    if expected:
        assert result["as_of"] == expected
        assert result["stale"] is True
        assert result["as_of_basis"] == "provider"


@pytest.mark.parametrize("error", [ValueError("bad schema"), KeyError("missing column"), TypeError("bad input")])
def test_akshare_deterministic_errors_fail_fast(error):
    from tools.stock_data import _akshare_retry

    source = MagicMock(side_effect=error)
    with patch("tools.stock_data.time.sleep") as sleep, pytest.raises(type(error)):
        _akshare_retry(source)
    assert source.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize(
    "status,attempts", [(400, 1), (401, 1), (403, 1), (404, 1), (408, 3), (429, 3), (500, 3), (503, 3)]
)
def test_akshare_http_retry_policy(status, attempts):
    from requests import HTTPError, Response

    from tools.stock_data import _akshare_retry

    response = Response()
    response.status_code = status
    source = MagicMock(side_effect=HTTPError("provider error", response=response))
    with patch("tools.stock_data.time.sleep") as sleep, pytest.raises(HTTPError):
        _akshare_retry(source)
    assert source.call_count == attempts
    assert sleep.call_count == attempts - 1


def test_akshare_transient_json_and_rate_limit_errors_still_recover():
    from requests.exceptions import JSONDecodeError
    from yfinance import exceptions as yf_errors

    from tools.stock_data import _akshare_retry

    errors = [JSONDecodeError("empty upstream body", "", 0)]
    if hasattr(yf_errors, "YFRateLimitError"):
        errors.append(yf_errors.YFRateLimitError())
    for error in errors:
        source = MagicMock(side_effect=[error, {"ok": True}])
        with patch("tools.stock_data.time.sleep"):
            assert _akshare_retry(source) == {"ok": True}
        assert source.call_count == 2


def test_curl_transport_failures_still_retry():
    from types import SimpleNamespace

    curl = pytest.importorskip("curl_cffi.requests.exceptions")

    from tools.stock_data import _akshare_retry

    for error in (
        curl.Timeout("slow"),
        curl.ConnectionError("down"),
        curl.HTTPError("busy", response=SimpleNamespace(status_code=503)),
    ):
        source = MagicMock(side_effect=[error, {"ok": True}])
        with patch("tools.stock_data.time.sleep"):
            assert _akshare_retry(source) == {"ok": True}
        assert source.call_count == 2


@pytest.mark.parametrize("command", ["kline", "klines"])
@pytest.mark.parametrize("count", ["0", "-1", "1.5"])
def test_invalid_kline_count_is_json_error(command, count, offline_kline_symbol):
    result = subprocess.run(
        [sys.executable, "tools/stock_data.py", command, offline_kline_symbol, "--count", count],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "count" in json.loads(result.stdout)["error"]


def test_provider_rejections_do_not_echo_response_messages(monkeypatch):
    import _stock_providers as providers

    monkeypatch.setenv("TUSHARE_TOKEN", "fixture")
    response = {"code": -1, "msg": "private detail", "message": "private detail"}
    monkeypatch.setattr(providers, "http_post", lambda *a, **kw: MagicMock(json=lambda: response))
    monkeypatch.setattr(providers, "_get_json", lambda *a: response)
    with pytest.raises(ValueError, match="^tushare returned no data$"):
        providers._tushare("daily", {})
    with pytest.raises(ValueError, match="^eastmoney report unavailable$"):
        providers._em_datacenter("report", "", "date", 1)
    from tools import stock_data

    with pytest.raises(ValueError, match="^eastmoney search unavailable$"):
        stock_data._em_codetable("600519", 1)
    with pytest.raises(ValueError, match="^eastmoney screener unavailable$"):
        stock_data._xuangu_page("", 1, 10)
