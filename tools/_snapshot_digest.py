"""Prioritized watchlist snapshot digest helpers for compare_analysis_snapshots (Q3)."""

from __future__ import annotations

import math
from typing import Any

from _data_quality import build_data_quality

_THESIS_KEYS = frozenset(
    {
        "thesis",
        "thesis_status",
        "invalidation",
        "invalidated",
        "stance",
        "decision",
        "decision_type",
        "trend",
        "signal",
        "rating",
        "conviction",
        "direction",
        "regime",
    }
)
_RISK_KEYS = frozenset(
    {
        "risk",
        "risk_level",
        "risk_score",
        "veto",
        "veto_buy",
        "anomalies",
        "anomaly_count",
        "alerts",
        "warnings",
        "flags",
        "drawdown",
        "risk_flags",
    }
)
_TRIGGER_KEYS = frozenset({"triggered", "alert_triggered", "condition_met", "buy_signal", "entry_triggered"})
_GAP_KEYS = frozenset({"error", "anomaly_error", "missing", "limitations", "evidence_gap", "evidence_gaps"})
_ALL_FIELD_KEYS = _THESIS_KEYS | _RISK_KEYS | _TRIGGER_KEYS | _GAP_KEYS
_META_ROOTS = frozenset({"meta", "summary", "data_quality", "market_review", "warnings", "items"})

_RULE_OPS = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}
_PRIORITY = {"thesis_change": 1, "risk": 2, "first_triggered": 3, "evidence_gap": 4, "other": 5}
_BUCKET_KEY = {
    "thesis_change": "thesis_changes",
    "risk": "risks",
    "first_triggered": "first_triggered",
    "evidence_gap": "evidence_gaps",
    "other": "other_changes",
}


def is_unavailable(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, dict) and "error" in value)
        or (isinstance(value, str) and value.strip().lower() == "unknown")
    )


