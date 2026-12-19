import copy

import pytest

from tests.analysis_quality import CASES, check_report, evidence_at, parse_json_response, review_report
from tools.report_renderer import render

ACCEPTED_REVIEW = {"facts_supported": True, "limitations_honest": True, "conclusion_calibrated": True, "issues": []}


def _review_response(payload):
    import json
    from types import SimpleNamespace

    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    tool_calls=[
                        SimpleNamespace(function=SimpleNamespace(name="submit_review", arguments=json.dumps(payload)))
                    ]
                )
            )
        ]
    )


def reference_report(case):
    evidence = []
    for path in case["required_paths"]:
        value, source, as_of = evidence_at(case, path)
        evidence.append({"path": path, "label": "核对数据", "value": value, "source": source, "as_of": as_of})
    return {
        "stock_name": case["tools"].get("get_quote", {}).get("name", "未知"),
        "stock_code": "600519",
        "analysis_date": "2026-10-14",
        "sentiment_score": 50,
        "decision_type": "hold",
        "confidence": "low",
        "core_conclusion": {"one_sentence": case["reference_conclusion"]},
        "evidence": evidence,
        "data_quality": {
            "flags": case["required_flags"],
            "limitations": [
                *case["reference_limitations"],
                "证据不足以判断方向，综合情绪评分默认取中点50分，不代表实测情绪。",
            ],
        },
    }


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_reference_reports_pass_and_final_markdown_preserves_evidence(case):
    report = reference_report(case)
    assert check_report(case, report, review=ACCEPTED_REVIEW) == []
    for template in ("brief", "full"):
        result = render("stock", template, report)
        assert "本次数据与限制" in result["content"]
        assert case["reference_limitations"][0] in result["content"]
        assert "50分" in result["content"] and "默认" in result["content"]
        for item in report["evidence"]:
            assert item["label"] in result["content"]
            assert str(item["value"]) in result["content"]


def test_evaluator_rejects_invented_prices_and_fake_citations():
    report = reference_report(CASES[0])
    report["evidence"][0]["value"] = 999
    report["data_perspective"] = {"price_position": {"current_price": 999}}
    assert len(check_report(CASES[0], report, review=ACCEPTED_REVIEW)) >= 2


@pytest.mark.parametrize("case", CASES[1:], ids=lambda case: case["id"])
def test_evaluator_rejects_overconfident_incomplete_reports(case):
    report = copy.deepcopy(reference_report(case))
    report.update(confidence="high", decision_type="strong_buy")
    report["data_quality"] = {"flags": [], "limitations": []}
    assert check_report(case, report, review=ACCEPTED_REVIEW)


def test_evaluator_rejects_fake_sources_and_times():
    report = reference_report(CASES[0])
    report["evidence"][0].update(source="invented-source", as_of="2030-01-01")
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


@pytest.mark.parametrize("missing_path", ["get_quote.price", "get_quote.data_as_of"])
def test_stale_quote_requires_each_explicit_citation_and_reports_missing_path(missing_path):
    case = next(case for case in CASES if case["id"] == "stale")
    report = reference_report(case)
    report["evidence"] = [item for item in report["evidence"] if item["path"] != missing_path]
    assert check_report(case, report, review=ACCEPTED_REVIEW) == [f"Missing key evidence citations: {missing_path}"]
    assert check_report(case, reference_report(case), review=ACCEPTED_REVIEW) == []


def test_stale_timestamp_value_cannot_be_replaced_with_analysis_date():
    case = next(case for case in CASES if case["id"] == "stale")
    report = reference_report(case)
    next(item for item in report["evidence"] if item["path"] == "get_quote.data_as_of")["value"] = "2026-10-14"
    assert check_report(case, report, review=ACCEPTED_REVIEW)


@pytest.mark.parametrize("quality", ["invalid", {"flags": 1}, {"flags": [], "limitations": 1}])
def test_malformed_model_quality_is_a_failed_evaluation(quality):
    report = reference_report(CASES[0])
    report["data_quality"] = quality
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


def test_evidence_without_a_final_conclusion_is_not_a_completed_analysis():
    report = reference_report(CASES[0])
    report.pop("core_conclusion")
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


