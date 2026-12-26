"""Explicit balances and dated flows. No provider calls or account state."""

from datetime import date, timedelta
from decimal import Decimal

from _stock_codes import _canonical_symbol


def shareholder_return(data, number, positive, text):
    # Cancellation reduces issued and treasury together. Only the purchase removes float.
    fields = (
        "opening_issued",
        "opening_treasury",
        "closing_issued",
        "closing_treasury",
        "repurchased",
        "cancelled",
        "incentive_new",
        "incentive_treasury",
        "issued",
        "dividends",
        "buyback_cash",
    )
    v = {k: number(data[k], k, 0) for k in fields}
    opening = positive(v["opening_issued"] - v["opening_treasury"], "opening outstanding")
    closing = positive(v["closing_issued"] - v["closing_treasury"], "closing outstanding")
    eps = number(data["common_income"], "common_income") / positive(data["weighted_shares"], "weighted_shares")
    reported = number(data["reported_eps"], "reported_eps")
    diluted = number(data["diluted_eps"], "diluted_eps") if data.get("diluted_eps") is not None else None
    return {
        "currency": text(data["currency"], "currency"),
        "source": text(data["source"], "source"),
        **v,
        "opening_outstanding": opening,
        "closing_outstanding": closing,
        "outstanding_change": closing - opening,
        "net_dilution": closing / opening - 1,
        "unexplained_issued": v["closing_issued"]
        - v["opening_issued"]
        - v["issued"]
        - v["incentive_new"]
        + v["cancelled"],
        "unexplained_treasury": v["closing_treasury"]
        - v["opening_treasury"]
        - v["repurchased"]
        + v["cancelled"]
        + v["incentive_treasury"],
        "cash_returned": v["dividends"] + v["buyback_cash"],
        "calculated_eps": eps,
        "reported_eps": reported,
        "eps_difference": eps - reported,
        "diluted_eps": diluted,
        "eps_dilution": 1 - diluted / reported if reported > 0 and diluted is not None else None,
    }


def liquidity(data, number, integer, text, rows, iso_day):
    start = iso_day(data["as_of"])
    # Exact decimal balances prevent a rounding residue from creating a first shortfall.
    opening = Decimal(str(number(data["opening_cash"], "opening_cash", 0)))
    delay = timedelta(days=integer(data["delay_days"], "delay_days", 0, 3650))
    cut = Decimal(str(number(data["financing_cut"], "financing_cut", 0, 1)))
    flows = {}
    for row in rows(data["flows"], "flows", maximum=2000):
        day = iso_day(row["date"])
        if day <= start or day in flows:
            raise ValueError("expected distinct future dates")
        flows[day] = tuple(Decimal(str(number(row[k], k, 0))) for k in ("receipts", "due", "financing"))

    def scenario(late, impaired):
        receipts = {}
        for day, (amount, _, _) in flows.items():
            if amount:
                paid = (date.fromisoformat(day) + delay).isoformat() if late else day
                receipts[paid] = amount
        schedule = []
        before_funding = closing = opening
        for day in sorted(flows.keys() | receipts.keys()):
            _, due, funding = flows.get(day, (0, 0, 0))
            funding *= 1 - cut if impaired else 1
            collected = receipts.get(day, 0)
            before_funding += collected - due
            balance = closing + collected + funding - due
            schedule.append(
                {
                    "date": day,
                    "opening": float(closing),
                    "receipts": float(collected),
                    "due": float(due),
                    "financing": float(funding),
                    "without_financing": float(before_funding),
                    "closing": float(balance),
                    "gap": float(max(0, -balance)),
                    "intraday_order_unknown": bool(due and (collected or funding)),
                }
            )
            closing = balance
        return {
            "schedule": schedule,
            "first_gap": next((s["date"] for s in schedule if s["gap"]), None),
            "max_gap": max(s["gap"] for s in schedule),
        }

    return {
        "currency": text(data["currency"], "currency"),
        "source": text(data["source"], "source"),
        "as_of": start,
        "delay_days": delay.days,
        "financing_cut": float(cut),
        "basis": "End of day only. Intraday payment order is unknown.",
        "scenarios": {
            "base": scenario(False, False),
            "receipts_delayed": scenario(True, False),
            "financing_stress": scenario(False, True),
            "combined": scenario(True, True),
        },
    }


