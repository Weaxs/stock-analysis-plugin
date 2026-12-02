#!/usr/bin/env python3
"""Search intelligence & social sentiment — multi-engine web search + Reddit/X/A-share sentiment aggregation."""

import argparse
import contextlib
import contextvars
import json
import os
import re
import sys
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _subproc import error_message, http_get, http_post, scrub_secrets, utf8_stdio

_SEARCH_STATE = ContextVar("search_budget", default=None)


@contextlib.contextmanager
def _search_budget(seconds):
    parent = _SEARCH_STATE.get()
    state = {
        "deadline": min(_time.monotonic() + seconds, parent["deadline"] if parent else float("inf")),
        "failed": parent["failed"] if parent else {},
        "lock": parent["lock"] if parent else threading.Lock(),
        "engine_locks": parent["engine_locks"] if parent else {},
    }
    token = _SEARCH_STATE.set(state)
    try:
        yield state
    finally:
        _SEARCH_STATE.reset(token)


def _engine_lock(state, name: str) -> threading.Lock:
    """Per-provider lock so concurrent dimensions coordinate admission and failure state per provider."""
    with state["lock"]:
        lock = state["engine_locks"].get(name)
        if lock is None:
            lock = threading.Lock()
            state["engine_locks"][name] = lock
        return lock


def _search_timeout():
    state = _SEARCH_STATE.get()
    remaining = state["deadline"] - _time.monotonic() if state else 15
    if remaining <= 0:
        raise TimeoutError("Search time budget exhausted")
    return min(15, remaining)


class _SearchUnavailable(RuntimeError):
    pass


def _unavailable(error):
    if isinstance(error, (_SearchUnavailable, ConnectionError, TimeoutError)):
        return True
    try:
        from requests.exceptions import ConnectionError as RequestsConnectionError
        from requests.exceptions import Timeout as RequestsTimeout
    except ImportError:
        return False
    return isinstance(error, (RequestsConnectionError, RequestsTimeout))


def _search_error(message, code):
    unavailable = str(code) in {"401", "403", "429"} or re.fullmatch(r"5\d\d", str(code))
    return (_SearchUnavailable if unavailable else RuntimeError)(message)


# --------------- Web Search ---------------


def _tavily_search(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.environ.get("TAVILY_API_KEY")
    if not api_key:
        return []
    resp = http_post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key,
            "query": query,
            "max_results": max_results,
            "search_depth": "basic",
        },
        timeout=_search_timeout(),
    )
    if not resp.ok:
        raise _search_error(f"tavily HTTP {resp.status_code}", resp.status_code)
    data = resp.json()
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", "")[:200],
            "source": "tavily",
        }
        for r in data.get("results", [])
    ]


def _brave_search(query: str, count: int = 5) -> list[dict]:
    api_key = os.environ.get("BRAVE_API_KEY")
    if not api_key:
        return []
    resp = http_get(
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "count": count},
        timeout=_search_timeout(),
    )
    if not resp.ok:
        raise _search_error(f"brave HTTP {resp.status_code}", resp.status_code)
    data = resp.json()
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("description", "")[:200],
            "source": "brave",
        }
        for r in data.get("web", {}).get("results", [])
    ]


def _serpapi_search(query: str, num: int = 5) -> list[dict]:
    api_key = os.environ.get("SERPAPI_KEY")
    if not api_key:
        return []
    resp = http_get(
        "https://serpapi.com/search",
        params={
            "api_key": api_key,
            "q": query,
            "num": num,
            "engine": "google",
        },
        timeout=_search_timeout(),
    )
    if not resp.ok:
        raise _search_error(f"serpapi HTTP {resp.status_code}", resp.status_code)
    data = resp.json()
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("link", ""),
            "snippet": r.get("snippet", "")[:200],
            "source": "serpapi",
        }
        for r in data.get("organic_results", [])
    ]


