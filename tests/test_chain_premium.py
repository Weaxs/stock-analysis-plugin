import pytest

from tests.test_stateless_analysis import check_extension, invoke


def test_chain_keeps_evidence_and_separates_customer_from_cost_shock(stateless_fixtures):
    supplier = dict(
        direction="upstream",
        party="Copper mill",
        source="Annual report p.31",
        evidence="copper purchase",
        amount=200,
        shock=0.2,
        pass_through=0.25,
    )
    buyer = dict(direction="downstream", party="Buyer", source="Annual report p.20", evidence="sales", amount=150)
    data = dict(symbol="ABC", period="2025", currency="CNY", revenue=1000, cost=500, links=[supplier, buyer])
    code, result = invoke("disclosure", {"supply_chain": data})
    assert code == 0
    check_extension(stateless_fixtures, "analyze_disclosure_changes", "supply_chain", data, result)
    up, down = result["supply_chain"]["links"]
    assert up["exposure"] == 0.4 and up["gross_profit_change"] == -30 and up["price_recovery"] == 10
    assert down["exposure"] == 0.15 and down["source"] == buyer["source"] and "gross_profit_change" not in down
    for invalid in [dict(pass_through=2), dict(source=""), dict(amount=501), dict(direction="downstream")]:
        data["links"] = [{**supplier, **invalid}]
        code, result = invoke("disclosure", {"supply_chain": data})
        assert code and result["error"]


def test_cross_listing_uses_only_available_quotes_and_effective_ratio(stateless_fixtures):
    data = dict(
        symbol="ADR",
        reference="LOCAL",
        currency="USD",
        reference_currency="HKD",
        source="exchange closes, bank FX, depositary notices",
        max_age_hours=18,
        prices=[
            dict(at="2025-03-04T16:00:00-05:00", price=20, ratio=2),
            dict(at="2025-03-03T21:00:00Z", price=12, ratio=1),
        ],
        reference_prices=[
            dict(at="2025-03-03T16:00:00+08:00", price=80),
            dict(at="2025-03-04T16:00:00+08:00", price=80),
        ],
        fx=[
            dict(at="2025-03-03T20:00:00Z", rate=0.125),
            dict(at="2025-03-04T20:00:00Z", rate=0.125),
            dict(at="2025-03-04T22:00:00Z", rate=0.2),
        ],
    )
    code, result = invoke("peers", {"listing_premium": data})
    assert code == 0
    check_extension(stateless_fixtures, "compare_stocks", "listing_premium", data, result)
    r = result["listing_premium"]
    assert [p["premium"] for p in r["history"]] == pytest.approx([0.2, 0])
    assert r["percentile"] == 50 and r["current"] == 0 and r["median"] == pytest.approx(0.1)
    data["reference_prices"].pop()
    code, result = invoke("peers", {"listing_premium": data})
    r = result["listing_premium"]
    assert code == 0 and r["current"] is None and r["percentile"] is None and len(r["excluded"]) == 1
    for bad in [dict(ratio=0), dict(at="2025-03-04"), dict(at="2025-03-03T16:00:00-05:00")]:
        code, result = invoke(
            "peers", {"listing_premium": {**data, "prices": [{**data["prices"][0], **bad}, data["prices"][1]]}}
        )
        assert code and result["error"]


def test_premium_percentile_counts_identical_ratios_as_ties():
    times = ["2026-01-05T08:00:00Z", "2026-01-06T08:00:00Z"]
    data = dict(
        symbol="ADR",
        reference="LOCAL",
        currency="USD",
        reference_currency="HKD",
        source="fixture",
        max_age_hours=0,
        prices=[dict(at=t, price=p, ratio=1) for t, p in zip(times, [1.1, 3.3])],
        reference_prices=[dict(at=t, price=p) for t, p in zip(times, [8, 24])],
        fx=[dict(at=t, rate=0.125) for t in times],
    )
    code, result = invoke("peers", {"listing_premium": data})
    assert code == 0
    assert result["listing_premium"]["percentile"] == 100