def dividend_income(data, number, positive, integer, text, rows, iso_day):
    start = date.fromisoformat(iso_day(data["start_month"] + "-01"))
    currency = text(data["currency"], "currency").upper()
    target = Decimal(str(number(data["monthly_target"], "monthly_target", 0)))
    months = {}
    for i in range(integer(data["months"], "months", 1, 120)):
        year, month = divmod(start.month - 1 + i, 12)
        key = date(start.year + year, month + 1, 1).isoformat()[:7]
        months[key] = {"month": key, "announced_net": 0, "estimated_net": 0, "reinvested": 0, "payments": []}

    seen, holdings, currencies, purchases = set(), {}, {}, {}
    payments = rows(data["payments"], "payments", minimum=0, maximum=2000)
    excluded = 0
    for row in sorted(payments, key=lambda r: iso_day(r["payment_date"])):
        paid = row["payment_date"]
        if paid[:7] not in months:
            excluded += 1
            continue
        symbol = _canonical_symbol(text(row["symbol"], "symbol"))
        base = Decimal(str(positive(row["shares"], "shares")))
        local = text(row["currency"], "currency").upper()
        ex = iso_day(row["ex_date"])
        if currencies.setdefault(symbol, local) != local:
            raise ValueError("inconsistent currency")
        # Pre-window entitlements may predate changes already included in opening shares.
        if ex >= start.isoformat() and holdings.setdefault(symbol, base) != base:
            raise ValueError("inconsistent opening shares")
        status = row["status"]
        if status not in ("announced", "estimated") or ex > paid or (symbol, ex) in seen:
            raise ValueError("invalid or duplicate payment")
        seen.add((symbol, ex))
        month = months[paid[:7]]
        fx = Decimal(str(positive(row["fx"], "fx")))
        if currency == local and fx != 1:
            raise ValueError("same-currency conversion")
        tax = Decimal(str(number(row["tax_rate"], "tax_rate", 0, 1)))
        per_share = Decimal(str(positive(row["per_share"], "per_share")))
        # Even announced payments buy an uncertain quantity at an assumed future price.
        prior = purchases.setdefault(symbol, [])
        projected = base + sum(qty for day, qty in prior if day < ex)
        net_unit = per_share * (1 - tax)
        known = base * net_unit if status == "announced" else 0
        forecast = projected * net_unit - known
        month["announced_net"] += known * fx
        month["estimated_net"] += forecast * fx
        new_shares = 0
        if "reinvest_price" in row:
            price = Decimal(str(positive(row["reinvest_price"], "reinvest_price")))
            new_shares = (known + forecast) / price
            prior.append((paid, new_shares))
            month["reinvested"] += (known + forecast) * fx
        month["payments"].append(
            {
                "symbol": symbol,
                "status": status,
                "source": text(row["source"], "source"),
                "ex_date": ex,
                "payment_date": paid,
                "shares": number(float(projected), "shares"),
                "currency": local,
                "gross_local": number(float(projected * per_share), "gross_local"),
                "tax_rate": number(float(tax), "tax_rate"),
                "fx": number(float(fx), "fx"),
                "announced_net": number(float(known * fx), "announced_net"),
                "estimated_net": number(float(forecast * fx), "estimated_net"),
                "net": number(float((known + forecast) * fx), "net"),
                "reinvested_shares": number(float(new_shares), "reinvested_shares"),
            }
        )
    for month in months.values():
        month["net"] = month["announced_net"] + month["estimated_net"]
        month["cash_available"] = max(0, month["net"] - month["reinvested"])
        month["target_gap"] = max(0, target - month["cash_available"])
        for field in ("announced_net", "estimated_net", "reinvested", "net", "cash_available", "target_gap"):
            month[field] = number(float(month[field]), field)
    return {
        "currency": currency,
        "monthly_target": number(float(target), "monthly_target"),
        "months": list(months.values()),
        "excluded_payments": excluded,
        "basis": "Payment month. Only supplied events. Fractional reinvestment qualifies after payment day.",
    }
