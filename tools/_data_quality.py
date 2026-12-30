"""Unified data quality metadata helpers (Q1).

Standardizes actual data dates (as_of), sources, fallback usage, missing fields,
comparability notes, machine-readable flags, and reader-facing limitations across tools.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


UNSPECIFIED_BASIS = "unspecified_provider_basis"


def price_basis_warnings(bases: dict[str, str], benchmark: tuple[str, str] | None = None) -> list[str]:
    """Disclose differences across series without treating an index as an adjusted stock."""
    series = list(bases.items())
    if benchmark:
        series.append(benchmark)
    if len(series) < 2:
        return []
    values = {basis for _, basis in series}
    if values & {UNSPECIFIED_BASIS, "unknown"}:
        reason = "Price basis cannot be verified"
    elif len(values) > 1:
        reason = "Price bases differ"
    else:
        return []
    details = ", ".join(f"{symbol}={basis}" for symbol, basis in series)
    if benchmark and benchmark[0] != "benchmark":
        details += " (benchmark)"
    return [f"{reason} ({details}). Returns may reflect different dividend or split adjustments."]


def _clean_text(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _unique_texts(values: Iterable[Any] | None) -> list[str]:
    if not values:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        text = _clean_text(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def normalize_as_of(value: Any) -> str | None:
    """Normalize an ISO date or timestamp string to a calendar date (YYYY-MM-DD)."""
    text = _clean_text(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        match = _DATE_PREFIX_RE.match(text)
        if not match:
            return None
        try:
            return date.fromisoformat(match.group(1)).isoformat()
        except ValueError:
            return None


def extract_block_meta(blocks: Iterable[Any]) -> dict[str, Any]:
    """Extract normalized sources, fallback info, and latest as_of from dict or list blocks."""
    sources: list[str] = []
    dates: list[str] = []
    fallback_used = False
    fallback_reasons: list[str] = []

    def inspect(obj: Any) -> None:
        nonlocal fallback_used
        if isinstance(obj, list):
            for row in obj:
                inspect(row)
            return
        if not isinstance(obj, dict) or "error" in obj:
            return
        meta = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}
        src = _clean_text(obj.get("source")) or _clean_text(meta.get("provider"))
        if src:
            sources.append(src)
        if obj.get("fallback_used") or meta.get("fallback_used"):
            fallback_used = True
            reason = _clean_text(obj.get("fallback_reason")) or _clean_text(meta.get("fallback_reason"))
            if reason:
                fallback_reasons.append(reason)
        for key in ("trade_date", "data_as_of", "as_of"):
            norm = normalize_as_of(obj.get(key) or meta.get(key))
            if norm:
                dates.append(norm)
                break

    for block in blocks:
        inspect(block)

    return {
        "as_of": max(dates) if dates else None,
        "source": sources,
        "fallback_used": fallback_used,
        "fallback_reason": "; ".join(_unique_texts(fallback_reasons)) or None,
    }


def _normalize_sources(source: Any) -> str | list[str] | None:
    if isinstance(source, str):
        return _clean_text(source)
    if isinstance(source, Iterable) and not isinstance(source, (bytes, dict)):
        items = _unique_texts(source)
        return None if not items else (items[0] if len(items) == 1 else items)
    return None


def build_data_quality(
    *,
    as_of: str | None = None,
    source: str | Iterable[str] | None = None,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    missing: Iterable[str] | None = None,
    comparability: Iterable[str] | None = None,
    flags: Iterable[str] | None = None,
    limitations: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a standardized data_quality payload compatible with flags/limitations consumers."""
    clean_reason = _clean_text(fallback_reason)
    is_fallback = bool(fallback_used or clean_reason)
    missing_list = _unique_texts(missing)
    comp_list = _unique_texts(comparability)
    lim_list = _unique_texts(limitations)

    derived_flags = list(flags or [])
    if missing_list or lim_list:
        derived_flags.append("partial_data")
    if is_fallback:
        derived_flags.append("fallback_used")
    if comp_list:
        derived_flags.append("comparability_caveat")

    return {
        "as_of": normalize_as_of(as_of),
        "source": _normalize_sources(source),
        "fallback_used": is_fallback,
        "fallback_reason": clean_reason,
        "missing": missing_list,
        "comparability": comp_list,
        "flags": _unique_texts(derived_flags),
        "limitations": lim_list,
    }


def summarize_data_quality(
    items: Iterable[dict[str, Any]],
    *,
    comparability: Iterable[str] | None = None,
    limitations: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Aggregate multiple standardized data_quality payloads into a single summary."""
    dates: list[str] = []
    sources: list[str] = []
    fallback_used = False
    fallback_reasons: list[str] = []
    missing: list[str] = []
    comp: list[str] = list(comparability or [])
    flags: list[str] = []
    lims: list[str] = list(limitations or [])

    for entry in items:
        if not isinstance(entry, dict):
            continue
        as_of = normalize_as_of(entry.get("as_of"))
        if as_of:
            dates.append(as_of)
        for d in entry.get("as_of_range") or []:
            norm = normalize_as_of(d)
            if norm:
                dates.append(norm)
        src = entry.get("source")
        if isinstance(src, str):
            sources.append(src)
        elif isinstance(src, list):
            sources.extend(src)
        if entry.get("fallback_used"):
            fallback_used = True
        reason = _clean_text(entry.get("fallback_reason"))
        if reason:
            fallback_reasons.append(reason)
        missing.extend(entry.get("missing") or [])
        comp.extend(entry.get("comparability") or [])
        flags.extend(entry.get("flags") or [])
        lims.extend(entry.get("limitations") or [])

    unique_dates = sorted(set(dates))
    summary = build_data_quality(
        as_of=unique_dates[-1] if unique_dates else None,
        source=sources,
        fallback_used=fallback_used,
        fallback_reason="; ".join(_unique_texts(fallback_reasons)) or None,
        missing=missing,
        comparability=comp,
        flags=flags,
        limitations=lims,
    )
    if len(unique_dates) > 1:
        summary["as_of_range"] = [unique_dates[0], unique_dates[-1]]
    return summary
