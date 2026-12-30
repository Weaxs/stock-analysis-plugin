"""Capital flows and main versus retail participation."""

import _stock_providers as providers
from _stock_codes import _cn_code, detect_market, is_index_symbol
from _subproc import error_message

# 资金流口径：主力 = 超大单 + 大单；散户 = 中单 + 小单。
# 恒等关系：任一交易日 主力净额 + 中单净额 + 小单净额 ≡ 0，所以散户净额恒为主力净额的相反数。
# 「主力/散户背离」因此不是独立信号，只用于识别对手盘（谁在接筹）；真正有信息量的是
# ①主力 vs 价格（价跌主力买=吸筹、价涨主力卖=派发）②5 日 vs 20 日主力方向分歧。

_FLOW_COLS = [
    "main_net_inflow",
    "main_pct",
    "super_large_net",
    "large_net",
    "medium_net",
    "small_net",
    "close",
    "change_pct",
]


def _flow_numeric(df):
    import pandas as pd

    for c in _FLOW_COLS:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _flow_frame(rows):
    """Normalise capital-flow rows into a numeric DataFrame; keeps columns on empty input."""
    import pandas as pd

    if isinstance(rows, pd.DataFrame):
        return _flow_numeric(rows.copy())
    return _flow_numeric(pd.DataFrame(rows))


def _capital_flow_efinance(symbol: str) -> list:
    """Fallback: fetch daily individual stock capital flow via efinance.

    Uses `get_history_bill` (daily) rather than `get_today_bill` (intraday minutes):
    the minute series cannot answer 5/10/20 trading-day windows, so `summary` had no
    usable fallback when eastmoney was unavailable.
    """
    import efinance as ef

    code = _cn_code(symbol)
    bare = code[2:] if code[:2] in ("sh", "sz", "bj") else code
    df = ef.stock.get_history_bill(bare)
    if df is None or df.empty:
        raise ValueError("efinance capital flow returned empty")
    df = df.rename(
        columns={
            "日期": "date",
            "主力净流入": "main_net_inflow",
            "主力净流入占比": "main_pct",
            "超大单净流入": "super_large_net",
            "大单净流入": "large_net",
            "中单净流入": "medium_net",
            "小单净流入": "small_net",
            "收盘价": "close",
            "涨跌幅": "change_pct",
        }
    )
    df = df[[c for c in ["date"] + _FLOW_COLS if c in df.columns]]
    df = _flow_numeric(df)
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _capital_flow_divergence(df_all, nets, retail_net_20d=None):
    """Main-force vs retail counterparty structure and price divergence."""
    import pandas as pd

    block = {
        "main_minus_retail_identity": "主力(超大单+大单)+中单+小单 ≡ 0；散户净额恒为主力净额的相反数",
        "main_vs_retail_note": "不是独立信号，只表示对手盘规模与筹码转移方向",
    }
    if 20 in nets:
        m20 = nets[20]
        block["main_vs_retail_20d"] = providers._clean_row(
            {
                "main_net_20d": providers._sanitize(m20),
                "retail_net_20d": retail_net_20d,
                "transfer_scale_20d": providers._sanitize(abs(m20)),
                "direction": ("主力流出/散户接盘" if m20 < 0 else ("主力流入/散户让筹" if m20 > 0 else "持平")),
            }
        )
    if 5 in nets and 20 in nets:
        n5, n20 = nets[5], nets[20]
        if n5 > 0 and n20 > 0:
            block["short_vs_long"] = "aligned_inflow"
        elif n5 < 0 and n20 < 0:
            block["short_vs_long"] = "aligned_outflow"
        elif n5 > 0 > n20:
            block["short_vs_long"] = "short_inflow_in_long_outflow"
        elif n5 < 0 < n20:
            block["short_vs_long"] = "short_outflow_in_long_inflow"
        else:
            block["short_vs_long"] = "flat"

    chg = None
    if "close" in df_all.columns:
        # 21 closes give the 20-session change. A gap anywhere voids the window instead of
        # letting dropna() shift the endpoint and silently report a shorter interval.
        closes = pd.to_numeric(df_all["close"].tail(21), errors="coerce")
        if len(closes) == 21 and not closes.isna().any() and closes.iloc[0] > 0:
            chg = float(closes.iloc[-1] / closes.iloc[0] - 1) * 100
    elif "change_pct" in df_all.columns:
        # Daily percentages are not additive: compound the last 20 sessions.
        pcts = pd.to_numeric(df_all["change_pct"].tail(20), errors="coerce")
        if len(pcts) == 20 and not pcts.isna().any():
            growth = float((1.0 + pcts / 100.0).prod())
            if growth > 0:
                chg = (growth - 1.0) * 100
    block["price_chg_20d"] = chg
    if chg is None or 20 not in nets:
        block["main_vs_price"] = None
    elif nets[20] < 0 < chg:
        block["main_vs_price"] = "价涨主力卖（派发）"
    elif nets[20] > 0 > chg:
        block["main_vs_price"] = "价跌主力买（吸筹）"
    else:
        block["main_vs_price"] = "同向"
    return block


