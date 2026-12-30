"""Income statement breakdown for Sankey visualization (A-share + Yahoo Finance + US segments)."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

from _cache import DAY, cached
from _stock_codes import _A_INDEX_RE, _canonical_symbol, _cn_code, detect_market, normalize_stock_code
from _subproc import finite_float, first_finite, http_get, json_safe, socket_timeout

_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
_A_SHARE_BUDGET_S = 10.0
_US_TOTAL_BUDGET_S = 10.5
_SEG_HTTP_TIMEOUT_S = 3.5

_OPEX_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("rd", "研发费用", "rd_expense"),
    ("sga", "销售及管理", "sga_expense"),
    ("sales", "销售费用", "sales_expense"),
    ("admin", "管理费用", "admin_expense"),
    ("operate_tax", "税金及附加", "operate_tax"),
    ("finance", "财务费用", "finance_expense"),
)

# Per-date A-share segment record: (MAINOP_TYPE code, Chinese label, segment list)
_AShareSegEntry = tuple[str, str, list[dict[str, Any]]]


def _pct(part: float | None, total: float | None) -> float | None:
    if part is None or total is None or total <= 0:
        return None
    return round(part / total * 100.0, 2)


def _yoy(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev <= 0:
        return None
    return round((cur - prev) / prev * 100.0, 2)


def _period_label(raw_date: str, freq: str, raw_label: str | None = None) -> str:
    if raw_label:
        return str(raw_label)
    if len(raw_date) < 10:
        return raw_date
    year = raw_date[:4]
    if freq == "annual":
        return f"{year} 年报"
    month = int(raw_date[5:7])
    quarter = (month - 1) // 3 + 1
    return f"{year} Q{quarter}"


def pair_yoy_periods(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """Pair each period (newest-first) with its prior-year comparable period (+/- 20 days)."""
    parsed: list[tuple[date | None, dict[str, Any]]] = []
    for row in rows:
        raw_date = str(row.get("date") or "")[:10]
        try:
            dt = date.fromisoformat(raw_date)
        except ValueError:
            dt = None
        parsed.append((dt, row))

    pairs: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for dt, row in parsed:
        match: dict[str, Any] | None = None
        if dt is not None:
            target_year = dt.year - 1
            try:
                expected = dt.replace(year=target_year)
            except ValueError:
                expected = dt.replace(year=target_year, day=28)
            # Match exact day or +/- 20 days without filtering by calendar year so 52/53-week
            # periods crossing Dec/Jan (e.g. 2026-01-03 vs 2024-12-28) pair cleanly.
            best_diff = 21
            for cand_dt, cand_row in parsed:
                if cand_dt is None:
                    continue
                diff = abs((expected - cand_dt).days)
                if diff < best_diff:
                    best_diff = diff
                    match = cand_row
        pairs.append((row, match))
    return pairs


def _resolve_gross_cost(row: dict[str, Any]) -> tuple[float | None, float | None, float | None, bool]:
    revenue = finite_float(row.get("revenue"))
    cost = finite_float(row.get("cost_of_revenue"))
    gross = finite_float(row.get("gross_profit"))
    if gross is None and revenue is not None and cost is not None:
        gross = revenue - cost
    elif cost is None and revenue is not None and gross is not None:
        cost = revenue - gross
    is_financial_like = cost is None and gross is None
    return revenue, cost, gross, is_financial_like


def _reconcile_opex(
    row: dict[str, Any], prev_map: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], float | None]:
    """Build itemized positive operating expenses and reconciled total operating expense."""
    revenue, _, gross, is_financial_like = _resolve_gross_cost(row)
    opex_total = finite_float(row.get("operating_expense"))
    operating_income = finite_float(row.get("operating_income"))
    prev = prev_map or {}

    items: list[dict[str, Any]] = []
    known_sum = 0.0
    for key, label, field in _OPEX_FIELDS:
        amount = finite_float(row.get(field))
        if amount is not None and amount > 0:
            known_sum += amount
            items.append(
                {
                    "key": key,
                    "label": label,
                    "amount": amount,
                    "pct": _pct(amount, revenue),
                    "yoy": _yoy(amount, finite_float(prev.get(field))),
                }
            )

    implied: float | None = None
    if gross is not None and operating_income is not None:
        implied = gross - operating_income
    elif is_financial_like and revenue is not None and operating_income is not None:
        implied = revenue - operating_income

    effective = opex_total if (opex_total is not None and opex_total > 0) else implied
    if effective is not None and effective > 0:
        if not items:
            # No itemized breakdown (e.g. bank/insurer or total-only statement): emit single generic "opex"
            # so the Sankey renders one aggregate bar without a redundant 1-to-1 child bar.
            items.append(
                {
                    "key": "opex",
                    "label": "营业费用",
                    "amount": effective,
                    "pct": _pct(effective, revenue),
                    "yoy": None,
                }
            )
            known_sum = effective
        else:
            residual = effective - known_sum
            if residual > max(1.0, (revenue or 0.0) * 0.002):
                items.append(
                    {
                        "key": "other_opex",
                        "label": "其他营业费用",
                        "amount": residual,
                        "pct": _pct(residual, revenue),
                        "yoy": None,
                    }
                )
                known_sum += residual

    items.sort(key=lambda item: item["amount"], reverse=True)
    total_opex = known_sum if known_sum > 0 else (effective if (effective is not None and effective > 0) else None)
    return items, total_opex


def _compute_other_net(row: dict[str, Any]) -> tuple[float | None, float | None]:
    """Compute (visible_interest, other_net) so operating_income + other_net - tax - visible_interest == net_income."""
    revenue = finite_float(row.get("revenue"))
    operating_income = finite_float(row.get("operating_income"))
    net_income = finite_float(row.get("net_income"))
    tax = finite_float(row.get("tax"))
    interest = finite_float(row.get("interest"))

    pos_tax = tax if (tax is not None and tax > 0) else 0.0
    # Only break out interest separately when material (> 0.2% of revenue);
    # otherwise fold it into `other_net` so displayed inflows/outflows reconcile exactly.
    show_interest = interest is not None and interest > 0 and (revenue is None or interest > revenue * 0.002)
    visible_interest = interest if show_interest else None
    pos_interest = visible_interest or 0.0

    other_net: float | None = None
    if operating_income is not None and net_income is not None:
        other_net = net_income + pos_tax + pos_interest - operating_income
    return visible_interest, other_net


_OTHER_SEGMENT_NAMES = frozenset({"其他", "其他(补充)", "其他业务", "other"})


def _is_other_segment(seg: dict[str, Any]) -> bool:
    return str(seg.get("name") or "").strip().lower() in _OTHER_SEGMENT_NAMES and not seg.get("children")


def _clean_segment(seg: dict[str, Any], total_rev: float | None) -> dict[str, Any] | None:
    name = str(seg.get("name") or "").strip()
    amt = finite_float(seg.get("amount"))
    if not name or amt is None or amt <= 0:
        return None
    pct_val = finite_float(seg.get("pct"))
    if pct_val is None and total_rev is not None and total_rev > 0:
        pct_val = _pct(amt, total_rev)
    yoy_val = finite_float(seg.get("yoy"))
    out: dict[str, Any] = {"name": name, "amount": amt, "pct": pct_val, "yoy": yoy_val}
    raw_children = seg.get("children")
    if isinstance(raw_children, list) and raw_children:
        cleaned_children = [c for child in raw_children if (c := _clean_segment(child, total_rev)) is not None]
        if len(cleaned_children) >= 2:
            cleaned_children.sort(key=lambda item: item["amount"], reverse=True)
            out["children"] = cleaned_children
    return out


def build_income_flow_period(
    cur: dict[str, Any],
    prev: dict[str, Any] | None = None,
    *,
    freq: str = "quarterly",
    segments: list[dict[str, Any]] | None = None,
    segments_note: str | None = None,
    segments_exact: bool = False,
) -> dict[str, Any]:
    """Normalize one income statement period into a Sankey-ready structure."""
    raw_date = str(cur.get("date") or "")[:10]
    label = _period_label(raw_date, freq, cur.get("label"))

    revenue, cost, gross, is_financial_like = _resolve_gross_cost(cur)
    operating_income = finite_float(cur.get("operating_income"))
    tax = finite_float(cur.get("tax"))
    net_income = finite_float(cur.get("net_income"))

    prev_map = prev or {}
    prev_rev, prev_cost, prev_gross, _ = _resolve_gross_cost(prev_map)

    opex_items, final_opex = _reconcile_opex(cur, prev_map)
    _, prev_opex = _reconcile_opex(prev_map) if prev_map else ([], None)

    visible_interest, other_net = _compute_other_net(cur)
    prev_interest, prev_other_net = _compute_other_net(prev_map) if prev_map else (None, None)

    pos_tax = tax if (tax is not None and tax > 0) else 0.0
    prev_tax = finite_float(prev_map.get("tax"))

    can_sankey = True
    non_sankey_reason: str | None = None
    if revenue is None or revenue <= 0:
        can_sankey = False
        non_sankey_reason = "当期营业收入缺失或非正，无法绘制正向收支桑基图"
    elif net_income is None:
        can_sankey = False
        non_sankey_reason = "当期净利润缺失，已切换为收支对照条形图"
    elif net_income <= 0:
        can_sankey = False
        non_sankey_reason = "当期净利润为亏损，桑基图仅适用于正向盈利分流，已切换为收支对照条形图"
    elif not is_financial_like and (gross is None or gross <= 0):
        can_sankey = False
        non_sankey_reason = "当期毛利为负或缺失，已切换为收支对照条形图"
    elif operating_income is None:
        can_sankey = False
        non_sankey_reason = "当期营业利润缺失，已切换为收支对照条形图"
    elif operating_income <= 0:
        can_sankey = False
        non_sankey_reason = "当期营业利润为亏损（靠营业外项转正），已切换为收支对照条形图"
    else:
        spine_amt = revenue if is_financial_like else gross
        opex_amt = final_opex or 0.0
        tax_int_out = pos_tax + (visible_interest or 0.0)
        if spine_amt is not None and operating_income + opex_amt > spine_amt + max(
            1.0, revenue * 0.005, spine_amt * 0.015
        ):
            can_sankey = False
            non_sankey_reason = "当期存在较大营业内净收益（如利息净收入或投资收益），已切换为收支对照条形图"
        elif tax_int_out > operating_income + max(1.0, operating_income * 0.01) or (
            other_net is not None and other_net > net_income + max(1.0, net_income * 0.01)
        ):
            can_sankey = False
            non_sankey_reason = "当期非经营性收益高于净利润（税费主要由非经常性收益覆盖），已切换为收支对照条形图"

    clean_segments: list[dict[str, Any]] = []
    # Only derive missing pct against current-period revenue when segments match this exact period;
    # non-exact cumulative reference segments must never be divided by single-quarter revenue.
    pct_denom = revenue if segments_exact else None
    for seg in segments or []:
        cleaned = _clean_segment(seg, pct_denom)
        if cleaned is not None:
            clean_segments.append(cleaned)
    clean_segments.sort(key=lambda item: item["amount"], reverse=True)

    # When exact segments sum slightly below total revenue, add/merge a balancing "其他业务" node
    # so the left side fills the full height of the central Revenue bar cleanly.
    if segments_exact and clean_segments and revenue is not None and revenue > 0:
        seg_sum = sum(s["amount"] for s in clean_segments)
        gap = revenue - seg_sum
        if gap > revenue * 0.008 and seg_sum >= revenue * 0.65:
            existing_other = next((s for s in clean_segments if _is_other_segment(s)), None)
            if existing_other is not None:
                if existing_other["name"] in ("其他", "其他(补充)"):
                    existing_other["name"] = "其他业务"
                existing_other["amount"] = round(existing_other["amount"] + gap, 2)
                existing_other["pct"] = _pct(existing_other["amount"], revenue)
                existing_other["yoy"] = None
            else:
                clean_segments.append(
                    {
                        "name": "其他业务",
                        "amount": round(gap, 2),
                        "pct": _pct(gap, revenue),
                        "yoy": None,
                    }
                )
            clean_segments.sort(key=lambda item: item["amount"], reverse=True)

    return json_safe(
        {
            "date": raw_date,
            "label": label,
            "revenue": revenue,
            "revenue_yoy": _yoy(revenue, prev_rev),
            "cost_of_revenue": cost,
            "cost_pct": _pct(cost, revenue),
            "cost_yoy": _yoy(cost, prev_cost),
            "gross_profit": gross,
            "gross_margin": _pct(gross, revenue),
            "gross_yoy": _yoy(gross, prev_gross),
            "opex_items": opex_items,
            "operating_expense": final_opex,
            "operating_expense_yoy": _yoy(final_opex, prev_opex),
            "operating_income": operating_income,
            "operating_margin": _pct(operating_income, revenue),
            "operating_yoy": _yoy(operating_income, finite_float(prev_map.get("operating_income"))),
            "tax": tax,
            "tax_pct": _pct(pos_tax if pos_tax > 0 else None, revenue),
            "tax_yoy": _yoy(pos_tax if pos_tax > 0 else None, prev_tax if (prev_tax and prev_tax > 0) else None),
            "interest": visible_interest,
            "interest_pct": _pct(visible_interest, revenue),
            "interest_yoy": _yoy(visible_interest, prev_interest),
            "other_net": other_net,
            "other_net_yoy": _yoy(other_net, prev_other_net) if (other_net is not None and other_net > 0) else None,
            "net_income": net_income,
            "net_margin": _pct(net_income, revenue),
            "net_income_yoy": _yoy(net_income, finite_float(prev_map.get("net_income"))),
            "is_financial_like": is_financial_like,
            "segments": clean_segments,
            "segments_note": segments_note if clean_segments else None,
            "segments_exact": bool(segments_exact and len(clean_segments) >= 2),
            "can_sankey": can_sankey,
            "non_sankey_reason": non_sankey_reason,
        }
    )


def _compress_segments(items: list[dict[str, Any]], max_items: int = 6) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda x: x["amount"], reverse=True)
    if len(ordered) <= max_items:
        return ordered
    # Pull any pre-existing "Other" items into the tail bucket so we never emit duplicate "Other" bars.
    named = [x for x in ordered if not _is_other_segment(x)]
    others = [x for x in ordered if _is_other_segment(x)]
    head = named[: max_items - 1]
    tail = named[max_items - 1 :] + others
    if not tail:
        return head
    tail_amt = sum(x["amount"] for x in tail)
    all_have_pct = all(x.get("pct") is not None for x in tail)
    tail_pct = round(sum(float(x["pct"]) for x in tail), 2) if all_have_pct else None
    other_label = "Other" if any(str(x.get("name") or "").strip().lower() == "other" for x in others) else "其他业务"
    head.append({"name": other_label, "amount": tail_amt, "pct": tail_pct, "yoy": None})
    return head


def _fetch_a_share_segments_history(
    em_code: str, *, timeout: float = _SEG_HTTP_TIMEOUT_S
) -> tuple[dict[str, _AShareSegEntry], bool]:
    """Fetch multi-period A-share revenue breakdown by product (fallback: industry) from EastMoney.

    Returns `(by_date, failed)` where `by_date[rdate] = (mtype, label, items)` preserves each date's
    classification taxonomy (`"2"`=product, `"1"`=industry) so cross-taxonomy math never happens.
    """
    if timeout <= 0.3:
        return {}, True
    try:
        resp = http_get(
            "https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax",
            params={"code": em_code},
            headers=_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            return {}, True
        rows = body.get("zygcfx") or []
        if not rows:
            return {}, False

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            rdate = str(r.get("REPORT_DATE") or "")[:10]
            mtype = str(r.get("MAINOP_TYPE") or "")
            name = str(r.get("ITEM_NAME") or "").strip()
            amt = finite_float(r.get("MAIN_BUSINESS_INCOME"))
            ratio = finite_float(r.get("MBI_RATIO"))
            if not rdate or not name or name.startswith(("其中:", "其中：")) or amt is None or amt <= 0:
                continue
            pct = round(ratio * 100.0, 2) if ratio is not None else None
            grouped.setdefault((rdate, mtype), []).append({"name": name, "amount": amt, "pct": pct})

        all_dates = sorted({d for d, _ in grouped}, reverse=True)
        by_date: dict[str, _AShareSegEntry] = {}
        for rdate in all_dates:
            for mtype, label in (("2", "按产品分类"), ("1", "按行业分类")):
                cand = grouped.get((rdate, mtype))
                if cand and len(cand) >= 2:
                    by_date[rdate] = (mtype, label, cand)
                    break
        return by_date, False
    except Exception:
        return {}, True


def _subtract_cum_segments(
    cur_items: list[dict[str, Any]],
    prev_items: list[dict[str, Any]],
    ref_rev: float | None = None,
) -> list[dict[str, Any]] | None:
    """Derive standalone quarterly segments by differencing two cumulative periods only when names stay aligned."""
    prev_cum = {x["name"]: x["amount"] for x in prev_items}
    cur_names = {x["name"] for x in cur_items}
    delta_base = (
        ref_rev
        if (ref_rev is not None and ref_rev > 0)
        else (sum(x["amount"] for x in cur_items) - sum(prev_cum.values()))
    )
    if delta_base <= 0:
        return None
    unmatched_prev = sum(v for k, v in prev_cum.items() if k not in cur_names)
    unmatched_cur = sum(x["amount"] for x in cur_items if x["name"] not in prev_cum)
    # Reject differencing when a renamed/merged segment would inflate standalone amounts.
    if unmatched_prev > delta_base * 0.02 or unmatched_cur > delta_base * 0.02:
        return None
    diffs: list[dict[str, Any]] = []
    neg_total = 0.0
    for x in cur_items:
        if x["name"] not in prev_cum:
            continue
        delta = x["amount"] - prev_cum[x["name"]]
        if delta < 0:
            neg_total += abs(delta)
            continue
        if delta > 0:
            diffs.append({"name": x["name"], "amount": delta, "pct": None})
    # Reject differencing when any material segment shrank (e.g. restatement/refund) so we never
    # silently drop negative deltas and present the remaining segments as exact.
    if neg_total > delta_base * 0.005:
        return None
    return diffs if len(diffs) >= 2 else None


def _match_a_share_period_segments(
    cur_date: str,
    cur_rev: float | None,
    freq: str,
    by_date: dict[str, _AShareSegEntry],
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Match exact period segments (with YoY) using matching `MAINOP_TYPE` taxonomy only."""
    if not by_date or len(cur_date) < 10 or cur_date not in by_date:
        return [], None, False

    cur_mtype, cur_label, cur_items = by_date[cur_date]

    def items_if_same_type(target_date: str) -> list[dict[str, Any]] | None:
        entry = by_date.get(target_date)
        if entry is None or entry[0] != cur_mtype:
            return None
        return entry[2]

    def with_yoy(items: list[dict[str, Any]], prev_items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        prev_by_name = {x["name"]: x["amount"] for x in (prev_items or [])}
        enriched = []
        for x in items:
            enriched.append(
                {
                    "name": x["name"],
                    "amount": x["amount"],
                    "pct": _pct(x["amount"], cur_rev) if cur_rev else x.get("pct"),
                    "yoy": _yoy(x["amount"], prev_by_name.get(x["name"])),
                }
            )
        return _compress_segments(enriched)

    year = int(cur_date[:4])
    mmdd = cur_date[5:10]
    prev_year_date = f"{year - 1}-{mmdd}"

    if freq == "annual":
        total = sum(x["amount"] for x in cur_items)
        if cur_rev and 0.65 * cur_rev <= total <= 1.15 * cur_rev:
            return with_yoy(cur_items, items_if_same_type(prev_year_date)), f"{cur_label}（{cur_date}）", True
        return [], None, False

    # Quarterly mode: Q1 cumulative equals Q1 standalone; Q2/Q3/Q4 require same-taxonomy prior cumulative date.
    if mmdd == "03-31":
        total = sum(x["amount"] for x in cur_items)
        if cur_rev and 0.65 * cur_rev <= total <= 1.15 * cur_rev:
            return with_yoy(cur_items, items_if_same_type(prev_year_date)), f"{cur_label}（{cur_date}）", True
    else:
        prev_cum_map = {"06-30": f"{year}-03-31", "09-30": f"{year}-06-30", "12-31": f"{year}-09-30"}
        prev_cum_date = prev_cum_map.get(mmdd)
        prev_cum_items = items_if_same_type(prev_cum_date) if prev_cum_date else None
        if prev_cum_items is not None:
            diffs = _subtract_cum_segments(cur_items, prev_cum_items, cur_rev)
            if diffs is not None:
                total = sum(x["amount"] for x in diffs)
                if cur_rev and 0.70 * cur_rev <= total <= 1.15 * cur_rev:
                    py_cur_items = items_if_same_type(prev_year_date)
                    py_prev_cum_date = prev_cum_map.get(mmdd, "").replace(f"{year}-", f"{year - 1}-", 1)
                    py_prev_cum_items = items_if_same_type(py_prev_cum_date) if py_prev_cum_date else None
                    py_diffs = (
                        _subtract_cum_segments(py_cur_items, py_prev_cum_items)
                        if (py_cur_items is not None and py_prev_cum_items is not None)
                        else None
                    )
                    return with_yoy(diffs, py_diffs), f"{cur_label}（单季还原 {cur_date}）", True

    return [], None, False


def _em_code_for_a_share(symbol: str) -> str:
    return _cn_code(symbol).upper()


def _fetch_a_share_income_flow(symbol: str, *, freq: str, periods: int) -> dict[str, Any]:
    em_code = _em_code_for_a_share(symbol)
    report_date_type = "1" if freq == "annual" else "2"
    report_type = "1" if freq == "annual" else "2"
    deadline = time.monotonic() + _A_SHARE_BUDGET_S

    # Discover companyType (4=general, 3=bank, 2=insurance, 1=broker)
    dates: list[str] = []
    company_type = "4"
    for ctype in ("4", "3", "2", "1"):
        rem = deadline - time.monotonic()
        if rem <= 0.3:
            raise ValueError(f"东方财富利润表请求超时 ({symbol})")
        try:
            resp = http_get(
                "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/lrbDateAjaxNew",
                params={"companyType": ctype, "reportDateType": report_date_type, "code": em_code},
                headers=_HEADERS,
                timeout=min(4.0, rem),
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError("non-dict payload")
            rows = payload.get("data") or []
        except Exception:
            raise ValueError(f"东方财富利润表接口暂不可用 ({symbol})") from None
        if payload.get("status") == -1:
            break
        if rows:
            company_type = ctype
            dates = [str(r.get("REPORT_DATE", ""))[:10] for r in rows if isinstance(r, dict) and r.get("REPORT_DATE")]
            break

    if not dates:
        raise ValueError(f"未查到 {symbol} 的利润表报告期")

    # Need extra 4 quarters (or 1 year) to compute YoY for the latest `periods` rows
    fetch_count = min(len(dates), periods + (4 if freq == "quarterly" else 1))
    need_dates = dates[:fetch_count]
    batches = [",".join(need_dates[i : i + 5]) for i in range(0, len(need_dates), 5)]

    def fetch_batch(batch: str) -> list[dict[str, Any]]:
        rem = deadline - time.monotonic()
        if rem <= 0.3:
            raise ValueError(f"东方财富利润表请求超时 ({symbol})")
        try:
            resp = http_get(
                "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/lrbAjaxNew",
                params={
                    "companyType": company_type,
                    "reportDateType": "0",
                    "reportType": report_type,
                    "dates": batch,
                    "code": em_code,
                },
                headers=_HEADERS,
                timeout=min(5.0, rem),
            )
            resp.raise_for_status()
            body = resp.json()
            if not isinstance(body, dict):
                raise ValueError("non-dict payload")
            data = body.get("data")
        except Exception:
            raise ValueError(f"东方财富利润表数据暂不可用 ({symbol})") from None
        if not isinstance(data, list) or not data:
            raise ValueError(f"东方财富未返回 {symbol} 的利润表明细")
        return data

    # Fetch income statement batches and optional product segments in parallel within the shared budget.
    raw_items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(4, len(batches) + 1)) as pool:
        batch_futs = [pool.submit(fetch_batch, b) for b in batches]
        seg_timeout = min(_SEG_HTTP_TIMEOUT_S, max(0.0, deadline - time.monotonic() - 1.0))
        seg_fut = pool.submit(_fetch_a_share_segments_history, em_code, timeout=seg_timeout)
        for fut in batch_futs:
            raw_items.extend(fut.result())
        seg_by_date, seg_failed = seg_fut.result()

    raw_rows: list[dict[str, Any]] = []
    for r in raw_items:
        if not isinstance(r, dict):
            continue
        rev = first_finite(r.get("TOTAL_OPERATE_INCOME"), r.get("OPERATE_INCOME"))
        cost = finite_float(r.get("OPERATE_COST"))
        raw_rows.append(
            {
                "date": str(r.get("REPORT_DATE", ""))[:10],
                "label": r.get("REPORT_DATE_NAME"),
                "revenue": rev,
                "cost_of_revenue": cost,
                "gross_profit": (rev - cost) if (rev is not None and cost is not None) else None,
                "rd_expense": finite_float(r.get("RESEARCH_EXPENSE")),
                "sales_expense": finite_float(r.get("SALE_EXPENSE")),
                "admin_expense": finite_float(r.get("MANAGE_EXPENSE")),
                "operate_tax": finite_float(r.get("OPERATE_TAX_ADD")),
                "finance_expense": finite_float(r.get("FINANCE_EXPENSE")),
                "operating_income": finite_float(r.get("OPERATE_PROFIT")),
                "tax": finite_float(r.get("INCOME_TAX")),
                "net_income": first_finite(r.get("NETPROFIT"), r.get("PARENT_NETPROFIT")),
            }
        )

    raw_rows.sort(key=lambda r: r["date"], reverse=True)
    if not raw_rows:
        raise ValueError(f"东方财富未返回 {symbol} 的有效利润表数据")

    latest_seg_date = next(iter(seg_by_date), None)
    paired = pair_yoy_periods(raw_rows)[:periods]
    built: list[dict[str, Any]] = []
    for idx, (cur, prev) in enumerate(paired):
        matched_segs, seg_note, exact = _match_a_share_period_segments(
            cur["date"], cur.get("revenue"), freq, seg_by_date
        )
        if not matched_segs and idx == 0 and latest_seg_date:
            _, latest_label, latest_items = seg_by_date[latest_seg_date]
            matched_segs = _compress_segments(latest_items)
            seg_note = f"{latest_label}（报告期累计 {latest_seg_date}，仅供参考）"
            exact = False
        built.append(
            build_income_flow_period(
                cur,
                prev,
                freq=freq,
                segments=matched_segs or None,
                segments_note=seg_note,
                segments_exact=exact,
            )
        )

    warnings: list[str] = []
    if seg_failed:
        # Non-empty warnings prevents `_cache.cached()` from caching a segment-fetch failure for 24h.
        warnings.append("主营构成数据暂不可用，仅展示利润表主干")

    return json_safe(
        {
            "symbol": symbol,
            "freq": freq,
            "currency": "CNY",
            "source": "东方财富",
            "warnings": warnings,
            "periods": built,
        }
    )


def _devalue(arr: list[Any], idx: Any = 0) -> Any:
    """Decode SvelteKit `devalue` compact indexed JSON payload."""
    if isinstance(idx, int):
        if idx < 0 or idx >= len(arr):
            return None
        val = arr[idx]
    else:
        return idx
    if isinstance(val, list):
        return [_devalue(arr, x) for x in val]
    if isinstance(val, dict):
        return {k: _devalue(arr, v) for k, v in val.items()}
    return val


def _slugify_nav(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _clean_us_segment_name(name: str) -> str:
    cleaned = re.sub(r"\s+Revenue$", "", name.strip(), flags=re.IGNORECASE)
    return cleaned or name.strip()


def _fetch_stockanalysis_metric(
    ticker: str, slug: str, *, timeout: float = _SEG_HTTP_TIMEOUT_S
) -> dict[str, Any] | None:
    if timeout <= 0.3:
        return None
    try:
        resp = http_get(
            f"https://stockanalysis.com/stocks/{ticker.lower()}/metrics/{slug}/__data.json",
            headers=_HEADERS,
            timeout=timeout,
        )
        if not resp.ok:
            return None
        body = resp.json()
        if not isinstance(body, dict):
            return None
        nodes = body.get("nodes") or []
        if not nodes or nodes[-1].get("type") != "data":
            return None
        decoded = _devalue(nodes[-1]["data"])
        if isinstance(decoded, dict) and isinstance(decoded.get("data"), dict):
            return decoded["data"]
    except Exception:
        return None
    return None


def _extract_sa_trailing(metric: Any) -> list[dict[str, Any]]:
    if not isinstance(metric, dict):
        return []
    inner = metric.get("data")
    if not isinstance(inner, dict):
        return []
    trailing = inner.get("trailing")
    return trailing if isinstance(trailing, list) else []


def _extract_sa_period_items(series_list: list[Any], target_iso: str) -> list[dict[str, Any]]:
    """Extract segment values matching `target_iso` (+/- 15 days for 52/53-week fiscal calendars)."""
    try:
        target_dt = date.fromisoformat(target_iso[:10])
    except ValueError:
        return []
    items: list[dict[str, Any]] = []
    for series in series_list:
        if not isinstance(series, dict):
            continue
        raw_name = str(series.get("name") or "").strip()
        vals = series.get("values")
        if not raw_name or not isinstance(vals, list) or not vals:
            continue
        best_pt: dict[str, Any] | None = None
        best_diff = 16
        for pt in vals:
            if not isinstance(pt, dict):
                continue
            px_date = str(pt.get("x") or "")[:10]
            try:
                dt = date.fromisoformat(px_date)
            except ValueError:
                continue
            diff = abs((target_dt - dt).days)
            if diff < best_diff:
                best_diff = diff
                best_pt = pt
        if best_pt is None:
            continue
        amt = finite_float(best_pt.get("y"))
        if amt is None or amt <= 0:
            continue
        growth = finite_float(best_pt.get("growth"))
        items.append(
            {
                "name": _clean_us_segment_name(raw_name),
                "amount": amt,
                "pct": None,
                "yoy": round(growth, 2) if growth is not None else None,
            }
        )
    return items


def _fetch_us_annual_segments(
    symbol: str, periods: list[dict[str, Any]], *, deadline: float | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Best-effort annual revenue segment breakdown (plus optional sub-segments) for US stocks."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,9}", symbol):
        return {}

    def rem_timeout() -> float:
        if deadline is None:
            return _SEG_HTTP_TIMEOUT_S
        return min(_SEG_HTTP_TIMEOUT_S, deadline - time.monotonic())

    if rem_timeout() <= 0.5:
        return {}

    try:
        primary = _fetch_stockanalysis_metric(symbol, "revenue-by-segment", timeout=rem_timeout())
        if not isinstance(primary, dict):
            return {}

        candidates: list[list[dict[str, Any]]] = []
        raw_nav = primary.get("navigationItems")
        nav_items = raw_nav if isinstance(raw_nav, list) else []
        primary_trailing = _extract_sa_trailing(primary)
        if primary_trailing:
            candidates.append(primary_trailing)

        extra_slugs: list[str] = []
        breakdown_slugs: list[tuple[str, str]] = []
        for nav in nav_items:
            if not isinstance(nav, str):
                continue
            low = nav.lower()
            slug = _slugify_nav(nav)
            if slug in ("revenue-by-market-platform", "revenue-by-product", "revenue-by-category"):
                extra_slugs.append(slug)
            elif low.endswith(" revenue breakdown"):
                parent_hint = nav[: -len(" revenue breakdown")].strip().lower()
                breakdown_slugs.append((parent_hint, slug))

        parallel_jobs: list[tuple[str, str, str]] = []
        for slug in extra_slugs[:1]:
            parallel_jobs.append(("extra", "", slug))
        for parent_hint, slug in breakdown_slugs[:2]:
            parallel_jobs.append(("sub", parent_hint, slug))

        sub_breakdowns: list[tuple[str, list[dict[str, Any]]]] = []
        if parallel_jobs and rem_timeout() > 0.5:
            with ThreadPoolExecutor(max_workers=len(parallel_jobs)) as pool:
                futs = [
                    (kind, hint, pool.submit(_fetch_stockanalysis_metric, symbol, slug, timeout=rem_timeout()))
                    for kind, hint, slug in parallel_jobs
                ]
                for kind, hint, fut in futs:
                    trailing = _extract_sa_trailing(fut.result())
                    if not trailing:
                        continue
                    if kind == "extra":
                        candidates.append(trailing)
                    else:
                        sub_breakdowns.append((hint, trailing))

        result: dict[str, list[dict[str, Any]]] = {}
        for row in periods:
            rdate = str(row.get("date") or "")[:10]
            rev = finite_float(row.get("revenue"))
            if not rdate or rev is None or rev <= 0:
                continue
            best_items: list[dict[str, Any]] = []
            best_score = (-1, -1.0)
            for series_list in candidates:
                items = _extract_sa_period_items(series_list, rdate)
                if len(items) < 2:
                    continue
                total = sum(x["amount"] for x in items)
                ratio = total / rev
                if not (0.80 <= ratio <= 1.15):
                    continue
                score = (min(len(items), 7), -abs(1.0 - ratio))
                if score > best_score:
                    best_score = score
                    best_items = items
            if not best_items:
                continue

            for seg in best_items:
                seg_low = seg["name"].lower()
                for parent_hint, sub_series in sub_breakdowns:
                    if parent_hint == seg_low or parent_hint in seg_low:
                        sub_items = _extract_sa_period_items(sub_series, rdate)
                        sub_total = sum(x["amount"] for x in sub_items)
                        if len(sub_items) >= 2 and 0.85 * seg["amount"] <= sub_total <= 1.15 * seg["amount"]:
                            seg["children"] = _compress_segments(sub_items, max_items=4)
                            break

            result[rdate] = _compress_segments(best_items, max_items=7)
        return result
    except Exception:
        # Optional StockAnalysis breakdown must never fail a valid Yahoo Finance statement.
        return {}


def _fetch_yf_income_flow(symbol: str, *, freq: str, periods: int) -> dict[str, Any]:
    import yfinance as yf
    from _stock_financials import _quiet_yfinance, _yf_financial_symbol, _yf_info

    deadline = time.monotonic() + _US_TOTAL_BUDGET_S
    yf_sym = _yf_financial_symbol(symbol)
    try:
        with _quiet_yfinance(), socket_timeout(8):
            ticker = yf.Ticker(yf_sym)
            stmt = ticker.income_stmt if freq == "annual" else ticker.quarterly_income_stmt
            currency = None
            if stmt is not None and not stmt.empty:
                try:
                    info = _yf_info(symbol, ticker)
                    # Strictly use financialCurrency; never substitute trading currency (e.g. HKD/USD for CNY reporters).
                    currency = info.get("financialCurrency") or None
                except Exception:
                    currency = None
    except Exception:
        # Mask all yfinance/JSONDecodeError/HTTP parser exceptions so raw upstream text never leaks to stdout.
        raise ValueError(f"Yahoo Finance 利润表接口暂不可用 ({symbol})") from None

    if stmt is None or stmt.empty:
        raise ValueError(f"Yahoo Finance 未返回 {symbol} 的利润表数据")

    def pick(col: Any, *labels: str) -> float | None:
        for name in labels:
            if name in stmt.index:
                val = finite_float(stmt.loc[name, col])
                if val is not None:
                    return val
        return None

    raw_rows: list[dict[str, Any]] = []
    for col in sorted(stmt.columns, key=lambda c: str(c)[:10], reverse=True):
        raw_date = str(col)[:10]
        rev = pick(col, "Total Revenue", "Operating Revenue")
        cost = pick(col, "Cost Of Revenue", "Reconciled Cost Of Revenue")
        gross = pick(col, "Gross Profit")
        if rev is None and cost is not None and gross is not None:
            rev = cost + gross
        net_inc = pick(
            col,
            "Net Income",
            "Net Income Common Stockholders",
            "Net Income Including Noncontrolling Interests",
        )
        # Skip trailing all-NaN / auxiliary-only stub columns returned by Yahoo Finance
        if rev is None and net_inc is None:
            continue
        raw_rows.append(
            {
                "date": raw_date,
                "revenue": rev,
                "cost_of_revenue": cost,
                "gross_profit": gross,
                "rd_expense": pick(col, "Research And Development"),
                "sga_expense": pick(
                    col,
                    "Selling General And Administration",
                    "General And Administrative Expense",
                ),
                "operating_expense": pick(col, "Operating Expense"),
                "operating_income": pick(col, "Operating Income", "Total Operating Income As Reported"),
                "interest": pick(col, "Interest Expense", "Interest Expense Non Operating"),
                "tax": pick(col, "Tax Provision"),
                "net_income": net_inc,
            }
        )

    if not raw_rows:
        raise ValueError(f"Yahoo Finance 未返回 {symbol} 的有效利润表数据")

    paired = pair_yoy_periods(raw_rows)[:periods]
    # StockAnalysis US segment breakdowns are USD-denominated; only attach when statement currency is USD.
    us_segments = (
        _fetch_us_annual_segments(symbol, [cur for cur, _ in paired], deadline=deadline)
        if freq == "annual" and currency == "USD"
        else {}
    )

    built: list[dict[str, Any]] = []
    for cur, prev in paired:
        segs = us_segments.get(cur["date"])
        built.append(
            build_income_flow_period(
                cur,
                prev,
                freq=freq,
                segments=segs or None,
                segments_note="业务分部（StockAnalysis / 财报披露）" if segs else None,
                segments_exact=bool(segs),
            )
        )

    warnings: list[str] = []
    if not currency:
        warnings.append("未能识别财务报告币种，金额按原始财报币种展示")

    return json_safe(
        {
            "symbol": symbol,
            "freq": freq,
            "currency": currency,
            "source": "yfinance",
            "warnings": warnings,
            "periods": built,
        }
    )


def get_income_flow(symbol: str, *, freq: str = "quarterly", periods: int = 6) -> dict[str, Any]:
    """Fetch and normalize income statement flows for Sankey rendering."""
    raw_sym = str(symbol or "").strip()
    if not raw_sym:
        raise ValueError("缺少股票代码")
    if _A_INDEX_RE.fullmatch(raw_sym) or raw_sym.startswith("^"):
        raise ValueError("指数不支持个股利润表拆解")
    if normalize_stock_code(raw_sym)["is_etf"]:
        raise ValueError("ETF/基金不支持个股利润表拆解")

    canonical = _canonical_symbol(raw_sym)
    clean_freq = "annual" if freq == "annual" else "quarterly"
    clean_periods = max(1, min(int(periods), 8))
    cache_key = f"income-flow:v3:{canonical}:{clean_freq}:{clean_periods}"

    def fetch() -> dict[str, Any]:
        if detect_market(raw_sym) == "A":
            return _fetch_a_share_income_flow(canonical, freq=clean_freq, periods=clean_periods)
        return _fetch_yf_income_flow(canonical, freq=clean_freq, periods=clean_periods)

    return cached(cache_key, DAY, fetch)
