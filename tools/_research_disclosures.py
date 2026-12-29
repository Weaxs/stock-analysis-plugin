"""Stateless research: disclosures."""

from difflib import SequenceMatcher

from _research_inputs import integer, iso_day, number, positive, rows, text
from _research_valuation import financial_quality, metric_map, supply_chain


def disclosure(p):
    extra = {}
    if "supply_chain" in p:
        extra["supply_chain"] = supply_chain(p["supply_chain"])
    if "shareholder_return" in p:
        from _research_cashflows import shareholder_return

        extra["shareholder_return"] = shareholder_return(p["shareholder_return"], number, positive, text)
    if "liquidity" in p:
        from _research_cashflows import liquidity

        extra["liquidity"] = liquidity(p["liquidity"], number, integer, text, rows, iso_day)
    if extra and p.keys() == extra.keys():
        return extra
    return {**compare_disclosures(p), **extra}


def compare_disclosures(p):
    current, previous = p["current"], p["previous"]
    for document in (current, previous):
        text(document["source"], "source")
        body = text(document["text"], "text")
        if len(body) > 200000:
            raise ValueError("document exceeds 200000 characters")
    old, new = previous["text"].splitlines(), current["text"].splitlines()
    changes = []
    limit = integer(p.get("max_changes", 30), "max_changes", 1, 100)
    for tag, i, j, a, b in SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            continue
        item = {"type": tag}
        for key, document, lines, start, end in (("previous", previous, old, i, j), ("current", current, new, a, b)):
            excerpt = "\n".join(lines[start:end])
            item[key] = {
                "source": document["source"],
                "lines": [start + 1, end] if end > start else None,
                "text": excerpt[:2000],
                "truncated": len(excerpt) > 2000,
            }
        changes.append(item)
    before, after = metric_map(previous), metric_map(current)
    metric_changes = {}
    for name in sorted(before.keys() | after.keys()):
        x, y = before.get(name), after.get(name)
        comparable = bool(
            x
            and y
            and x["value"] is not None
            and y["value"] is not None
            and x["unit"] == y["unit"]
            and x["basis"] == y["basis"]
        )
        metric_changes[name] = {
            "previous": x,
            "current": y,
            "comparable": comparable,
            "delta": y["value"] - x["value"] if comparable else None,
            "growth_pct": (y["value"] / x["value"] - 1) * 100 if comparable and x["value"] > 0 else None,
        }
    quality = p.get("financial_quality", False)
    if not isinstance(quality, bool):
        raise ValueError("financial_quality must be boolean")
    if quality and text(previous["period"], "period") == text(current["period"], "period"):
        raise ValueError("financial quality requires distinct periods")
    industry = p.get("industry")
    multi_period_result = None
    if p.get("periods") is not None:
        from _research_valuation_quality import evaluate_multi_period_anomalies

        multi_period_result = evaluate_multi_period_anomalies(p["periods"], metric_map, text, industry=industry)
    fq_payload = financial_quality(before, after, industry=industry) if quality else None
    if fq_payload is not None and multi_period_result is not None:
        fq_payload["multi_period"] = multi_period_result
    return {
        **({"financial_quality": fq_payload} if fq_payload is not None else {}),
        **(
            {"multi_period_anomalies": multi_period_result}
            if fq_payload is None and multi_period_result is not None
            else {}
        ),
        "text_changes": changes[:limit],
        "total_changes": len(changes),
        "truncated": len(changes) > limit,
        "metric_changes": metric_changes,
        "warnings": [
            "Text changes are evidence, not economic conclusions. Inputs must be verified full text; OCR and PDF extraction are performed by the host. Metric comparability relies on caller-provided accounting basis and units; nonpositive prior values have no ordinary growth rate."
        ],
    }


def snapshot(p):
    if not isinstance(p["previous"], dict) or not isinstance(p["current"], dict):
        raise ValueError("snapshots must be objects")
    changes = []
    missing = object()

    def unavailable(value):
        return value is None or isinstance(value, dict) and "error" in value

    def compare(old, new, path):
        if old is missing:
            status = "added"
        elif new is missing:
            status = "removed"
        elif unavailable(new) and not unavailable(old):
            status = "unavailable"
        elif unavailable(old) and not unavailable(new):
            status = "recovered"
        elif isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() | new.keys()):
                escaped = key.replace("~", "~0").replace("/", "~1")
                compare(old.get(key, missing), new.get(key, missing), f"{path}/{escaped}")
            return
        elif type(old) is type(new) and old == new:
            return
        else:
            status = "changed"
        changes.append(
            {
                "path": path,
                "status": status,
                "previous": None if old is missing else old,
                "current": None if new is missing else new,
            }
        )

    compare(p["previous"], p["current"], "")
    rules = p.get("rules")
    if rules is not None and not isinstance(rules, list):
        raise ValueError("rules must be a list of rule objects")
    from _snapshot_digest import build_snapshot_digest

    digest_bundle = build_snapshot_digest(p["previous"], p["current"], changes, rules=rules)
    return {
        "changes": changes,
        "prioritized_changes": digest_bundle["prioritized_changes"],
        "digest": digest_bundle["digest"],
        "data_quality": digest_bundle["data_quality"],
        "warnings": [
            "Lists are compared as whole values; align symbols and normalize units/timestamps before comparing. Removed keys describe input structure, not confirmed business events."
        ],
    }