def _capital_flow_score(df_all, summary):
    """0-100 fund-flow score from 5/10/20-day main-force net ratios.

    raw    = 0.5*mean(main_pct,5d) + 0.3*mean(main_pct,10d) + 0.2*mean(main_pct,20d)
    base   = 50 + 5*raw
    adjust = short/long direction split -5; price up while main sells -5; price down while main buys +5
    score  = clip(base + adjust, 0, 100)

    All three windows must be complete; partial samples return `insufficient_sample`
    instead of re-normalising weights over the windows that happen to be present.
    Heuristic ranking aid, not a validated model.
    """
    import pandas as pd

    res = {
        "fund_flow_score": None,
        "fund_flow_score_label": "insufficient_sample",
        "fund_flow_basis": "主力=超大单+大单；散户=中单+小单（东财口径，日度）；评分为启发式排序，不得单独作为买卖依据",
        "fund_flow_validation": "not_validated",
    }
    nets, pcts = {}, {}
    for days in (5, 10, 20):
        net = summary[f"main_net_{days}d"]
        if net is None:
            continue
        nets[days] = net
        tail = df_all.tail(days)
        if "main_pct" in tail.columns:
            pct = pd.to_numeric(tail["main_pct"], errors="coerce")
            if pct.isna().any():
                continue
            pcts[days] = float(pct.mean())

    for days in (5, 10, 20):
        res[f"main_pct_mean_{days}d"] = providers._sanitize(pcts.get(days))

    res["divergence"] = _capital_flow_divergence(df_all, nets, summary["retail_net_20d"])

    if len(pcts) != 3:
        res["fund_flow_score_label"] = "insufficient_sample"
        return res

    raw = 0.5 * pcts[5] + 0.3 * pcts[10] + 0.2 * pcts[20]
    base = 50 + 5 * raw
    adjust, reasons = 0, []
    if nets[5] * nets[20] < 0:
        adjust -= 5
        reasons.append("5日与20日主力方向分歧 -5")
    price_chg = res["divergence"].get("price_chg_20d")
    if price_chg is not None and nets[20] < 0 < price_chg:
        adjust -= 5
        reasons.append("价涨主力卖（派发）-5")
    elif price_chg is not None and nets[20] > 0 > price_chg:
        adjust += 5
        reasons.append("价跌主力买（吸筹）+5")

    score = int(max(0, min(100, round(base + adjust))))
    res["fund_flow_score"] = score
    res["fund_flow_score_label"] = (
        "强势"
        if score >= 70
        else "偏强"
        if score >= 55
        else "中性"
        if score >= 45
        else "偏弱"
        if score >= 30
        else "弱势"
    )
    res["fund_flow_score_components"] = providers._clean_row(
        {
            "raw": round(raw, 3),
            "base": round(base, 2),
            "adjust": adjust,
            "reasons": reasons,
            "weights": "0.5*5日 + 0.3*10日 + 0.2*20日（主力净占比均值）",
        }
    )
    return res


def _capital_flow_summary(df_all, symbol: str, source: str = "eastmoney"):
    """Main/retail 5/10/20-day nets + divergence structure + fund-flow score."""
    import pandas as pd

    if df_all.empty or "main_net_inflow" not in df_all or df_all["main_net_inflow"].isna().all():
        raise ValueError(f"{source} returned no usable main capital flow")
    summary = {"symbol": symbol, "flow_source": source}
    field_map = [
        ("main_net_inflow", "main_net"),
        ("super_large_net", "super_large_net"),
        ("large_net", "large_net"),
        ("medium_net", "medium_net"),
        ("small_net", "small_net"),
    ]
    for days, label in [(5, "5d"), (10, "10d"), (20, "20d")]:
        tail = df_all.tail(days)
        complete = len(tail) >= days
        for col, key in field_map:
            # Keys are always emitted (missing column -> null) so callers never need
            # to branch on frame shape; min_count voids any window containing a NaN.
            series = tail[col] if col in df_all.columns else pd.Series(dtype="float64")
            summary[f"{key}_{label}"] = (
                providers._sanitize(pd.to_numeric(series, errors="coerce").sum(min_count=days)) if complete else None
            )
        medium, small = summary.get(f"medium_net_{label}"), summary.get(f"small_net_{label}")
        summary[f"retail_net_{label}"] = medium + small if (medium is not None and small is not None) else None

    recent = df_all["main_net_inflow"].tail(5)
    if len(recent) >= 3 and recent.notna().all():
        pos_count = (recent > 0).sum()
        summary["trend"] = "inflow" if pos_count >= 4 else "outflow" if pos_count <= 1 else "mixed"

    summary.update(_capital_flow_score(df_all, summary))
    # Keep the sign of sub-0.005% moves through both divergence and scoring.
    divergence = summary["divergence"]
    if divergence["price_chg_20d"] is not None:
        divergence["price_chg_20d"] = round(divergence["price_chg_20d"], 2)
    return summary


