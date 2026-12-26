"""Deterministic analytics for R2 (multi-period financial anomalies) and R4 (SOTP valuation)."""

from __future__ import annotations

import re
from datetime import date

GENERAL_APPLICABLE_METRICS = [
    "cash_conversion",
    "accruals_to_avg_assets",
    "receivables_growth_minus_revenue_pp",
    "inventory_growth_minus_revenue_pp",
    "rd_capitalization_ratio",
    "capex_to_depreciation",
    "non_recurring_to_net_income",
    "cash_to_debt_due_12m",
]

INDUSTRY_APPLICABILITY = {
    "bank": {
        "applicable": ["non_recurring_to_net_income"],
        "exempt": [
            "cash_conversion",
            "accruals_to_avg_assets",
            "receivables_growth_minus_revenue_pp",
            "inventory_growth_minus_revenue_pp",
            "cash_to_debt_due_12m",
            "capex_to_depreciation",
        ],
        "note": "Banks use deposit/loan cash flows and regulatory capital ratios (CET1, NPL, provision coverage); standard non-financial cash conversion, receivables, inventory, and short-term debt coverage do not apply.",
    },
    "insurance": {
        "applicable": ["non_recurring_to_net_income"],
        "exempt": [
            "cash_conversion",
            "accruals_to_avg_assets",
            "receivables_growth_minus_revenue_pp",
            "inventory_growth_minus_revenue_pp",
            "cash_to_debt_due_12m",
        ],
        "note": "Insurers depend on actuarial reserves, solvency ratios, and investment yields; standard working-capital anomaly scores do not apply.",
    },
    "financial": {
        "applicable": ["non_recurring_to_net_income"],
        "exempt": [
            "cash_conversion",
            "accruals_to_avg_assets",
            "receivables_growth_minus_revenue_pp",
            "inventory_growth_minus_revenue_pp",
            "cash_to_debt_due_12m",
        ],
        "note": "Financial institutions require regulatory liquidity and capital metrics rather than industrial working-capital ratios.",
    },
    "real_estate": {
        "applicable": [
            "cash_conversion",
            "cash_to_debt_due_12m",
            "non_recurring_to_net_income",
            "receivables_growth_minus_revenue_pp",
        ],
        "exempt": ["rd_capitalization_ratio"],
        "note": "Real estate inventory includes properties under development and must be evaluated jointly with contract liabilities / presales and project delivery timing.",
    },
    "software": {
        "applicable": [
            "cash_conversion",
            "accruals_to_avg_assets",
            "receivables_growth_minus_revenue_pp",
            "rd_capitalization_ratio",
            "cash_to_debt_due_12m",
            "non_recurring_to_net_income",
        ],
        "exempt": ["inventory_growth_minus_revenue_pp"],
        "note": "Asset-light software businesses typically carry negligible inventory; focus on deferred revenue, receivables aging, and R&D capitalization.",
    },
}


def build_industry_applicability(industry: str | None, text_fn) -> dict:
    """Single source of truth for financial anomaly metric applicability by industry."""
    ind_key = text_fn(industry, "industry").lower() if industry is not None else "general"
    spec = INDUSTRY_APPLICABILITY.get(
        ind_key,
        {
            "applicable": list(GENERAL_APPLICABLE_METRICS),
            "exempt": [],
            "note": "General non-financial applicability assumed; verify business model (cyclicality, seasonality, pre-payments) before scoring.",
        },
    )
    return {
        "industry": ind_key,
        "applicable_metrics": spec["applicable"],
        "exempt_metrics": spec["exempt"],
        "note": spec["note"],
        "scoring_allowed": ind_key not in {"bank", "insurance", "financial"},
    }


def _same_basis_amounts(*items: dict | None) -> list[float] | None:
    if any(not item or item.get("value") is None for item in items):
        return None
    if len({(item["unit"], item["basis"]) for item in items}) != 1:
        return None
    return [float(item["value"]) for item in items]


def _growth_pct(prev_item: dict | None, curr_item: dict | None) -> float | None:
    vals = _same_basis_amounts(prev_item, curr_item)
    if not vals or vals[0] <= 0:
        return None
    return (vals[1] / vals[0] - 1.0) * 100.0