def _bocha_search(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.environ.get("BOCHA_API_KEY")
    if not api_key:
        return []
    resp = http_post(
        "https://api.bochaai.com/v1/web-search",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": query, "count": max_results},
        timeout=_search_timeout(),
    )
    if not resp.ok:
        raise _search_error(f"bocha HTTP {resp.status_code}", resp.status_code)
    data = resp.json()
    code = data.get("code")
    if code is not None and str(code) != "200":
        # Bocha can signal quota/auth failure via HTTP 200 + non-200 envelope code
        raise _search_error(f"bocha code {code}: {data.get('msg') or data.get('message') or 'unknown'}", code)
    # Bocha web-search returns Bing-style data.webPages.value[] (issue #13)
    items = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
    return [
        {
            "title": item.get("name", ""),
            "url": item.get("url", ""),
            "snippet": (item.get("snippet") or "")[:200],
            "source": "bocha",
        }
        for item in items
    ]


def _searxng_search(query: str, max_results: int = 5) -> list[dict]:
    """SearXNG self-hosted metasearch — no API key, quota-free fallback.

    Set SEARXNG_BASE_URLS to a comma-separated list of instance URLs,
    e.g. "http://127.0.0.1:8080,https://searx.example.com".
    """
    base_urls = [u.strip().rstrip("/") for u in os.environ.get("SEARXNG_BASE_URLS", "").split(",") if u.strip()]
    if not base_urls:
        return []

    last_error = None
    last_exception = None
    responded = False
    for base in base_urls:
        try:
            resp = http_get(
                f"{base}/search",
                params={"q": query, "format": "json"},
                headers={"Accept": "application/json"},
                timeout=_search_timeout(),
            )
            if not resp.ok:
                last_error = f"searxng {base} HTTP {resp.status_code}"
                last_exception = _search_error(last_error, resp.status_code)
                continue
            responded = True
            data = resp.json()
            results = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": (r.get("content") or "")[:200],
                    "source": "searxng",
                }
                for r in data.get("results", [])
            ]
            if results:
                return results
        except Exception as e:
            last_error = f"searxng {base}: {e}"
            last_exception = e
    if last_error and not responded:
        if _unavailable(last_exception):
            raise _SearchUnavailable(last_error)
        raise RuntimeError(last_error)
    return []


def search_news(query: str, max_results: int = 10, budget_seconds: int = 45) -> dict:
    results = []
    engines_tried = []
    engines_available = []
    engines_errors = {}

    with _search_budget(budget_seconds) as state:
        for name, fn in [
            ("tavily", _tavily_search),
            ("brave", _brave_search),
            ("bocha", _bocha_search),
            ("serpapi", _serpapi_search),
            ("searxng", _searxng_search),
        ]:
            engines_tried.append(name)
            with _engine_lock(state, name):
                with state["lock"]:
                    failed_reason = state["failed"].get(name)
                if failed_reason is not None:
                    engines_errors[name] = failed_reason
                    continue
                if _time.monotonic() >= state["deadline"]:
                    engines_errors[name] = "Search time budget exhausted"
                    continue
                try:
                    items = fn(query, max_results)
                except Exception as e:
                    engines_errors[name] = scrub_secrets(str(e))
                    if _unavailable(e):
                        with state["lock"]:
                            state["failed"][name] = engines_errors[name]
                    continue
            if items:
                engines_available.append(name)
                results.extend(items)
                if len(results) >= max_results:
                    break

    if not results:
        if engines_errors:
            note = "All configured search engines failed; see engines_errors for per-engine reasons."
        else:
            note = (
                "No search engines configured. Set TAVILY_API_KEY, BRAVE_API_KEY, BOCHA_API_KEY, "
                "SERPAPI_KEY, or SEARXNG_BASE_URLS in environment."
            )
        return {
            "query": query,
            "results": [],
            "engines_tried": engines_tried,
            "engines_errors": engines_errors,
            "note": note,
        }

    seen_urls = set()
    deduped = []
    for r in results:
        if r["url"] not in seen_urls:
            seen_urls.add(r["url"])
            deduped.append(r)

    return {
        "query": query,
        "results": deduped[:max_results],
        "engines_used": engines_available,
        "engines_errors": engines_errors,
        "total": len(deduped),
    }