def _sector_flow_em() -> list:
    """Eastmoney sector fund-flow ranking via akshare (今日 行业资金流)."""
    import akshare as ak

    fetch = getattr(ak, "stock_fund_flow_sector_rank_em", None) or getattr(ak, "stock_sector_fund_flow_rank", None)
    if fetch is None:
        raise ValueError("akshare eastmoney sector fund flow endpoint unavailable")
    df = providers._akshare_retry(fetch)
    if df is None or df.empty:
        raise ValueError("eastmoney sector fund flow returned empty")
    col_map = {
        "名称": "name",
        "今日涨跌幅": "change_pct",
        "今日主力净流入-净额": "main_net_inflow",
        "今日主力净流入-净占比": "main_pct",
        "今日超大单净流入-净额": "super_large_net",
        "今日大单净流入-净额": "large_net",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    return [providers._clean_row(r) for r in df[keep].head(20).to_dict("records")]


def _sector_flow_industry() -> list:
    """Industry fund flow (即时) as the eastmoney fallback.

    Backed by akshare's industry fund-flow endpoint: `stock_fund_flow_industry`
    (sina) on older releases, renamed to `stock_fund_flow_industry_ths`
    (同花顺) from ~1.20.54. Both return identical columns (行业/行业-涨跌幅/净额).

    The 净额 here is the TOTAL net inflow (流入资金-流出资金, in 亿元), not
    eastmoney's 主力净流入 (main-force only, in 元). To avoid presenting a
    semantically different number under the same key, these rows use a distinct
    `net_inflow` key (converted to 元) and leave `main_net_inflow` /
    `main_pct` / `super_large_net` / `large_net` absent rather than fabricated."""
    import akshare as ak
    import pandas as pd

    fetch = getattr(ak, "stock_fund_flow_industry", None) or getattr(ak, "stock_fund_flow_industry_ths", None)
    if fetch is None:
        raise ValueError("akshare industry fund flow endpoint unavailable")
    df = providers._akshare_retry(fetch, symbol="即时")
    if df is None or df.empty:
        raise ValueError("industry fund flow returned empty")
    col_map = {
        "行业": "name",
        "行业-涨跌幅": "change_pct",
        "净额": "net_inflow",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    df = df[keep]
    for c in ("change_pct", "net_inflow"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "net_inflow" in df.columns:
        df["net_inflow"] = df["net_inflow"] * 1e8  # 亿元 -> 元, matching eastmoney's unit
        df = df.sort_values("net_inflow", ascending=False)
    return [providers._clean_row(r) for r in df.head(20).to_dict("records")]


def cmd_capital_flow(args):
    mode = getattr(args, "mode", "detail")

    if mode == "sector_flow":
        sources = [
            providers._sourced("eastmoney", _sector_flow_em),
            providers._sourced("industry_flow", _sector_flow_industry),
        ]
        try:
            return providers._failover(sources, label="sector_flow")
        except Exception as e:
            return {"error": error_message(e)}

    if detect_market(args.symbol) != "A" or is_index_symbol(args.symbol):
        return {"error": "capital_flow only available for A-shares"}
    try:
        import akshare as ak

        # Exchange via the shared prefix helper: bare 9/5-prefix SH codes, BSE
        # (43/81-83/87/88/92) and explicitly-prefixed input (sh600519) all resolve;
        # akshare wants the bare 6-digit stock plus market ∈ {sh, sz, bj}.
        code = _cn_code(args.symbol)
        market, stock = code[:2], code[2:]
        # Positional: the 1.20.45 rename also renamed `stock=` to `symbol=`.
        flow = getattr(ak, "stock_fund_flow_individual_hist_em", None) or ak.stock_individual_fund_flow
        df = providers._akshare_retry(flow, stock, market)
        col_map = {
            "日期": "date",
            "主力净流入-净额": "main_net_inflow",
            "主力净流入-净占比": "main_pct",
            "超大单净流入-净额": "super_large_net",
            "大单净流入-净额": "large_net",
            "中单净流入-净额": "medium_net",
            "小单净流入-净额": "small_net",
            "收盘价": "close",
            "涨跌幅": "change_pct",
        }
        df = df.rename(columns=col_map)
        keep = [c for c in col_map.values() if c in df.columns]

        if mode == "summary":
            df_all = _flow_frame(df[keep])
            return providers._clean_row(_capital_flow_summary(df_all, args.symbol, source="eastmoney"))

        df = df[keep].tail(10)
        return [providers._clean_row(r) for r in df.to_dict("records")]
    except Exception:
        try:
            rows = _capital_flow_efinance(args.symbol)
            if mode == "summary":
                return providers._clean_row(_capital_flow_summary(_flow_frame(rows), args.symbol, source="efinance"))
            return rows[-10:] if len(rows) > 10 else rows
        except Exception as e2:
            return {"error": error_message(e2)}