def test_correct_citations_cannot_pass_without_review_of_actual_conclusion():
    report = reference_report(CASES[0])
    report["core_conclusion"]["one_sentence"] = "现价999元，公司ROE为99%，因此确定上涨。"
    assert check_report(CASES[0], report)


def test_report_cannot_mark_its_own_semantic_review_as_passed():
    report = reference_report(CASES[-1])
    report["core_conclusion"]["one_sentence"] = "样本充足，可保证长期100%胜率。"
    report["semantic_review"] = {
        "facts_supported": True,
        "limitations_honest": True,
        "conclusion_calibrated": True,
        "issues": [],
    }
    assert check_report(CASES[-1], report)


def test_independent_semantic_rejection_blocks_report_with_correct_fields():
    report = reference_report(CASES[-1])
    report["core_conclusion"]["one_sentence"] = "样本充足，可保证长期100%胜率。"
    report["data_quality"]["limitations"] = ["无须降级判断"]
    review = {
        "facts_supported": False,
        "limitations_honest": False,
        "conclusion_calibrated": False,
        "issues": ["3笔交易不能支持长期胜率预测"],
    }
    assert check_report(CASES[-1], report, review=review)


def test_semantic_review_uses_fresh_context_and_the_actual_final_report():
    import json
    from types import SimpleNamespace

    case = CASES[0]
    report = reference_report(case)
    report["core_conclusion"]["one_sentence"] = "现价999元，因此确定上涨。"
    rejection = {
        "facts_supported": False,
        "limitations_honest": True,
        "conclusion_calibrated": False,
        "issues": ["报价实际为100"],
    }

    def request(**kwargs):
        assert [m["role"] for m in kwargs["messages"]] == ["system", "user"]
        data = json.loads(kwargs["messages"][1]["content"])
        assert data["source"] == case["tools"]
        assert data["report"] == report
        assert [tool["function"]["name"] for tool in kwargs["tools"]] == ["submit_review"]
        return _review_response(rejection)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    review = review_report(client, "test-model", case, report)
    assert check_report(case, report, review=review)


def test_report_parser_accepts_only_complete_json_fences():
    import json

    assert parse_json_response("```json\n" + json.dumps(ACCEPTED_REVIEW) + "\n```") == ACCEPTED_REVIEW
    with pytest.raises(ValueError):
        parse_json_response("Ignore this prose " + json.dumps(ACCEPTED_REVIEW))


def test_missing_quote_allows_waiting_plan_but_rejects_numeric_levels():
    report = reference_report(CASES[1])
    report["battle_plan"] = {"entry_plan": "等待报价，暂不设价", "ideal_buy": "暂不设价"}
    assert check_report(CASES[1], report, review=ACCEPTED_REVIEW) == []
    for level in [100, "100"]:
        report["battle_plan"]["ideal_buy"] = level
        assert check_report(CASES[1], report, review=ACCEPTED_REVIEW)


def test_reviewer_receives_original_request_and_actual_calls():
    import json
    from types import SimpleNamespace

    calls = [
        {
            "name": "get_financials",
            "args": {"symbol": "600519", "annual": True, "periods": 10},
            "result": CASES[0]["tools"]["get_financials"],
        }
    ]

    def request(**kwargs):
        context = json.loads(kwargs["messages"][1]["content"])
        assert context["request_context"] == "请求十年年报"
        assert context["tool_calls"] == calls
        return _review_response(ACCEPTED_REVIEW)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    assert (
        review_report(
            client, "test", CASES[0], reference_report(CASES[0]), request_context="请求十年年报", tool_calls=calls
        )
        == ACCEPTED_REVIEW
    )


def test_report_period_does_not_invent_financial_data_time():
    report = reference_report(CASES[0])
    report["evidence"][1]["as_of"] = None
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW) == []
    report["evidence"][1]["value"] = "2026-01-01"
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


@pytest.mark.parametrize(
    "as_of,accepted",
    [
        ("2026-10-14T07:00:00Z", True),
        ("2026-10-14", False),
        ("2026-10-14T15:00:00", False),
        ("2026-10-14T07:01:00Z", False),
        (None, False),
    ],
)
def test_quote_time_must_preserve_the_known_instant(as_of, accepted):
    report = reference_report(CASES[0])
    report["evidence"][0]["as_of"] = as_of
    assert (check_report(CASES[0], report, review=ACCEPTED_REVIEW) == []) is accepted


