"""Offline tests for tools/macro_data.py (rates, FX, risk-appetite anchors)."""

import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from tools import macro_data


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    import _cache

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)


def test_macro_anchors_all_groups_and_derived_spreads(monkeypatch):
    idx = pd.to_datetime(["2026-11-20", "2026-11-21", "2026-11-24"])
    series_map = {
        "^TNX": [4.20, 4.25, 4.30],  # Yahoo ^TNX already returns percent-scale yields (e.g. 4.30 -> 4.30%)
        "DX-Y.NYB": [104.0, 104.5, 105.0],
        "CNH=X": [7.20, 7.22, 7.25],
        "HKD=X": [7.78, 7.78, 7.80],
        "^VIX": [16.0, 17.5, 18.0],
        "GC=F": [2650.0, 2680.0, 2700.0],
        "CL=F": [70.0, 71.0, 72.0],
    }

    def fake_yf_download(ticker, **kwargs):
        return pd.DataFrame({"Close": series_map[ticker]}, index=idx)

    import yfinance as yf

    monkeypatch.setattr(yf, "download", fake_yf_download)
    monkeypatch.setattr(
        macro_data,
        "_fetch_fred_series",
        lambda sid, days: [("2026-11-20", 3.90), ("2026-11-24", 4.00)] if sid == "DGS2" else [],
    )
    monkeypatch.setattr(
        macro_data,
        "_fetch_cn_us_yields_akshare",
        lambda days: {"cn_10y": [("2026-11-20", 2.10), ("2026-11-24", 2.15)]},
    )

    res = macro_data.get_macro_anchors("all", days=30)
    assert res["missing"] == []
    assert res["anchors"]["us_10y"]["latest"] == 4.3
    assert res["anchors"]["us_10y"]["unit"] == "percent"
    assert res["anchors"]["cn_10y"]["latest"] == 2.15
    assert res["anchors"]["us_2y"]["latest"] == 4.0
    assert res["derived"]["us_cn_10y_spread_bp"] == 215.0
    assert res["derived"]["us_10y_2y_spread_bp"] == 30.0
    assert res["anchors"]["hkdcny"]["latest"] == round(7.25 / 7.80, 4)
    assert res["anchors"]["vix"]["latest"] == 18.0


def test_us10y_falls_back_to_fred_when_yfinance_fails(monkeypatch):
    import yfinance as yf

    monkeypatch.setattr(yf, "download", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("yf down")))
    monkeypatch.setattr(
        macro_data,
        "_fetch_fred_series",
        lambda sid, days: [("2026-11-20", 4.10), ("2026-11-24", 4.20)] if sid == "DGS10" else [("2026-11-24", 3.9)],
    )
    monkeypatch.setattr(
        macro_data,
        "_fetch_cn_us_yields_akshare",
        lambda days: {"cn_10y": [("2026-11-20", 2.0), ("2026-11-24", 2.05)]},
    )

    res = macro_data.get_macro_anchors("rates", days=15)
    assert res["anchors"]["us_10y"]["source"] == "fred"
    assert res["anchors"]["us_10y"]["latest"] == 4.2
    assert res["meta"]["fallback_used"] is True


def test_all_failed_returns_error_and_invalid_inputs_rejected(monkeypatch):
    import yfinance as yf

    monkeypatch.setattr(yf, "download", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down")))
    res = macro_data.get_macro_anchors("risk", days=10)
    assert "error" in res

    assert "error" in macro_data.get_macro_anchors("invalid_group")
    assert "error" in macro_data.get_macro_anchors("all", days=1)
    assert "error" in macro_data.get_macro_anchors("all", days=30.5)


def test_cli_whole_float_days_accepted_and_invalid_days_exits_nonzero():
    script = Path(__file__).resolve().parents[1] / "tools" / "macro_data.py"
    proc = subprocess.run([sys.executable, str(script), "anchors", "--days", "1"], capture_output=True, text=True)
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert "error" in payload
    assert macro_data._parse_int_days(30.0) == 30
    assert macro_data._parse_int_days("30.0") == 30


def test_hk_liquidity_group_keeps_partial_results_and_actual_window(monkeypatch):
    def fetch(key, days, **kwargs):
        if key == "us_real_10y":
            return macro_data._summarize_series(
                [("2026-11-20", 1.9), ("2026-11-24", 2.0)],
                name="US 10Y real yield",
                unit="percent",
                source="fred",
            )
        raise ValueError("provider unavailable")

    monkeypatch.setattr(macro_data, "_fetch_anchor_uncached", fetch)
    monkeypatch.setattr(macro_data, "_fetch_cn_us_yields_akshare", lambda days: {})
    result = macro_data.get_macro_anchors("liquidity_hk", 30)
    anchor = result["anchors"]["us_real_10y"]
    assert anchor["as_of"] == "2026-11-24"
    assert anchor["window_start"] == "2026-11-20"
    assert anchor["window_change"] == 0.1
    assert {"hibor_1m", "southbound_net_buy", "usdcnh"} <= set(result["missing"])
    assert result["liquidity_context"]["market"] == "HK"


def test_hermes_cli_preserves_default_and_accepts_explicit_liquidity_group(tmp_path, monkeypatch):
    from _cache import cached

    from hermes.tools import get_macro_anchors

    monkeypatch.setenv("STOCK_CACHE_DIR", str(tmp_path))

    def fake(key):
        return {
            "name": key,
            "latest": 1.5,
            "observations": 2,
            "as_of": "2026-11-30",
            "window_start": "2026-11-27",
            "window_change": 0.01,
            "source": "fixture",
        }

    cached("macro_bonds_30", 60, lambda: {"cn_10y": [["2026-11-30", 1.5]]})
    keys = (
        "us_10y",
        "us_2y",
        "cn_10y",
        "dxy",
        "usdcnh",
        "usdhkd",
        "vix",
        "gold",
        "crude_oil",
        "fdr007",
        "fr007",
        "lpr_1y",
        "lpr_5y",
        "m1_yoy",
        "tsf_increment",
    )
    for key in keys:
        cached(f"macro_{key}_30", 60, lambda key=key: fake(key))

    default = json.loads(get_macro_anchors({}))
    explicit = json.loads(get_macro_anchors({"group": "liquidity_a"}))
    assert default["group"] == "all" and "fdr007" not in default["anchors"]
    assert explicit["group"] == "liquidity_a" and explicit["missing"] == []
    assert explicit["anchors"]["fdr007"]["window_change"] == 0.01
    assert explicit["liquidity_context"]["proxies"] == {"dr007": "fdr007", "r007": "fr007"}


def test_macro_invalid_group_is_error_json():
    cli = Path(__file__).resolve().parents[1] / "tools" / "macro_data.py"
    proc = subprocess.run([sys.executable, str(cli), "anchors", "--group", "wrong"], capture_output=True, text=True)
    assert proc.returncode != 0
    assert json.loads(proc.stdout)["error"]
