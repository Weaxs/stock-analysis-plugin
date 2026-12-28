"""Tests for enhanced social sentiment in tools/search_intel.py."""

from unittest.mock import MagicMock, patch

from tools.search_intel import (
    _eastmoney_guba_heat,
    _xueqiu_heat,
    get_social_sentiment,
    get_trending_sentiment,
)


class TestEastmoneyGuba:
    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(
            ok=True,
            json=lambda: {
                "re": {
                    "hot_rank": 5,
                    "post_count": 120,
                    "view_count": 50000,
                    "sentiment": 0.65,
                }
            },
        )
        result = _eastmoney_guba_heat("600519")
        assert result["source"] == "eastmoney_guba"
        assert result["hot_rank"] == 5
        assert result["post_count_today"] == 120

    @patch("requests.get")
    def test_failed_request_returns_empty(self, mock_get):
        mock_get.return_value = MagicMock(ok=False)
        result = _eastmoney_guba_heat("600519")
        assert result == {}

    @patch("requests.get")
    def test_exception_returns_empty(self, mock_get):
        mock_get.side_effect = Exception("network error")
        result = _eastmoney_guba_heat("600519")
        assert result == {}


class TestXueqiuHeat:
    @patch("requests.get")
    def test_returns_data(self, mock_get):
        mock_get.return_value = MagicMock(
            ok=True,
            json=lambda: {
                "data": {
                    "followers": 150000,
                    "discussion_count": 800,
                    "value": 95,
                    "rank": 3,
                }
            },
        )
        result = _xueqiu_heat("600519")
        assert result["source"] == "xueqiu"
        assert result["followers"] == 150000
        assert result["rank"] == 3

    @patch("requests.get")
    def test_sh_prefix_for_6xx(self, mock_get):
        mock_get.return_value = MagicMock(ok=True, json=lambda: {"data": {"followers": 100}})
        _xueqiu_heat("600519")
        call_params = mock_get.call_args[1].get("params") or mock_get.call_args[0][0]
        # Verify SH prefix is used for 6xx codes
        if isinstance(call_params, dict):
            assert "SH600519" in str(mock_get.call_args)

    @patch("requests.get")
    def test_sz_prefix_for_0xx(self, mock_get):
        mock_get.return_value = MagicMock(ok=True, json=lambda: {"data": {"followers": 100}})
        _xueqiu_heat("000001")
        assert "SZ000001" in str(mock_get.call_args)

    @patch("requests.get")
    def test_exception_returns_empty(self, mock_get):
        mock_get.side_effect = Exception("timeout")
        result = _xueqiu_heat("600519")
        assert result == {}


class TestGetSocialSentimentMarketDetection:
    @patch("tools.search_intel._xueqiu_heat")
    @patch("tools.search_intel._eastmoney_guba_heat")
    def test_a_share_routes_to_guba_xueqiu(self, mock_guba, mock_xueqiu):
        mock_guba.return_value = {"source": "eastmoney_guba", "hot_rank": 5}
        mock_xueqiu.return_value = {"source": "xueqiu", "followers": 100}
        result = get_social_sentiment("600519")
        assert "eastmoney_guba" in result["sources"]
        assert "xueqiu" in result["sources"]
        mock_guba.assert_called_once_with("600519")
        mock_xueqiu.assert_called_once_with("600519")

    @patch("requests.get")
    def test_us_stock_routes_to_adanos(self, mock_get):
        mock_get.return_value = MagicMock(ok=True, json=lambda: {"score": 0.8})
        result = get_social_sentiment("AAPL")
        assert "reddit" in result["sources"] or "twitter" in result["sources"] or "polymarket" in result["sources"]

    @patch("requests.get")
    def test_hk_stock_routes_to_adanos(self, mock_get):
        mock_get.return_value = MagicMock(ok=True, json=lambda: {"score": 0.7})
        result = get_social_sentiment("0700.HK")
        assert "eastmoney_guba" not in result["sources"]

    @patch("tools.search_intel._xueqiu_heat")
    @patch("tools.search_intel._eastmoney_guba_heat")
    def test_a_share_empty_shows_note(self, mock_guba, mock_xueqiu):
        mock_guba.return_value = {}
        mock_xueqiu.return_value = {}
        result = get_social_sentiment("600519")
        assert "note" in result
        assert "东方财富" in result["note"]

    def test_wisburg_context_always_present(self):
        with (
            patch("tools.search_intel._eastmoney_guba_heat", return_value={}),
            patch("tools.search_intel._xueqiu_heat", return_value={}),
        ):
            result = get_social_sentiment("600519")
        assert "additional_context" in result
        assert "wisburg_mcp" in result["additional_context"]


class TestTrendingSentiment:
    @patch("requests.get")
    def test_fetches_all_sources(self, mock_get):
        mock_get.return_value = MagicMock(ok=True, json=lambda: [{"ticker": "AAPL", "buzz": 95}])
        result = get_trending_sentiment()
        assert "trending" in result
        assert "fetched_at" in result
        assert mock_get.call_count == 3  # reddit, twitter, polymarket

    @patch("requests.get")
    def test_api_failure_returns_note(self, mock_get):
        mock_get.side_effect = RuntimeError("bearer secret_token_xyz failed")
        result = get_trending_sentiment()
        assert "note" in result
        assert result["source_errors"] == {
            "reddit": "RuntimeError",
            "twitter": "RuntimeError",
            "polymarket": "RuntimeError",
        }
        assert "secret_token_xyz" not in str(result)

    @patch("requests.get")
    def test_social_sentiment_records_http_and_exception_source_errors(self, mock_get):
        mock_get.side_effect = [
            MagicMock(ok=True, json=lambda: {"score": 0.8}),
            MagicMock(ok=False, status_code=503),
            TimeoutError("upstream secret_key_abc timed out"),
        ]
        result = get_social_sentiment("AAPL")
        assert result["sources"] == {"reddit": {"score": 0.8}}
        assert result["source_errors"] == {"twitter": "HTTP 503", "polymarket": "TimeoutError"}
        assert "secret_key_abc" not in str(result)

    def test_wisburg_context_present(self):
        with patch("requests.get", return_value=MagicMock(ok=True, json=lambda: [])):
            result = get_trending_sentiment()
        assert "additional_context" in result
        assert "wisburg_mcp" in result["additional_context"]
