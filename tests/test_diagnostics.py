import os

from tools import diagnostics


class TestCheckProvider:
    def test_efinance_available(self, monkeypatch):
        # efinance has no env requirement and should be installed in the test env
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        result = diagnostics._check_provider("efinance")
        assert result["name"] == "efinance"
        assert isinstance(result["available"], bool)
        assert result["markets"] == ["A"]

    def test_missing_env_marks_unavailable(self, monkeypatch):
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        result = diagnostics._check_provider("tushare")
        # regardless of package presence, missing env → unavailable
        assert result["available"] is False
        assert "TUSHARE_TOKEN" in (result["reason"] or "")

    def test_env_present_still_needs_package(self, monkeypatch):
        monkeypatch.setenv("FINNHUB_API_KEY", "fake")
        result = diagnostics._check_provider("finnhub")
        # finnhub is now checked against the `finnhub` python package (not `requests`).
        # If the package is installed AND env is set → available; otherwise reason names the gap.
        if result["available"]:
            assert result["reason"] is None
        else:
            assert "finnhub" in (result["reason"] or "")

    def test_missing_finnhub_package_reported(self, monkeypatch):
        # Simulate finnhub package missing even though env is set
        monkeypatch.setenv("FINNHUB_API_KEY", "fake")
        import importlib.util

        real_find_spec = importlib.util.find_spec

        def fake_find_spec(name, *a, **kw):
            if name == "finnhub":
                return None
            return real_find_spec(name, *a, **kw)

        monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
        result = diagnostics._check_provider("finnhub")
        assert result["available"] is False
        assert "finnhub" in (result["reason"] or "")

    def test_longbridge_checks_longport_package(self, monkeypatch):
        # Env vars set but simulate longport.openapi missing
        for v in ("LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN"):
            monkeypatch.setenv(v, "x")
        import importlib.util

        real_find_spec = importlib.util.find_spec

        def fake_find_spec(name, *a, **kw):
            if name == "longport.openapi":
                return None
            return real_find_spec(name, *a, **kw)

        monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
        result = diagnostics._check_provider("longbridge")
        assert result["available"] is False
        assert "longport" in (result["reason"] or "")