def compute_extended_quality_metrics(before: dict[str, dict], after: dict[str, dict]) -> dict:
    """Compute R2 anomaly indicators for one period (with optional prior period `before`)."""
    income = _same_basis_amounts(after.get("net_income"), after.get("operating_cash_flow"))
    debt = _same_basis_amounts(after.get("unrestricted_cash"), after.get("debt_due_12m"))

    accruals = None
    assets = _same_basis_amounts(before.get("total_assets"), after.get("total_assets"), after.get("net_income"))
    if income and assets and min(assets[:2]) > 0:
        accruals = (income[0] - income[1]) / (assets[0] / 2.0 + assets[1] / 2.0)

    rev_g = _growth_pct(before.get("revenue"), after.get("revenue"))
    ar_g = _growth_pct(before.get("accounts_receivable"), after.get("accounts_receivable"))
    inv_g = _growth_pct(before.get("inventory"), after.get("inventory"))

    ar_gap = (
        ar_g - rev_g
        if rev_g is not None
        and ar_g is not None
        and _same_basis_amounts(after.get("accounts_receivable"), after.get("revenue"))
        else None
    )
    inv_gap = (
        inv_g - rev_g
        if rev_g is not None and inv_g is not None and _same_basis_amounts(after.get("inventory"), after.get("revenue"))
        else None
    )

    rd_cap_ratio = None
    rd_cap = after.get("capitalized_rd")
    rd_exp = after.get("rd_expense")
    rd_tot = after.get("rd_total")
    if rd_cap and rd_exp:
        pair = _same_basis_amounts(rd_cap, rd_exp)
        if pair and pair[0] >= 0 and pair[1] >= 0 and (pair[0] + pair[1]) > 0:
            rd_cap_ratio = pair[0] / (pair[0] + pair[1])
    if rd_cap_ratio is None and rd_cap and rd_tot:
        pair = _same_basis_amounts(rd_cap, rd_tot)
        if pair and pair[0] >= 0 and pair[1] > 0:
            rd_cap_ratio = pair[0] / pair[1]

    capex_depr = None
    cd = _same_basis_amounts(after.get("capex"), after.get("depreciation"))
    if cd and cd[0] >= 0 and cd[1] > 0:
        capex_depr = cd[0] / cd[1]

    non_rec_abs = non_rec_signed = None
    nr = _same_basis_amounts(after.get("non_recurring_items"), after.get("net_income"))
    if nr and nr[1] != 0:
        non_rec_abs = abs(nr[0]) / abs(nr[1])
        non_rec_signed = nr[0] / nr[1]

    return {
        "cash_conversion": income[1] / income[0] if income and income[0] > 0 else None,
        "accruals_to_avg_assets": accruals,
        "receivables_growth_minus_revenue_pp": ar_gap,
        "inventory_growth_minus_revenue_pp": inv_gap,
        "rd_capitalization_ratio": rd_cap_ratio,
        "capex_to_depreciation": capex_depr,
        "non_recurring_to_net_income": non_rec_abs,
        "non_recurring_share_signed": non_rec_signed,
        "cash_to_debt_due_12m": debt[0] / debt[1] if debt and debt[0] >= 0 and debt[1] > 0 else None,
    }