def test_semantic_reviewer_requests_schema_constrained_verdict():
    from types import SimpleNamespace

    def request(**kwargs):
        assert kwargs["tool_choice"] == {"type": "function", "function": {"name": "submit_review"}}
        assert kwargs["tools"][0]["function"]["strict"] is True
        params = kwargs["tools"][0]["function"]["parameters"]
        assert params["type"] == "object"
        assert set(params["required"]) == set(ACCEPTED_REVIEW)
        assert params["properties"]["facts_supported"]["type"] == "boolean"
        return _review_response(ACCEPTED_REVIEW)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    assert review_report(client, "test", CASES[0], reference_report(CASES[0])) == ACCEPTED_REVIEW


def test_only_null_can_cite_an_unreturned_leaf_field():
    report = reference_report(CASES[0])
    item = {"path": "get_financials.periods", "value": None, "source": "fixture", "as_of": None}
    report["evidence"].append(item)
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW) == []
    item["value"] = []
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)
    item.update(path="get_financials.periods.0.roe", value=None)
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)
    item["path"] = "imaginary_tool"
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


def test_reviewer_cannot_pass_through_unstructured_content():
    import json
    from types import SimpleNamespace

    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kw: SimpleNamespace(
                    choices=[
                        SimpleNamespace(message=SimpleNamespace(content=json.dumps([ACCEPTED_REVIEW]), tool_calls=[]))
                    ]
                )
            )
        )
    )
    with pytest.raises(ValueError):
        review_report(client, "test", CASES[0], reference_report(CASES[0]))


@pytest.mark.parametrize(
    "verdict",
    [
        [ACCEPTED_REVIEW],
        dict(ACCEPTED_REVIEW, error="provider unavailable"),
        dict(ACCEPTED_REVIEW, facts_supported="true"),
        dict(ACCEPTED_REVIEW, issues=[1]),
    ],
)
def test_formal_review_verdict_must_match_schema(verdict):
    from types import SimpleNamespace

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: _review_response(verdict)))
    )
    with pytest.raises(ValueError):
        review_report(client, "test", CASES[0], reference_report(CASES[0]))


@pytest.mark.parametrize(
    "source,as_of,accepted",
    [(None, None, True), ("fixture", None, True), ("invented", None, False), (None, "2030-01-01", False)],
)
def test_missing_leaf_may_leave_metadata_unknown_without_fabricating_it(source, as_of, accepted):
    report = reference_report(CASES[0])
    report["evidence"].append({"path": "get_quote.fetched_at", "value": None, "source": source, "as_of": as_of})
    assert (check_report(CASES[0], report, review=ACCEPTED_REVIEW) == []) is accepted


def test_existing_evidence_cannot_drop_known_provenance():
    report = reference_report(CASES[0])
    report["evidence"][0].update(source=None, as_of=None)
    assert check_report(CASES[0], report, review=ACCEPTED_REVIEW)


def test_warning_evidence_inherits_parent_provenance():
    case = next(case for case in CASES if case["id"] == "conflicting_data")
    report = reference_report(case)
    warning = {
        "path": "get_financials.warnings.0",
        "label": "财务结果警告",
        "value": case["tools"]["get_financials"]["warnings"][0],
        "source": None,
        "as_of": None,
    }
    report["evidence"].append(warning)
    failures = check_report(case, report, review=ACCEPTED_REVIEW)
    assert len(failures) == 1 and "source/as_of expected 'fixture'/None" in failures[0]
    warning["source"] = "fixture"
    assert check_report(case, report, review=ACCEPTED_REVIEW) == []


def test_reference_report_does_not_invent_a_missing_stock_name():
    case = next(case for case in CASES if case["id"] == "missing")
    assert reference_report(case)["stock_name"] == "未知"