class TestDiagnose:
    def test_all_markets(self, monkeypatch):
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
        result = diagnostics.diagnose("all")
        markets = {m["market"] for m in result["markets"]}
        assert markets == {"A", "HK", "US", "JP", "KR", "TW"}
        assert "meta" in result
        assert result["meta"]["provider"] == "diagnostics"

    def test_single_market(self):
        result = diagnostics.diagnose("A")
        assert len(result["markets"]) == 1
        assert result["markets"][0]["market"] == "A"

    def test_market_available_flag(self, monkeypatch):
        # If NO provider works for a market, available=False
        # Force by mocking _check_provider to always fail
        monkeypatch.setattr(
            diagnostics,
            "_check_provider",
            lambda name: {
                "name": name,
                "available": False,
                "markets": diagnostics.PROVIDERS[name][2],
                "reason": "forced",
            },
        )
        result = diagnostics.diagnose("A")
        assert result["markets"][0]["available"] is False
        assert any("package/credentials not ready" in w for w in result["markets"][0]["warnings"])

    def test_tushare_probed_by_token_not_package(self, monkeypatch):
        """tushare is consumed as a pure-HTTP API (stock_data._kline_tushare posts to
        api.tushare.pro) and the tushare package is not in requirements.txt — so a
        configured TUSHARE_TOKEN alone must report available even with no package."""
        monkeypatch.setenv("TUSHARE_TOKEN", "tok")
        import importlib.util

        real_find_spec = importlib.util.find_spec

        def fake_find_spec(name, *a, **kw):
            if name == "tushare":
                return None  # simulate the (normal) case: tushare package not installed
            return real_find_spec(name, *a, **kw)

        monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
        result = diagnostics._check_provider("tushare")
        assert result["available"] is True
        assert result["reason"] is None

    def test_tushare_unavailable_without_token(self, monkeypatch):
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        result = diagnostics._check_provider("tushare")
        assert result["available"] is False
        assert "TUSHARE_TOKEN" in result["reason"]

    def test_warns_when_no_tushare(self, monkeypatch):
        monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
        result = diagnostics.diagnose("A")
        warnings = result["markets"][0]["warnings"]
        warning = next(w for w in warnings if "TUSHARE_TOKEN" in w)
        assert "Tushare unavailable" in warning
        assert "akshare-only" not in warning

    def test_tencent_sina_listed_as_auth_free_a_share_fallbacks(self):
        """Issue #25: the non-eastmoney fallbacks must show up in A-share diagnostics."""
        result = diagnostics.diagnose("A")
        providers = {p["name"]: p for p in result["markets"][0]["providers"]}
        assert "tencent" in providers and "sina" in providers
        assert providers["tencent"]["available"] is True  # needs only `requests`, no env
        # reachability is explicitly not probed — null, not a guess
        assert providers["tencent"]["reachable"] is None
        assert providers["sina"]["reachable"] is None

    def test_baostock_is_listed_in_a_share_diagnostics(self):
        providers = {p["name"] for p in diagnostics.diagnose("A")["markets"][0]["providers"]}
        assert "baostock" in providers

    def test_services_and_summary_cover_search_sec_sentiment_and_tradingview(self, monkeypatch):
        for env_key in ("TAVILY_API_KEY", "BRAVE_API_KEY", "SERPAPI_KEY", "BOCHA_API_KEY", "SEARXNG_BASE_URLS"):
            monkeypatch.delenv(env_key, raising=False)
        monkeypatch.setenv("TAVILY_API_KEY", "fake-key")
        monkeypatch.setenv("SEC_USER_AGENT", "app user@example.com")
        monkeypatch.delenv("SENTIMENT_API_KEY", raising=False)
        res = diagnostics.diagnose("HK")
        hk_providers = {p["name"] for p in res["markets"][0]["providers"]}
        assert "tradingview" in hk_providers
        svc = {s["name"]: s for s in res["services"]}
        assert svc["tavily"]["available"] is True
        assert svc["sec_edgar"]["available"] is True
        assert svc["adanos_sentiment"]["available"] is False
        assert svc["cninfo"]["available"] is True
        assert svc["hkexnews"]["available"] is True
        assert res["summary"]["search_engines_ready"] == ["tavily"]
        assert res["summary"]["sec_edgar_ready"] is True
        assert res["summary"]["sentiment_api_ready"] is False
        assert res["meta"]["probed"] is False

    def test_sec_user_agent_without_email_is_reported_invalid(self, monkeypatch):
        monkeypatch.setenv("SEC_USER_AGENT", "stock-analysis-plugin")
        res = diagnostics.diagnose("US")
        sec = next(s for s in res["services"] if s["name"] == "sec_edgar")
        assert sec["available"] is False
        assert "invalid SEC_USER_AGENT" in (sec["reason"] or "")
        assert res["summary"]["sec_edgar_ready"] is False
        assert any("invalid SEC_USER_AGENT" in w for w in res["meta"]["warnings"])
        assert not any("SEC_USER_AGENT not set" in w for w in res["meta"]["warnings"])

    def test_probe_flag_populates_reachability_without_hitting_live_network(self, monkeypatch):
        probed = []

        def fake_probe(name, timeout=4.0):
            probed.append(name)
            return (True, 12, None) if name != "sina" else (False, None, "connection refused")

        monkeypatch.setattr(diagnostics, "_probe_url", fake_probe)
        res = diagnostics.diagnose("A", probe=True)
        assert res["meta"]["probed"] is True
        assert "tencent" in probed and "sina" in probed
        providers = {p["name"]: p for p in res["markets"][0]["providers"]}
        assert providers["tencent"]["reachable"] is True
        assert providers["tencent"]["latency_ms"] == 12
        assert providers["sina"]["reachable"] is False
        assert providers["sina"]["probe_error"] == "connection refused"

    def test_cli_returns_structured_json_when_requests_is_unavailable(self):
        import json
        import subprocess
        import sys
        from pathlib import Path

        script = Path(__file__).resolve().parents[1] / "tools" / "diagnostics.py"
        # python -S disables site-packages (including requests), verifying diagnostics never crashes on import
        proc = subprocess.run(
            [sys.executable, "-S", str(script), "check", "--market", "US"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["setup_guide"][0]["market"] == "US"
        sec = next(s for s in payload["services"] if s["name"] == "sec_edgar")
        assert sec["available"] is False
        assert "requests" in (sec["reason"] or "")

    def test_sec_lazy_import_failure_returns_unavailable_without_traceback(self, monkeypatch):
        import builtins
        import sys

        monkeypatch.setenv("SEC_USER_AGENT", "app user@example.com")
        monkeypatch.delitem(sys.modules, "sec_edgar", raising=False)
        real_import = builtins.__import__

        def fail_sec_import(name, *args, **kwargs):
            if name == "sec_edgar":
                raise ImportError("missing transitive dependency urllib3")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fail_sec_import)
        res = diagnostics.diagnose("US")
        sec = next(s for s in res["services"] if s["name"] == "sec_edgar")
        assert sec["available"] is False
        assert "sec_edgar import failed" in (sec["reason"] or "")
        assert any("sec_edgar import failed" in w for w in res["meta"]["warnings"])


if __name__ == "__main__":
    import subprocess
    import sys

    r = subprocess.run([sys.executable, "-m", "pytest", __file__, "-q"], cwd=os.path.dirname(os.path.dirname(__file__)))
    sys.exit(r.returncode)


def test_fiscal_service_shows_key_readiness_without_claiming_access(monkeypatch):
    def fiscal():
        return next(s for s in diagnostics.diagnose("US")["services"] if s["name"] == "fiscal_ai")

    monkeypatch.delenv("FISCAL_API_KEY", raising=False)
    assert not fiscal()["available"] and "FISCAL_API_KEY" in fiscal()["reason"]
    monkeypatch.setenv("FISCAL_API_KEY", "private-fixture-key")
    service = fiscal()
    assert service["available"] and service["reachable"] is None
    assert "subscription" in service["note"].lower()
    assert "private-fixture-key" not in str(service)


def test_setup_guide_summarizes_market_keys_without_dumping_all_env_vars(monkeypatch):
    for key in (
        "TAVILY_API_KEY",
        "BRAVE_API_KEY",
        "SERPAPI_KEY",
        "BOCHA_API_KEY",
        "SEARXNG_BASE_URLS",
        "SEC_USER_AGENT",
    ):
        monkeypatch.delenv(key, raising=False)
    res = diagnostics.diagnose("US")
    guide = res["setup_guide"]
    assert len(guide) == 1
    assert guide[0]["market"] == "US"
    assert guide[0]["keyless_providers_ready"]
    envs = [item["env"] for item in guide[0]["recommended_optional"]]
    assert envs == ["TAVILY_API_KEY", "SEC_USER_AGENT"]
    assert all(item["configured"] is False for item in guide[0]["recommended_optional"])

    monkeypatch.setenv("SEC_USER_AGENT", "stock-app user@example.com")
    res_after = diagnostics.diagnose("US")
    sec_item = next(
        item for item in res_after["setup_guide"][0]["recommended_optional"] if item["env"] == "SEC_USER_AGENT"
    )
    assert sec_item["configured"] is True


def test_setup_guide_reflects_missing_keyless_provider(monkeypatch):
    real_find_spec = diagnostics.importlib.util.find_spec

    def no_yfinance(name, *args, **kwargs):
        if name == "yfinance":
            return None
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(diagnostics.importlib.util, "find_spec", no_yfinance)
    res = diagnostics.diagnose("JP")
    assert res["setup_guide"][0]["keyless_providers_ready"] == []


def test_setup_guide_lists_only_available_keyless_providers(monkeypatch):
    real_find_spec = diagnostics.importlib.util.find_spec

    def baostock_only(name, *args, **kwargs):
        if name in ("requests", "akshare", "efinance"):
            return None
        if name == "baostock":
            return object()
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(diagnostics.importlib.util, "find_spec", baostock_only)
    res = diagnostics.diagnose("A")
    assert res["setup_guide"][0]["keyless_providers_ready"] == ["baostock"]


def test_setup_guide_reports_tavily_status_independently_of_brave(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("BRAVE_API_KEY", "fake-brave")
    res = diagnostics.diagnose("A")
    brave = next(s for s in res["services"] if s["name"] == "brave")
    assert brave["available"] is True
    tavily_rec = next(item for item in res["setup_guide"][0]["recommended_optional"] if item["env"] == "TAVILY_API_KEY")
    assert tavily_rec["configured"] is False


def test_setup_guide_excludes_probe_failed_providers(monkeypatch):
    monkeypatch.setattr(diagnostics, "_probe_url", lambda name, timeout=4.0: (False, None, "connection refused"))
    res = diagnostics.diagnose("JP", probe=True)
    assert res["setup_guide"][0]["keyless_providers_ready"] == []


def test_setup_guide_preserves_valid_configuration_on_probe_failure(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "stock-app user@example.com")
    monkeypatch.setattr(diagnostics, "_probe_url", lambda name, timeout=4.0: (False, None, "connection refused"))
    res = diagnostics.diagnose("US", probe=True)
    sec = next(item for item in res["services"] if item["name"] == "sec_edgar")
    assert sec["reachable"] is False
    keys = res["setup_guide"][0]["recommended_optional"]
    assert next(item for item in keys if item["env"] == "SEC_USER_AGENT")["configured"] is True