def _contains_unavailable(value: Any) -> bool:
    if is_unavailable(value):
        return True
    if isinstance(value, dict):
        return any(_contains_unavailable(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_unavailable(v) for v in value)
    return False


def _escape_seg(seg: str) -> str:
    return seg.replace("~", "~0").replace("/", "~1")


def _pointer_parts(path: str) -> list[str]:
    return (
        [p.replace("~1", "/").replace("~0", "~") for p in path.lstrip("/").split("/")] if path and path != "/" else []
    )


def _parse_rule_field(field: Any) -> list[str]:
    if not isinstance(field, str):
        return []
    if "/" in field:
        return [p.replace("~1", "/").replace("~0", "~") for p in field.strip("/").split("/") if p]
    return [s for s in field.split(".") if s]


def _is_triggered_truthy(value: Any) -> bool:
    return (
        value
        if isinstance(value, bool)
        else (isinstance(value, str) and value.strip().upper() in {"BUY", "STRONG_BUY", "TRIGGERED", "TRUE", "YES"})
    )


def _classify_change(change: dict[str, Any]) -> dict[str, Any]:
    path, status, prev, curr = change["path"], change["status"], change.get("previous"), change.get("current")
    parts = _pointer_parts(path)
    leaf = parts[-1].lower() if parts else ""
    first_lower = parts[0].lower() if parts else ""
    symbol = (
        parts[0] if len(parts) >= 2 and first_lower not in _META_ROOTS and first_lower not in _ALL_FIELD_KEYS else None
    )
    field_parts = [p.lower() for p in (parts[1:] if symbol else parts)] or ([leaf] if leaf else [])

    if (
        status in {"unavailable", "removed"}
        or is_unavailable(curr)
        or (status == "added" and _contains_unavailable(curr))
    ):
        effective = status if status in {"unavailable", "removed"} else "unavailable"
        category, reason = (
            "evidence_gap",
            f"Field '{leaf or path}' is {effective}; do not treat missing data as cleared",
        )
    elif (
        any(p in _GAP_KEYS for p in field_parts)
        and status in {"added", "changed", "recovered"}
        and curr
        not in (
            None,
            "",
            [],
            {},
        )
    ):
        category, reason = "evidence_gap", f"Evidence gap reported at '{leaf}'"
    elif any(p in _TRIGGER_KEYS for p in field_parts) and _is_triggered_truthy(curr):
        if status == "changed" and not is_unavailable(prev) and not _is_triggered_truthy(prev):
            category, reason = (
                "first_triggered",
                f"Condition '{leaf}' triggered for the first time ({prev!r} -> {curr!r})",
            )
        elif status == "changed" and not is_unavailable(prev) and _is_triggered_truthy(prev):
            category, reason = (
                "thesis_change",
                f"Active signal field '{leaf}' changed ({prev!r} -> {curr!r})",
            )
        else:
            category, reason = (
                "evidence_gap",
                f"Condition '{leaf}' is true ({curr!r}) without a valid false baseline ({status})",
            )
    elif any(p in _THESIS_KEYS for p in field_parts) or (
        any(p in _TRIGGER_KEYS for p in field_parts) and _is_triggered_truthy(prev) and not _is_triggered_truthy(curr)
    ):
        category, reason = "thesis_change", f"Thesis or signal field '{leaf}' changed ({prev!r} -> {curr!r})"
    elif any(p in _RISK_KEYS for p in field_parts):
        category, reason = "risk", f"Risk field '{leaf}' changed ({prev!r} -> {curr!r})"
    else:
        category, reason = "other", f"Field '{leaf or path}' {status}"

    return {
        "category": category,
        "priority_rank": _PRIORITY[category],
        "symbol": symbol,
        "path": path,
        "status": status,
        "previous": prev,
        "current": curr,
        "reason": reason,
    }


def _lookup_segments(snapshot: dict[str, Any], symbol: str | None, segs: list[str]) -> Any:
    if not isinstance(snapshot, dict) or "error" in snapshot:
        return snapshot if isinstance(snapshot, dict) and "error" in snapshot else None
    target: Any = snapshot.get(symbol) if symbol is not None else snapshot
    if isinstance(target, dict) and "error" in target:
        return target
    for seg in segs:
        if not isinstance(target, dict) or "error" in target:
            return target if isinstance(target, dict) and "error" in target else None
        if seg not in target:
            return None
        target = target[seg]
    return target


def _evaluate_rule_value(actual: Any, op: str, expected: Any) -> bool | None:
    if is_unavailable(actual):
        return None
    if op in {">", ">=", "<", "<="}:
        if isinstance(actual, bool) or isinstance(expected, bool):
            return None
        if not isinstance(actual, (int, float)) or not isinstance(expected, (int, float)):
            return None
        if not math.isfinite(actual) or not math.isfinite(expected):
            return None
    elif isinstance(actual, bool) != isinstance(expected, bool):
        return op == "!="
    return bool(_RULE_OPS[op](actual, expected))


def _evaluate_rules(
    previous: dict[str, Any], current: dict[str, Any], rules: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise ValueError(f"rules[{idx}] must be an object")
        field, op = rule.get("field"), rule.get("op")
        segs = _parse_rule_field(field)
        if not segs:
            raise ValueError(f"rules[{idx}].field must contain at least one path segment")
        if op not in _RULE_OPS:
            raise ValueError(f"rules[{idx}].op must be one of {sorted(_RULE_OPS)}")
        if "value" not in rule or not isinstance(rule["value"], (str, int, float, bool)):
            raise ValueError(f"rules[{idx}].value must be a string, number, or boolean")
        if (
            isinstance(rule["value"], (int, float))
            and not isinstance(rule["value"], bool)
            and not math.isfinite(rule["value"])
        ):
            raise ValueError(f"rules[{idx}].value must be finite")
        symbol = rule.get("symbol")
        if symbol is not None and (not isinstance(symbol, str) or not symbol.strip()):
            raise ValueError(f"rules[{idx}].symbol must be a non-empty string when provided")

        label = (
            rule["label"].strip()
            if isinstance(rule.get("label"), str) and rule["label"].strip()
            else f"{field} {op} {rule['value']}"
        )
        prev_val = _lookup_segments(previous, symbol, segs)
        curr_val = _lookup_segments(current, symbol, segs)
        prev_met = _evaluate_rule_value(prev_val, op, rule["value"])
        curr_met = _evaluate_rule_value(curr_val, op, rule["value"])
        pointer = "/" + "/".join(_escape_seg(s) for s in ([symbol, *segs] if symbol else segs))

        if curr_met is None:
            cat, st, msg = (
                "evidence_gap",
                "rule_unverifiable",
                f"Rule '{label}' unverifiable: current '{field}' is missing or unavailable",
            )
        elif curr_met is True and prev_met is False:
            cat, st, msg = (
                "first_triggered",
                "first_triggered",
                f"Rule '{label}' met for the first time ({prev_val!r} -> {curr_val!r})",
            )
        elif prev_met is None:
            cat, st = "evidence_gap", "rule_baseline_missing"
            msg = (
                f"Rule '{label}' met ({curr_val!r}) but previous baseline is missing"
                if curr_met is True
                else f"Rule '{label}' not met ({curr_val!r}) and previous baseline is missing"
            )
        else:
            continue

        entries.append(
            {
                "category": cat,
                "priority_rank": _PRIORITY[cat],
                "symbol": symbol,
                "path": pointer,
                "status": st,
                "previous": prev_val,
                "current": curr_val,
                "rule": label,
                "reason": msg,
            }
        )
    return entries


def build_snapshot_digest(
    previous: dict[str, Any],
    current: dict[str, Any],
    changes: list[dict[str, Any]],
    rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Produce prioritized_changes, categorized digest, and unified data_quality."""
    prioritized = [_classify_change(c) for c in changes]
    if rules:
        prioritized.extend(_evaluate_rules(previous, current, rules))
    prioritized.sort(key=lambda item: (item["priority_rank"], item.get("symbol") or "", item["path"]))

    buckets: dict[str, list[dict[str, Any]]] = {k: [] for k in _BUCKET_KEY.values()}
    for item in prioritized:
        buckets[_BUCKET_KEY[item["category"]]].append(item)

    gaps = buckets["evidence_gaps"]
    meta = current.get("meta") if isinstance(current.get("meta"), dict) else {}
    as_of = current.get("as_of") or meta.get("as_of")

    return {
        "prioritized_changes": prioritized,
        "digest": {
            **buckets,
            "counts": {**{k: len(v) for k, v in buckets.items()}, "total": len(prioritized)},
        },
        "data_quality": build_data_quality(
            as_of=as_of if isinstance(as_of, str) else None,
            source="caller_snapshots",
            missing=[i["path"] for i in gaps],
            comparability=[
                "Caller must align symbol keys, units, and trading-day baselines across previous/current snapshots"
            ],
            limitations=[i["reason"] for i in gaps],
        ),
    }