COMPREHENSIVE_MAX_WORKERS = (
    2  # Cap concurrent provider burst so rate-limit/quota failures short-circuit remaining dims.
)


def search_comprehensive(symbol: str, name: str = None) -> dict:
    label = name or symbol
    dimensions = {
        "latest_news": f"{label} 最新消息 新闻",
        "announcements": f"{label} 公告 公司公告",
        "market_analysis": f"{label} 行情分析 走势分析",
        "risk_check": f"{label} 风险 预警 违规",
        "earnings": f"{label} 业绩 财报 营收",
        "industry": f"{label} 行业 赛道 趋势",
    }

    results = {}
    engines_errors = {}
    items = list(dimensions.items())
    with _search_budget(90):
        # Probe the first dimension first so unavailable engines (401/403/429/5xx) are
        # short-circuited before fanning out the remaining dimensions with bounded concurrency.
        first_dim, first_query = items[0]
        first_data = search_news(first_query, max_results=3)
        results[first_dim] = first_data.get("results", [])
        engines_errors.update(first_data.get("engines_errors") or {})

        rest = items[1:]
        with ThreadPoolExecutor(max_workers=min(COMPREHENSIVE_MAX_WORKERS, len(rest))) as pool:
            futures = {dim: pool.submit(contextvars.copy_context().run, search_news, query, 3) for dim, query in rest}
            for dim, future in futures.items():
                data = future.result()
                results[dim] = data.get("results", [])
                engines_errors.update(data.get("engines_errors") or {})

    return {"symbol": symbol, "name": label, "dimensions": results, "engines_errors": engines_errors}


# --------------- A-share Sentiment Sources ---------------


def _eastmoney_guba_heat(symbol: str) -> dict:
    """东方财富股吧热度 (public API, no auth)."""
    try:
        resp = http_get(
            "https://guba.eastmoney.com/interface/GetData.aspx",
            params={"path": "newtopic/api", "type": "gethot", "code": symbol},
            headers={"Referer": "https://guba.eastmoney.com/"},
            timeout=10,
        )
        if not resp.ok:
            return {}
        data = resp.json()
        re_data = data.get("re") or data.get("data") or {}
        if not re_data:
            return {}
        return {
            "source": "eastmoney_guba",
            "symbol": symbol,
            "hot_rank": re_data.get("hot_rank"),
            "post_count_today": re_data.get("post_count"),
            "view_count_today": re_data.get("view_count"),
            "sentiment_ratio": re_data.get("sentiment"),
        }
    except Exception:
        return {}


def _xueqiu_heat(symbol: str) -> dict:
    """雪球讨论热度 (public API)."""
    try:
        xq_symbol = f"SH{symbol}" if symbol.startswith(("6", "9", "5")) else f"SZ{symbol}"

        resp = http_get(
            "https://stock.xueqiu.com/v5/stock/hot_stock/info.json",
            params={"symbol": xq_symbol},
            headers={"User-Agent": "Mozilla/5.0", "Cookie": "xq_a_token=placeholder"},
            timeout=10,
        )
        if not resp.ok:
            return {}
        data = resp.json().get("data") or {}
        if not data:
            return {}
        return {
            "source": "xueqiu",
            "symbol": symbol,
            "followers": data.get("followers"),
            "discussion_count": data.get("discussion_count"),
            "hot_value": data.get("value"),
            "rank": data.get("rank"),
        }
    except Exception:
        return {}


# --------------- Social Sentiment (market-aware) ---------------


