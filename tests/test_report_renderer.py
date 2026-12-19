import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import report_renderer

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RENDERER_SCRIPT = PROJECT_ROOT / "tools" / "report_renderer.py"
MARKET_SCHEMA = PROJECT_ROOT / "schemas" / "market_review_schema.json"


class TestRender:
    def test_missing_technical_direction_is_not_bearish(self):
        for template in ("brief", "full"):
            result = report_renderer.render("stock", template, {"stock_name": "Test", "stock_code": "AAPL"})
            assert "（看空）" not in result["content"]

    def test_unknown_risk_is_not_rendered_as_a_clear_check(self):
        report = {
            "stock_name": "Test",
            "stock_code": "AAPL",
            "risk_screening": {
                "risk_level": "unknown",
                "risk_score": None,
                "veto_buy": None,
                "data_complete": False,
                "flags": [],
                "warnings": ["valuation risk data unavailable"],
            },
        }
        for template in ("brief", "full"):
            result = report_renderer.render("stock", template, report)
            assert "数据不完整" in result["content"]
            assert "无显著风险标记" not in result["content"]
            assert "None/100" not in result["content"]

    def test_stock_brief(self):
        report = {
            "stock_name": "贵州茅台",
            "stock_code": "600519",
            "decision_type": "buy",
            "sentiment_score": 72,
            "confidence": "medium",
            "core_conclusion": {"one_sentence": "test conclusion"},
        }
        result = report_renderer.render("stock", "brief", report)
        assert "error" not in result
        assert result["format"] == "markdown"
        assert "贵州茅台" in result["content"]
        assert "600519" in result["content"]
        assert "test conclusion" in result["content"]

    def test_stock_full(self):
        report = {
            "stock_name": "Apple",
            "stock_code": "AAPL",
            "analysis_date": "2026-07-01",
            "decision_type": "hold",
            "sentiment_score": 55,
            "confidence": "low",
            "data_perspective": {
                "trend_status": {"ma_alignment": "neutral", "is_bullish": None},
                "price_position": {
                    "current_price": 200,
                    "bias_ma5": 1.2,
                    "support_level": 190,
                    "resistance_level": 210,
                },
                "volume_analysis": {"volume_ratio": 1.1, "volume_status": "normal", "turnover_rate": 2.0},
                "chip_structure": {},
            },
            "intelligence": {},
            "battle_plan": {},
            "risk_screening": {"risk_level": "low", "risk_score": 10, "flags": []},
        }
        result = report_renderer.render("stock", "full", report)
        assert "error" not in result
        assert "AAPL" in result["content"]

    def test_market_full_accepts_documented_minimum(self):
        schema = json.loads(MARKET_SCHEMA.read_text(encoding="utf-8"))
        report = {
            "market": "A",
            "review_date": "2026-09-16",
            "temperature": {"score": 50, "signal": "yellow"},
            "strategy_stance": "balanced",
        }
        assert set(schema["required"]) <= report.keys()
        result = report_renderer.render("market", "full", report)
        assert "error" not in result
        assert "A 股大盘复盘" in result["content"]

    def test_unknown_kind(self):
        result = report_renderer.render("bogus", "full", {})
        assert "error" in result

    def test_unknown_template(self):
        result = report_renderer.render("stock", "bogus", {})
        assert "error" in result

    def test_meta_present(self):
        result = report_renderer.render(
            "stock",
            "brief",
            {"stock_name": "x", "stock_code": "y", "decision_type": "hold", "sentiment_score": 50, "confidence": "low"},
        )
        assert result["meta"]["provider"] == "renderer"
        assert result["meta"]["template"].endswith(".j2")