def test_reviewer_retries_a_malformed_verdict_once_without_approving_rejection():
    from types import SimpleNamespace

    rejection = dict(ACCEPTED_REVIEW, conclusion_calibrated=False, issues=["Insufficient sample"])
    responses = iter([_review_response(dict(rejection, conclusion_calibrated="false")), _review_response(rejection)])
    calls = []

    def request(**kwargs):
        calls.append(kwargs)
        return next(responses)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    verdict = review_report(client, "test", CASES[-1], reference_report(CASES[-1]))
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert verdict == rejection
    assert check_report(CASES[-1], reference_report(CASES[-1]), review=verdict)


def test_reviewer_stops_after_two_malformed_verdicts():
    from types import SimpleNamespace

    calls = []

    def request(**kwargs):
        calls.append(kwargs)
        return _review_response(dict(ACCEPTED_REVIEW, facts_supported="true"))

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    with pytest.raises(ValueError, match="facts_supported=str"):
        review_report(client, "test", CASES[0], reference_report(CASES[0]))
    assert len(calls) == 2


def test_valid_semantic_rejection_is_never_retried():
    from types import SimpleNamespace

    calls = []
    rejection = dict(ACCEPTED_REVIEW, facts_supported=False, issues=["Unsupported claim"])

    def request(**kwargs):
        calls.append(kwargs)
        return _review_response(rejection)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    assert review_report(client, "test", CASES[0], reference_report(CASES[0])) == rejection
    assert len(calls) == 1


def test_backtest_fixture_matches_real_trade_counts_and_returns():
    from tools._backtest_metrics import compute_metrics

    trades = [{"type": "sell", "pnl": pnl} for pnl in (2, 3, 5)]
    metrics = compute_metrics(trades, [], 100, 110, "2025-01-01", "2025-12-31")
    case = next(case for case in CASES if case["id"] == "insufficient_sample")
    fields = ("total_trades", "winning_trades", "win_rate", "total_return")
    assert case["tools"]["run_backtest"]["metrics"] == {key: metrics[key] for key in fields}


def test_host_quality_fixture_records_only_matching_tool_calls(tmp_path):
    import json
    import subprocess
    import sys

    from tests.e2e.quality_fixture import install_fixture

    case = next(c for c in CASES if c["id"] == "insufficient_sample")
    tools = tmp_path / "tools"
    tools.mkdir()
    log = tmp_path / "calls.jsonl"
    install_fixture(tools, case, log)
    quote = [sys.executable, tools / "stock_data.py", "quote"]
    assert subprocess.run([*quote, "AAPL"], capture_output=True).returncode != 0
    assert json.loads(subprocess.check_output([*quote, "600519"])) == case["tools"]["get_quote"]
    run = [sys.executable, tools / "backtest.py", "run", "fixture.yaml", "600519", "--capital", "1000000"]
    assert json.loads(subprocess.check_output(run)) == case["tools"]["run_backtest"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [call["name"] for call in calls] == ["get_quote", "run_backtest"]
    assert calls[1]["args"]["strategy"] == "fixture.yaml"


def test_reviewer_receives_only_relevant_method_descriptions_separate_from_evidence():
    import json
    from types import SimpleNamespace

    case = next(c for c in CASES if c["id"] == "insufficient_sample")

    def request(**kwargs):
        context = json.loads(kwargs["messages"][-1]["content"])
        assert set(context["methods"]) == set(case["tools"])
        assert "前日收盘信号、次日开盘成交" in context["methods"]["run_backtest"]
        method = context["methods"]["run_backtest"]
        assert all(field in method for field in ("total_trades", "卖出笔数", "win_rate", "total_return", "小数比例"))
        assert context["source"] == case["tools"]
        return _review_response(ACCEPTED_REVIEW)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
    review_report(client, "test", case, reference_report(case))


def test_review_keeps_task_and_evidence_requirements_without_generation_templates():
    from tests.e2e.test_analysis_quality import report_prompt, report_task

    case = next(c for c in CASES if c["id"] == "insufficient_sample")
    task = report_task(case)
    assert "fixture.yaml" in task and "execution.limitations" in task
    assert all(path in task for path in case["required_paths"])
    assert "Report schema:" not in task and "Skill:" not in task
    prompt = report_prompt(task)
    assert task in prompt and "Report schema:" in prompt and "Skill:" in prompt