def get_social_sentiment(symbol: str) -> dict:
    """Market-aware social sentiment. A-shares: eastmoney + xueqiu. US/HK: Reddit/X/Polymarket."""
    result = {"symbol": symbol, "sources": {}}

    if re.match(r"^\d{6}$", symbol):
        market = "A"
    elif symbol.upper().endswith(".HK"):
        market = "HK"
    else:
        market = "US"

    if market == "A":
        with ThreadPoolExecutor(max_workers=2) as pool:
            guba_f = pool.submit(_eastmoney_guba_heat, symbol)
            xueqiu_f = pool.submit(_xueqiu_heat, symbol)
            guba = guba_f.result()
            xueqiu = xueqiu_f.result()
        if guba:
            result["sources"]["eastmoney_guba"] = guba
        if xueqiu:
            result["sources"]["xueqiu"] = xueqiu
    else:
        api_url = os.environ.get("SENTIMENT_API_URL", "https://api.adanos.org")
        api_key = os.environ.get("SENTIMENT_API_KEY")

        try:
            import requests  # noqa: F401 — verify requests is installed before fanning out

            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            sources = ["reddit", "twitter", "polymarket"]

            def fetch_source(source: str):
                try:
                    resp = http_get(f"{api_url}/sentiment/{source}/{symbol}", headers=headers, timeout=10)
                    return resp.json() if resp.ok else None
                except Exception:
                    return None

            with ThreadPoolExecutor(max_workers=len(sources)) as pool:
                futures = {s: pool.submit(fetch_source, s) for s in sources}
                for source, future in futures.items():
                    data = future.result()
                    if data is not None:
                        result["sources"][source] = data
        except ImportError:
            result["error"] = "requests library not available"

    if not result["sources"]:
        if market == "A":
            result["note"] = "No A-share sentiment data available. 东方财富/雪球 APIs may be temporarily unavailable."
        else:
            result["note"] = (
                "No sentiment data available. Set SENTIMENT_API_URL and SENTIMENT_API_KEY, "
                "or ensure the sentiment API is accessible."
            )

    result["additional_context"] = {
        "wisburg_mcp": "Use 'list-feed' and 'list-market-daily' MCP tools for institutional research context.",
    }

    return result


# --------------- Trending Aggregation ---------------


def get_trending_sentiment() -> dict:
    """Fetch trending sentiment from Reddit/X/Polymarket."""
    api_url = os.environ.get("SENTIMENT_API_URL", "https://api.adanos.org")
    api_key = os.environ.get("SENTIMENT_API_KEY")

    result = {"trending": {}, "fetched_at": None}

    try:
        import requests  # noqa: F401 — verify requests is installed before fanning out

        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        sources = ["reddit", "twitter", "polymarket"]

        def fetch_source(source: str):
            try:
                resp = http_get(f"{api_url}/trending/{source}", headers=headers, timeout=10)
                return resp.json() if resp.ok else None
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            futures = {s: pool.submit(fetch_source, s) for s in sources}
            for source, future in futures.items():
                data = future.result()
                if data is not None:
                    result["trending"][source] = data
    except ImportError:
        result["error"] = "requests library not available"

    if not result["trending"]:
        result["note"] = "No trending data available. Set SENTIMENT_API_URL and SENTIMENT_API_KEY."

    result["fetched_at"] = _time.strftime("%Y-%m-%d %H:%M:%S")
    result["additional_context"] = {
        "wisburg_mcp": "Use 'list-feed' for latest research feed and 'list-market-daily' for market daily digest.",
    }

    return result


# --------------- Article Extraction ---------------


def _extract_pdf(url: str, max_chars: int, response) -> dict:
    import io

    content = bytearray()
    try:
        from pypdf import PdfReader

        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content) > 25 * 1024 * 1024:
                raise ValueError("PDF exceeds the 25 MiB download limit")
    finally:
        response.close()
    if not content.startswith(b"%PDF-"):
        raise ValueError("URL did not return a PDF document")

    reader = PdfReader(io.BytesIO(content))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
        if sum(map(len, parts)) > max_chars:
            break
    text = "\n".join(parts)
    metadata = reader.metadata or {}
    return {
        "url": url,
        "title": str(metadata.get("/Title") or ""),
        "text": text[:max_chars],
        "authors": [str(metadata["/Author"])] if metadata.get("/Author") else [],
        "publish_date": str(metadata["/CreationDate"]) if metadata.get("/CreationDate") else None,
        "top_image": None,
        "format": "pdf",
        "page_count": len(reader.pages),
        "truncated": len(text) > max_chars,
    }