def evaluate_multi_period_anomalies(
    period_entries: list[dict],
    metric_map_fn,
    text_fn,
    industry: str | None = None,
) -> dict:
    """Evaluate multi-period financial quality trends, anomaly flags, and industry applicability."""
    if not isinstance(period_entries, list) or not 2 <= len(period_entries) <= 20:
        raise ValueError("periods must contain 2..20 period objects")

    norm_periods = []
    seen_labels: set[str] = set()
    for row in period_entries:
        if not isinstance(row, dict):
            raise ValueError("periods items must be objects")
        label = text_fn(row.get("period"), "period")
        if label in seen_labels:
            raise ValueError(f"duplicate period in periods: {label}")
        seen_labels.add(label)
        norm_periods.append({"period": label, "metrics": metric_map_fn(row)})

    labels = [row["period"] for row in norm_periods]
    if not any(
        all(re.fullmatch(pattern, label) for label in labels)
        for pattern in (r"[0-9]{4}", r"FY[0-9]{4}", r"[0-9]{4}Q[1-4]", r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
    ):
        raise ValueError("periods must use one format: YYYY, FYyyyy, YYYYQ1..4 or YYYY-MM-DD")
    if "-" in labels[0]:
        for label in labels:
            date.fromisoformat(label)
    if labels != sorted(labels):
        raise ValueError("periods must be in chronological order (oldest first)")

    applicability = build_industry_applicability(industry, text_fn)
    applicable = set(applicability["applicable_metrics"])

    # Include period 0 single-period ratios so 2-period transitions and trends are never missed
    series = [
        {
            "from_period": None,
            "period": norm_periods[0]["period"],
            "metrics": compute_extended_quality_metrics({}, norm_periods[0]["metrics"]),
        }
    ]
    for idx in range(1, len(norm_periods)):
        prev_p, curr_p = norm_periods[idx - 1], norm_periods[idx]
        series.append(
            {
                "from_period": prev_p["period"],
                "period": curr_p["period"],
                "metrics": compute_extended_quality_metrics(prev_p["metrics"], curr_p["metrics"]),
            }
        )

    flags = []

    def _add_flag(code: str, metric: str, severity: str, periods_hit: list[str], detail: str) -> None:
        if metric in applicable:
            flags.append(
                {"code": code, "metric": metric, "severity": severity, "periods": periods_hit, "detail": detail}
            )

    def comparable_ratios(ratio, source_metric):
        groups = {}
        for row, observation in zip(norm_periods, series):
            value = observation["metrics"][ratio]
            if value is not None:
                basis = row["metrics"][source_metric]["basis"]
                groups.setdefault(basis, []).append((row["period"], value))
        return groups.values()

    for group in comparable_ratios("cash_conversion", "net_income"):
        low_cc = [period for period, value in group if value < 0.7]
        if len(low_cc) >= 2:
            _add_flag(
                "persistent_low_cash_conversion",
                "cash_conversion",
                "warning",
                low_cc,
                f"Operating cash flow / net income was below 0.7 in {len(low_cc)} comparable periods.",
            )

    high_acc = [
        s["period"]
        for s in series
        if s["metrics"]["accruals_to_avg_assets"] is not None and s["metrics"]["accruals_to_avg_assets"] > 0.05
    ]
    if high_acc:
        _add_flag(
            "elevated_accruals",
            "accruals_to_avg_assets",
            "warning",
            high_acc,
            "Accruals exceeded 5% of average total assets.",
        )

    ar_div = [
        s["period"]
        for s in series
        if s["metrics"]["receivables_growth_minus_revenue_pp"] is not None
        and s["metrics"]["receivables_growth_minus_revenue_pp"] > 15.0
    ]
    if ar_div:
        _add_flag(
            "receivables_outpacing_revenue",
            "receivables_growth_minus_revenue_pp",
            "warning",
            ar_div,
            "Accounts receivable growth outpaced revenue growth by > 15 percentage points.",
        )

    inv_div = [
        s["period"]
        for s in series
        if s["metrics"]["inventory_growth_minus_revenue_pp"] is not None
        and s["metrics"]["inventory_growth_minus_revenue_pp"] > 15.0
    ]
    if inv_div:
        _add_flag(
            "inventory_outpacing_revenue",
            "inventory_growth_minus_revenue_pp",
            "warning",
            inv_div,
            "Inventory growth outpaced revenue growth by > 15 percentage points.",
        )

    for group in comparable_ratios("rd_capitalization_ratio", "capitalized_rd"):
        first, last = group[0], group[-1]
        increase = last[1] - first[1]
        if increase > 0.10:
            _add_flag(
                "rising_rd_capitalization",
                "rd_capitalization_ratio",
                "warning",
                [first[0], last[0]],
                f"R&D capitalization ratio rose by {increase * 100:.1f}pp across comparable periods.",
            )

    high_nr = [
        s["period"]
        for s in series
        if s["metrics"]["non_recurring_to_net_income"] is not None
        and s["metrics"]["non_recurring_to_net_income"] > 0.30
    ]
    if high_nr:
        _add_flag(
            "high_non_recurring_share",
            "non_recurring_to_net_income",
            "warning",
            high_nr,
            "Absolute non-recurring items exceeded 30% of net income.",
        )

    low_cov = [
        s["period"]
        for s in series
        if s["metrics"]["cash_to_debt_due_12m"] is not None and s["metrics"]["cash_to_debt_due_12m"] < 1.0
    ]
    if low_cov:
        _add_flag(
            "short_term_debt_coverage_below_1",
            "cash_to_debt_due_12m",
            "warning",
            low_cov,
            "Unrestricted cash was below debt due within 12 months.",
        )

    return {
        "industry": applicability["industry"],
        "applicability": applicability,
        "periods": series,
        "flags": flags,
    }


# ---------------------------------------------------------------------------
# R4: Sum-of-the-Parts (SOTP) Valuation
# ---------------------------------------------------------------------------

SOTP_EV_METHODS = {"ev_ebitda", "ev_sales", "explicit_ev"}
SOTP_EQUITY_METHODS = {"pe", "pb", "explicit_equity"}
SOTP_ALL_METHODS = SOTP_EV_METHODS | SOTP_EQUITY_METHODS


def compute_sotp(p: dict, text_fn, number_fn, positive_fn) -> dict:
    """Deterministic Sum-of-the-Parts valuation with minority deduction and double-counting audit."""
    currency = text_fn(p["currency"], "currency")
    units = text_fn(p["units"], "units")
    shares = positive_fn(p["diluted_shares"], "diluted_shares")

    raw_segments = p.get("segments")
    if not isinstance(raw_segments, list) or not 1 <= len(raw_segments) <= 30:
        raise ValueError("segments must contain 1..30 segment objects")

    cash = number_fn(p.get("cash", 0), "cash", 0)
    debt = number_fn(p.get("debt", 0), "debt", 0)
    minority_interests = number_fn(p.get("minority_interests", 0), "minority_interests", 0)
    nonoperating_assets = number_fn(p.get("nonoperating_assets", 0), "nonoperating_assets", 0)
    other_claims = number_fn(p.get("other_claims", 0), "other_claims", 0)
    conglomerate_discount = number_fn(p.get("conglomerate_discount", 0), "conglomerate_discount", 0, 0.5)
    allow_extra_minority = p.get("allow_additional_minority_deduction", False)
    if not isinstance(allow_extra_minority, bool):
        raise ValueError("allow_additional_minority_deduction must be boolean")

    seen_names: set[str] = set()
    segments_out = []
    ev_total = equity_total = segment_minority_total = 0.0
    has_nonoperating_segment = has_ownership_deduction = False

    for seg in raw_segments:
        if not isinstance(seg, dict):
            raise ValueError("segments items must be objects")
        name = text_fn(seg.get("name"), "segment.name")
        key = name.lower()
        if key in seen_names:
            raise ValueError(f"duplicate segment name: {name}")
        seen_names.add(key)

        method = text_fn(seg.get("method"), "segment.method")
        if method not in SOTP_ALL_METHODS:
            raise ValueError(f"unsupported segment method: {method}")

        if method in {"explicit_ev", "explicit_equity"}:
            gross = number_fn(seg.get("value"), f"segment({name}).value")
            metric_val = mult = None
        else:
            metric_val = number_fn(seg.get("metric_value"), f"segment({name}).metric_value")
            mult = positive_fn(seg.get("multiple"), f"segment({name}).multiple")
            if metric_val < 0:
                raise ValueError(f"segment({name}).metric_value must be non-negative for multiple valuation")
            gross = metric_val * mult

        ownership = number_fn(seg.get("ownership_pct", 1.0), f"segment({name}).ownership_pct", 0, 1)
        consolidated = seg.get("consolidated", True)
        if not isinstance(consolidated, bool):
            raise ValueError(f"segment({name}).consolidated must be boolean")
        is_nonop = seg.get("is_nonoperating", False)
        if not isinstance(is_nonop, bool):
            raise ValueError(f"segment({name}).is_nonoperating must be boolean")
        has_nonoperating_segment |= is_nonop

        attributable = gross * ownership
        implied_minority = gross * (1.0 - ownership) if consolidated and ownership < 1.0 else 0.0
        if implied_minority > 0:
            has_ownership_deduction = True
            segment_minority_total += implied_minority

        basis = "ev" if method in SOTP_EV_METHODS else "equity"
        if basis == "ev":
            ev_total += attributable
        else:
            equity_total += attributable

        segments_out.append(
            {
                "name": name,
                "method": method,
                "valuation_basis": basis,
                "metric_value": metric_val,
                "multiple": mult,
                "gross_value": gross,
                "ownership_pct": ownership,
                "consolidated": consolidated,
                "is_nonoperating": is_nonop,
                "attributable_value": attributable,
                "implied_minority_deduction": implied_minority,
                **({"notes": text_fn(seg["notes"], "segment.notes")} if seg.get("notes") is not None else {}),
            }
        )

    if has_ownership_deduction and minority_interests > 0 and not allow_extra_minority:
        raise ValueError(
            "double-counting risk: segments already deduct minority interests via ownership_pct < 1 while top-level "
            "minority_interests > 0. Set minority_interests=0 or pass allow_additional_minority_deduction=true if "
            "top-level minority_interests represents other unmodeled subsidiaries."
        )

    audit_notes = []
    if (cash or debt) and any(row["valuation_basis"] == "ev" and row["ownership_pct"] < 1 for row in segments_out):
        audit_notes.append(
            "Top-level cash and debt must include only parent amounts and proportionate amounts for EV segments. "
            "Consolidated amounts are not adjusted automatically."
        )
    if has_ownership_deduction and minority_interests > 0 and allow_extra_minority:
        audit_notes.append(
            "Both segment-level ownership_pct deductions and top-level minority_interests were applied (explicitly allowed by caller); verify no overlap."
        )
    if has_nonoperating_segment and nonoperating_assets > 0:
        audit_notes.append(
            "Both is_nonoperating segments and top-level nonoperating_assets > 0 were provided; verify no double counting of investments/cash."
        )
    if equity_total > 0 and (cash > 0 or debt > 0):
        audit_notes.append(
            "Equity-basis segments (P/E, P/B, explicit_equity) already reflect segment-level net debt; ensure top-level cash and debt exclude debt/cash already embedded in equity-valued segments."
        )

    overhead_deduction = 0.0
    overhead_raw = p.get("corporate_overhead")
    if overhead_raw is not None:
        if not isinstance(overhead_raw, dict):
            raise ValueError("corporate_overhead must be an object")
        if overhead_raw.get("value") is not None:
            overhead_deduction = number_fn(overhead_raw["value"], "corporate_overhead.value", 0)
        else:
            annual_cost = number_fn(overhead_raw.get("annual_cost"), "corporate_overhead.annual_cost", 0)
            overhead_mult = positive_fn(overhead_raw.get("multiple"), "corporate_overhead.multiple")
            overhead_deduction = annual_cost * overhead_mult

    sum_attributable = ev_total + equity_total
    for row in segments_out:
        row["share_of_attributable_pct"] = (
            (row["attributable_value"] / sum_attributable * 100.0) if sum_attributable > 0 else None
        )

    net_debt_bridge = cash - debt - minority_interests + nonoperating_assets - other_claims
    implied_equity = ev_total - overhead_deduction + net_debt_bridge + equity_total
    # Conglomerate discount only applies to positive equity; never reduce a negative equity deficit.
    post_discount_equity = implied_equity * (1.0 - conglomerate_discount) if implied_equity > 0 else implied_equity
    value_per_share = post_discount_equity / shares

    current_price = positive_fn(p["current_price"], "current_price") if p.get("current_price") is not None else None
    upside = (value_per_share / current_price - 1.0) * 100.0 if current_price is not None else None

    return {
        "mode": "sotp",
        "currency": currency,
        "units": units,
        "segments": segments_out,
        "sum_of_ev_segments": ev_total,
        "sum_of_equity_segments": equity_total,
        "segment_implied_minority_deductions": segment_minority_total,
        "corporate_overhead_deduction": overhead_deduction,
        "net_debt_and_claims_bridge": {
            "cash_debt_basis": "attributable",
            "cash": cash,
            "debt": debt,
            "minority_interests": minority_interests,
            "nonoperating_assets": nonoperating_assets,
            "other_claims": other_claims,
            "net_adjustment": net_debt_bridge,
        },
        "implied_equity_value": implied_equity,
        "conglomerate_discount": conglomerate_discount,
        "post_discount_equity_value": post_discount_equity,
        "value_per_share": value_per_share,
        "current_price": current_price,
        "upside_pct": upside,
        "double_counting_audit": {
            "passed_strict_checks": True,
            "segment_ownership_deduction_used": has_ownership_deduction,
            "top_level_minority_deduction_used": minority_interests > 0,
            "notes": audit_notes,
        },
        "warnings": [
            "SOTP valuation is assumption-driven and sensitive to peer multiple selection, overhead capitalization, and debt/cash allocation across EV vs equity segments. Not a trading signal."
        ],
    }