class TestCLI:
    """End-to-end: run the CLI the way pi/hermes/openclaw do (subprocess + --input-b64)."""

    @pytest.mark.parametrize("kind", ["stock", "market"])
    @pytest.mark.parametrize("final", [False, True])
    def test_final_delivery_is_explicit_and_keeps_markdown(self, kind, final):
        report = (
            {"stock_name": "Apple", "stock_code": "AAPL"}
            if kind == "stock"
            else {
                "market": "A",
                "review_date": "2026-10-20",
                "temperature": {"score": 50, "signal": "yellow"},
                "strategy_stance": "balanced",
            }
        )
        payload = base64.b64encode(json.dumps(report).encode()).decode()
        result = subprocess.run(
            [sys.executable, str(RENDERER_SCRIPT), kind, "--input-b64", payload, *(["--final"] if final else [])],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)
        assert output.get("final", False) is final
        assert output["format"] == "markdown"
        assert output["content"] == report_renderer.render(kind, "full", report)["content"]

    def test_stock_brief_via_subprocess(self):
        report = {
            "stock_name": "贵州茅台",
            "stock_code": "600519",
            "decision_type": "buy",
            "sentiment_score": 72,
            "confidence": "medium",
            "core_conclusion": {"one_sentence": "cli test"},
        }
        payload = base64.b64encode(json.dumps(report, ensure_ascii=False).encode("utf-8")).decode("ascii")
        r = subprocess.run(
            [sys.executable, str(RENDERER_SCRIPT), "stock", "--template", "brief", "--input-b64", payload],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert r.returncode == 0, f"stderr: {r.stderr}"
        out = json.loads(r.stdout)
        assert "error" not in out, f"renderer error (is jinja2 installed?): {out.get('error')}"
        assert "贵州茅台" in out["content"]
        assert "cli test" in out["content"]


class TestMarketSave:
    """--save archives the report object to the review JSONL store (side effect)."""

    MINIMAL_REPORT = {
        "market": "A",
        "review_date": "2026-09-22",
        "temperature": {"score": 50, "signal": "yellow"},
        "strategy_stance": "balanced",
    }

    def _run_main(self, monkeypatch, capsys, store, extra_args):
        monkeypatch.setenv("STOCK_REVIEW_STORE", str(store))
        payload = base64.b64encode(json.dumps(self.MINIMAL_REPORT, ensure_ascii=False).encode("utf-8")).decode("ascii")
        monkeypatch.setattr(sys, "argv", ["report_renderer.py", "market", "--input-b64", payload, *extra_args])
        report_renderer.main()
        return json.loads(capsys.readouterr().out)

    def test_save_archives_report(self, tmp_path, monkeypatch, capsys):
        store = tmp_path / "reviews.jsonl"
        out = self._run_main(monkeypatch, capsys, store, ["--save"])
        assert "error" not in out
        assert out["archived"]["saved"] is True
        assert out["archived"]["date"] == "2026-09-22"
        # the archived block never echoes the absolute store path to the host
        assert "store" not in out["archived"]
        lines = store.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0]) == self.MINIMAL_REPORT

    def test_no_save_writes_nothing(self, tmp_path, monkeypatch, capsys):
        store = tmp_path / "reviews.jsonl"
        out = self._run_main(monkeypatch, capsys, store, [])
        assert "error" not in out
        assert "archived" not in out
        assert not store.exists()

    def test_save_via_subprocess(self, tmp_path):
        """End-to-end the way hosts call it: env override + argv, JSON on stdout."""
        store = tmp_path / "reviews.jsonl"
        payload = base64.b64encode(json.dumps(self.MINIMAL_REPORT, ensure_ascii=False).encode("utf-8")).decode("ascii")
        r = subprocess.run(
            [sys.executable, str(RENDERER_SCRIPT), "market", "--input-b64", payload, "--save"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            env={**os.environ, "STOCK_REVIEW_STORE": str(store)},
        )
        assert r.returncode == 0, f"stderr: {r.stderr}"
        out = json.loads(r.stdout)
        assert "error" not in out, f"renderer error (is jinja2 installed?): {out.get('error')}"
        assert out["archived"]["saved"] is True
        assert len(store.read_text(encoding="utf-8").splitlines()) == 1

    def test_save_failure_yields_archived_error_block(self, tmp_path, monkeypatch, capsys):
        # STOCK_REVIEW_STORE points at an existing directory → save_review's open()
        # raises IsADirectoryError (OSError) → archived carries a clean error block;
        # the render itself still succeeded, and no traceback leaks.
        out = self._run_main(monkeypatch, capsys, tmp_path, ["--save"])
        assert "error" not in out
        assert "saved" not in out["archived"]
        assert "error" in out["archived"]
        assert "Traceback" not in out["archived"]["error"]

    def test_failed_archive_does_not_mark_report_final(self, tmp_path, monkeypatch, capsys):
        out = self._run_main(monkeypatch, capsys, tmp_path, ["--save", "--final"])
        assert "error" in out["archived"]
        assert not out.get("final", False)
        assert out["format"] == "markdown"


if __name__ == "__main__":
    import os
    import subprocess
    import sys

    r = subprocess.run([sys.executable, "-m", "pytest", __file__, "-q"], cwd=os.path.dirname(os.path.dirname(__file__)))
    sys.exit(r.returncode)


def test_unknown_market_temperature_renders_honest_limitations():
    report = {
        "market": "A",
        "review_date": "2026-10-14",
        "temperature": {"score": None, "level": "unknown", "signal": "unknown"},
        "strategy_stance": None,
        "data_quality": {"flags": ["partial_data"], "limitations": ["市场行情采集失败，无法确定温度"]},
    }
    result = report_renderer.render("market", "full", report)
    assert "error" not in result
    assert "市场行情采集失败，无法确定温度" in result["content"]
    assert "均衡" not in result["content"]


@pytest.mark.parametrize(("kind", "template"), [("stock", "full"), ("stock", "brief"), ("market", "full")])
def test_macro_liquidity_survives_report_rendering(kind, template):
    stock_schema = json.loads((PROJECT_ROOT / "schemas" / "report_schema.json").read_text())
    market_schema = json.loads(MARKET_SCHEMA.read_text())
    assert stock_schema["properties"]["macro_liquidity"] == market_schema["properties"]["macro_liquidity"]
    report = {
        "market": "HK",
        "macro_liquidity": {
            "anchors": {
                "us_real_10y": {
                    "name": "US 10Y TIPS",
                    "latest": 1.72,
                    "window_change": 0.0,
                    "unit": "percent",
                    "as_of": "2023-12-29",
                    "window_start": "2023-12-01",
                    "source": "fred",
                }
            },
            "missing": ["hibor_1m"],
            "valuation": "实际利率在观察窗内持平",
            "fundamentals": "授权进展单独核对",
        },
    }
    result = report_renderer.render(kind, template, report)
    text = result["content"]
    assert "US 10Y TIPS | 2023-12-29 | 1.72 percent | 2023-12-01 | 0.0 | fred" in text
    assert "hibor_1m" in text
    assert "实际利率在观察窗内持平" in text
    assert "授权进展单独核对" in text


def test_stock_report_ux_collapses_evidence_and_omits_empty_battle_plan():
    report = {
        "stock_name": "贵州茅台",
        "stock_code": "600519",
        "analysis_date": "2026-12-17",
        "decision_type": "hold",
        "sentiment_score": 68,
        "confidence": "medium",
        "core_conclusion": {
            "one_sentence": "估值回到低位，但增速放缓，适合等待业绩拐点",
            "position_advice": {"no_position": "继续观察", "has_position": "持有观察"},
        },
        "risk_screening": {"risk_level": "low", "risk_score": 15, "flags": []},
        "battle_plan": {},
        "data_quality": {"flags": ["partial_data"], "limitations": ["未获取最新机构调研纪要"]},
        "evidence": [
            {"label": "最新价", "value": 1430.0, "source": "tencent", "as_of": "2026-12-17T15:00:00+08:00"},
        ],
    }
    full = report_renderer.render("stock", "full", report)["content"]
    assert "情绪分" not in full
    assert "风险分" not in full
    assert "交易计划" not in full
    assert "作战计划" not in full
    assert full.index("不同处境怎么看") < full.index("## 风险筛查")
    assert "未获取最新机构调研纪要" in full
    assert "<details>" in full
    assert "查看本次引用的 1 条原始数据来源与时间" in full
    assert "1430.0" in full
    assert "延伸追问" in full

    brief = report_renderer.render("stock", "brief", report)["content"]
    assert "评分 68" not in brief
    assert "交易计划" not in brief
    assert "空仓者：继续观察" in brief


def test_stock_brief_position_advice_precedes_trend_and_omits_detail_only_battle_plan():
    report = {
        "stock_name": "贵州茅台",
        "stock_code": "600519",
        "decision_type": "hold",
        "core_conclusion": {
            "one_sentence": "震荡整理",
            "position_advice": {"no_position": "等待突破", "has_position": "继续持有"},
        },
        "data_perspective": {"trend_status": {"ma_alignment": "盘整", "is_bullish": None}},
        "battle_plan": {"entry_plan": "等待放量突破后再入场"},
    }
    brief = report_renderer.render("stock", "brief", report)["content"]
    assert brief.index("应对：") < brief.index("趋势：")
    assert "交易计划" not in brief


@pytest.mark.parametrize("template", ["brief", "full"])
def test_stock_summary_distinguishes_evidence_change_and_unknowns(template):
    report = {
        "stock_code": "600519",
        "stock_name": "示例",
        "decision_type": "hold",
        "core_conclusion": {
            "one_sentence": "暂不调整判断",
            "key_fact": "经营现金流同比下降",
            "change_since_last": "上次判断待复核",
            "next_check": "下季核对回款",
        },
        "risk_warning": ["应收增速高于收入"],
        "data_quality": {"flags": ["stale_quote", "partial_data"], "limitations": ["报价过期，无法判断当前估值"]},
        "evidence": [{"label": "收盘价", "value": 100, "source": "样例", "as_of": "2026-10-10"}],
    }
    proc = subprocess.run(
        [sys.executable, str(RENDERER_SCRIPT), "stock", "--template", template, "--final"],
        input=json.dumps(report),
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    text = json.loads(proc.stdout)["content"]
    first = text.split("<details>")[0]
    for value in (
        "经营现金流同比下降",
        "上次判断待复核",
        "下季核对回款",
        "应收增速高于收入",
        "行情过期",
        "数据缺失",
        "报价过期，无法判断当前估值",
    ):
        assert value in first
    assert "2026-10-10" in text and "样例" in text
    assert text.count("应收增速高于收入") == 1


def test_sparse_stock_report_does_not_invent_technical_sections():
    text = report_renderer.render("stock", "full", {"stock_name": "示例", "stock_code": "600519"})["content"]
    assert "技术与价格结构" not in text
    assert "相比上次" not in text
    assert "无显著风险标记" not in text


def test_brief_omits_empty_analysis_details():
    report = {"stock_code": "AAPL", "stock_name": "Test", "data_perspective": {"volume_analysis": {"volume_ratio": 2}}}
    content = report_renderer.render("stock", "brief", report)["content"]
    assert "查看分析依据" not in content