def extract_article(url: str, max_chars: int = 3000) -> dict:
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1 <= max_chars <= 200000:
        return {"url": url, "error": "max_chars must be an integer between 1 and 200000"}
    is_pdf = url.lower().split("?", 1)[0].endswith(".pdf")
    try:
        from newspaper import Article, network

        config = network.Configuration()
        config.allow_binary_content = True
        config.requests_params.update(timeout=30, stream=True)
        host = (urlparse(url).hostname or "").lower()
        if host == "sec.gov" or host.endswith(".sec.gov"):
            from sec_edgar import identity

            config.browser_user_agent = identity()  # SEC answers 403 to requests without a declared contact
        response = network.do_request(url, config)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        is_pdf = is_pdf or "application/pdf" in content_type
        if is_pdf:
            return _extract_pdf(url, max_chars, response)
        # allow_binary_content is on for PDFs only; refuse other binaries before reading the whole body.
        if content_type.startswith(("image/", "video/", "audio/", "font/")) or (
            content_type.startswith("application/") and "json" not in content_type and "xml" not in content_type
        ):
            response.close()
            return {"url": url, "error": f"Unsupported binary content-type: {content_type}"}

        a = Article(url, language="zh")
        a.download(input_html=network.get_html(url, config, response=response))
        a.parse()
        text = a.text or ""
        return {
            "url": url,
            "title": a.title or "",
            "text": text[:max_chars],
            "authors": a.authors or [],
            "publish_date": str(a.publish_date) if a.publish_date else None,
            "top_image": a.top_image or None,
            "format": "html",
            "truncated": len(text) > max_chars,
        }
    except ImportError as exc:
        dependency = "pypdf" if exc.name == "pypdf" else "newspaper4k"
        return {"url": url, "error": f"{dependency} not installed. pip install {dependency}"}
    except Exception as e:
        return {"url": url, "error": error_message(e)}


# --------------- CLI Commands ---------------


def cmd_search(args):
    return search_news(args.query, args.count)


def cmd_comprehensive(args):
    return search_comprehensive(args.symbol, args.name)


def cmd_sentiment(args):
    return get_social_sentiment(args.symbol)


def cmd_trending(args):
    return get_trending_sentiment()


def cmd_extract(args):
    return extract_article(args.url, max_chars=args.max_chars)


def main():
    parser = argparse.ArgumentParser(description="Search intelligence & social sentiment")
    sub = parser.add_subparsers(dest="command")

    p_search = sub.add_parser("search")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--count", type=int, default=10)

    p_comp = sub.add_parser("comprehensive")
    p_comp.add_argument("symbol", help="Stock symbol")
    p_comp.add_argument("--name", default=None, help="Stock name for better search")

    p_sent = sub.add_parser("sentiment")
    p_sent.add_argument("symbol", help="Stock ticker (e.g. AAPL, 600519, 00700.HK)")

    sub.add_parser("trending")

    p_ext = sub.add_parser("extract")
    p_ext.add_argument("url", help="Article or PDF URL to extract")
    p_ext.add_argument("--max-chars", type=int, default=3000, help="Maximum extracted characters (1-200000)")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    dispatch = {
        "search": cmd_search,
        "comprehensive": cmd_comprehensive,
        "sentiment": cmd_sentiment,
        "trending": cmd_trending,
        "extract": cmd_extract,
    }
    result = dispatch[args.command](args)
    print(json.dumps(result, ensure_ascii=False, default=str))
    if isinstance(result, dict) and "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
