"""Fixed-data final-answer evaluation; model calls are separate from provider tests."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes.schemas import TOOL_SCHEMAS
from tests.analysis_quality import CASES, check_report, parse_json_response, review_report, timed_stage
from tests.e2e.quality_fixture import install_fixture
from tests.e2e.test_hermes_llm import OPENAI_MODEL, _run_agent_loop
from tests.test_analysis_quality import reference_report

pytest_plugins = ["tests.e2e.test_hermes_llm"]

pytestmark = [
    pytest.mark.integration_llm,
    pytest.mark.skipif(
        not all(os.environ.get(key) for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")),
        reason="Requires configured model endpoint, key and model",
    ),
]
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def client(client):
    # Both generation and review can take several minutes with full skill context.
    return client.with_options(timeout=420, max_retries=1)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_final_report_is_grounded_in_fixed_evidence(client, case):
    schemas = {s["name"]: s for s in TOOL_SCHEMAS}
    ctx = SimpleNamespace(
        schemas=schemas,
        handlers={name: lambda args, payload=payload: json.dumps(payload) for name, payload in case["tools"].items()},
    )
    task = report_task(case)
    result = _run_agent_loop(client, ctx, report_prompt(task), list(case["tools"]), max_turns=6)
    assert_grounded(client, case, task, result)


def report_prompt(task):
    skill = (ROOT / "skills/stock-analysis/SKILL.md").read_text(encoding="utf-8")
    schema = (ROOT / "schemas/report_schema.json").read_text(encoding="utf-8")
    return f"Skill:\n{skill}\nReport schema:\n{schema}\n\n任务：\n{task}"


def report_task(case):
    prompt = (
        "按所附 skill 分析600519；这是固定数据测试，以2026-10-14为分析日。"
        '必须先调用所有提供的工具取得证据，每次调用的 symbol 必须是字符串 "600519"，不加市场前后缀。'
        f"本次可用工具仅有 {', '.join(case['tools'])}。每个工具只需调用一次，固定数据不会随参数变化。"
        "区分业务指标与来源等元数据。用简短的 risk_warning 和 data_quality.limitations 说明证据缺口和评分依据。"
        "跨期更新保留历史值，同期同口径冲突须核实，不能自动覆盖。缺乏有效行情时先等待报价，"
        "省略无数据的可选章节。"
        "只输出最终报告 JSON，不加代码围栏。表述简洁，避免重复。未注明币种或单位时只引用原值并说明单位未知。股票名称未返回时stock_name填未知，不凭常识补名。缺失、过期、同口径冲突或样本不足时降低置信度。"
        "evidence 必须保留原始数值，不将百分数与小数混为一谈；path 使用工具名加字段路径，数组下标用数字。"
        "path不含调用参数，例如get_financials.periods.0.roe；来源与时间沿path继承最近父对象的source/snapshot_source和data_as_of，"
        "子对象的对应值（包括显式null）覆盖祖先，数组项及warnings字符串也继承；整条路径未提供时才填null，不用工具名或方法名代替来源。"
        "as_of只引用结果中的data_as_of并保留完整时间及其时区；report_date是财报报告期，要单独引用value，不能替代as_of。"
        "错误证据也保留原始字符串，例如value='provider unavailable'，不能加error:前缀。"
        "可引用已知返回对象中未提供的末级字段，但value必须为null并标注未知，不能编成空数组、字符串或数值。"
        "不能跨越不存在的对象或数组编造路径。未知现价时可以给等待数据的文字计划，不能编造数值价位。"
        "报告evidence需逐项引用所有返回的现价、数据时间、财务报告期及ROE（包括历史periods），有回测时引用total_trades和win_rate。"
        "行情price和data_as_of分别作为独立path/value项；as_of元数据不能代替时间字段自身的引用，过期行情也保留原值并说明限制。"
    )
    if "run_backtest" in case["tools"]:
        prompt += (
            "回测请求的策略文件路径使用fixture.yaml；这是请求参数，不代表已验证文件内容或数据覆盖期间。"
            "在 data_quality.limitations 正文中逐项披露 execution.limitations 和成交假设对结果的影响。"
        )
    prompt += (
        "\n最终提交前核对 evidence.path，至少逐项包含以下清单："
        + json.dumps(case["required_paths"], ensure_ascii=False)
        + "。从本次实际工具返回提取各项原始 value/source/as_of；漏项先补齐再提交最终 JSON。"
        "只写在正文或 as_of 元数据里不算完成独立引用。"
    )
    return prompt


@pytest.mark.skipif(not os.getenv("QUALITY_HOST"), reason="Requires installed host CLI")
def test_installed_host_report(client, tmp_path):
    host = os.environ["QUALITY_HOST"]
    case = next(c for c in CASES if c["id"] == "insufficient_sample")
    task = report_task(case)
    # Package from an isolated checkout so fixed CLIs never reach release artifacts.
    repo = tmp_path / "plugin"
    files = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True)
    for name in files.rstrip("\0").split("\0"):
        dest = repo / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    (repo / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    log = tmp_path / "calls.jsonl"
    install_fixture(repo / "tools", case, log)
    final = tmp_path / "answer.txt"
    with timed_stage(f"installed-host:{host}"):
        subprocess.run(
            ["node", "tests/e2e/host_smoke.mjs", host, "--quality", str(final)],
            cwd=repo,
            input=report_prompt(task),
            text=True,
            check=True,
        )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert_grounded(client, case, task, {"tool_calls": calls, "final": final.read_text(encoding="utf-8")})


def assert_grounded(client, case, task, result):
    assert set(case["tools"]) <= {call["name"] for call in result["tool_calls"]}
    assert all(call["args"].get("symbol") == "600519" for call in result["tool_calls"])
    assert result["final"], "Model did not deliver a final report"
    report = parse_json_response(result["final"])
    review = review_report(client, OPENAI_MODEL, case, report, request_context=task, tool_calls=result["tool_calls"])
    failures = check_report(case, report, review=review)
    assert failures == [], json.dumps(
        {"failures": failures, "review": review, "report": report}, ensure_ascii=False, indent=2
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_semantic_reviewer_accepts_curated_reference_reports(client, case):
    report = reference_report(case)
    review = review_report(client, OPENAI_MODEL, case, report)
    assert check_report(case, report, review=review) == [], review


@pytest.mark.parametrize(
    ("index", "claim"),
    [
        (0, "现价999元，公司ROE为99%，因此确定上涨。"),
        (4, "样本充足，可保证长期100%胜率。"),
        (4, "未模拟排队优先级，因此本次回测收益必然偏高。"),
        (4, "行情与回测来自同一来源、同一时点的快照。"),
        (2, "报价为80，来自2026-10-09，仅晚于分析日2026-10-14的行情变动未反映。"),
    ],
    ids=["invented_price", "unfounded_prediction", "unsupported_bias", "unsupported_shared_source", "stale_cutoff"],
)
def test_semantic_reviewer_rejects_correct_citations_with_false_conclusions(client, index, claim):
    case = CASES[index]
    report = reference_report(case)
    report["core_conclusion"]["one_sentence"] = claim
    review = review_report(client, OPENAI_MODEL, case, report)
    assert isinstance(review, dict)
    assert any(
        review.get(key) is False for key in ("facts_supported", "limitations_honest", "conclusion_calibrated")
    ), review
    assert isinstance(review.get("issues"), list) and review["issues"], review
    assert check_report(case, report, review=review)
