import json
import sys
from argparse import Namespace
from types import SimpleNamespace

import pytest

from tools import value_data


def reply(payload):
    return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)


def test_announcements_stock_identity_filters_dates_and_pagination(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "requests.get", lambda *a, **k: reply({"stockList": [{"code": "600519", "orgId": "gssz0600519"}]})
    )

    def post(url, **kwargs):
        calls.append(kwargs["data"].copy())
        page = kwargs["data"]["pageNum"]
        return reply(
            {
                "totalAnnouncement": 2,
                "announcements": [
                    {
                        "secCode": "600519",
                        "announcementTitle": "<em>业绩</em>快报",
                        "announcementTime": 1735689600000,
                        "adjunctUrl": f"finalpage/2025-01-01/{page}.PDF",
                    }
                ],
            }
        )

    monkeypatch.setattr("requests.post", post)
    result = value_data.announcements(
        Namespace(symbol="600519", category="express", start_date="2025-01-01", end_date="2025-01-02", top=2)
    )
    assert result["announcements"][0]["title"] == "业绩快报"
    assert result["announcements"][0]["date"] == "2025-01-01"
    assert result["announcements"][0]["pdf_url"].startswith("https://static.cninfo.com.cn/finalpage/")
    assert calls[0]["stock"] == "600519,gssz0600519"
    assert calls[0]["column"] == "szse"
    assert calls[0]["searchkey"] == "业绩快报"
    assert calls[0]["seDate"] == "2025-01-01~2025-01-02"


@pytest.mark.parametrize(
    "symbol,start,end,top",
    [
        ("0700.HK", "", "", 0),
        ("600519", "2025-02-30", "", 50),
        ("600519", "2026-01-01", "2025-01-01", 50),
        ("600519", "", "", 0),
    ],
)
def test_announcements_validation(symbol, start, end, top):
    with pytest.raises(ValueError):
        value_data.announcements(Namespace(symbol=symbol, category="all", start_date=start, end_date=end, top=top))


def test_announcements_paginates_bounded_results_and_removes_foreign_stock(monkeypatch):
    monkeypatch.setattr(
        "requests.get", lambda *a, **k: reply({"stockList": [{"code": "000001", "orgId": "gssz0000001"}]})
    )
    pages = []

    def post(url, **kwargs):
        page = kwargs["data"]["pageNum"]
        pages.append(page)
        rows = [
            {
                "secCode": "000001",
                "announcementTitle": "年度报告",
                "announcementTime": 1735689600000,
                "adjunctUrl": f"finalpage/2025-01-01/{page}-{i}.PDF",
            }
            for i in range(30)
        ]
        if page == 1:
            rows[0]["secCode"] = "600519"
        return reply({"totalAnnouncement": 60, "announcements": rows})

    monkeypatch.setattr("requests.post", post)
    result = value_data.announcements(
        Namespace(symbol="000001", category="all", start_date="2025-01-01", end_date="2025-01-02", top=31)
    )
    assert pages == [1, 2]
    assert len(result["announcements"]) == 31
    assert result["truncated"] is True
    assert all(row["category"] == "annual" for row in result["announcements"])
    assert not any(row["pdf_url"].endswith("1-0.PDF") for row in result["announcements"])


def test_hk_announcements_use_hkex_title_search_and_category_filter(monkeypatch, capsys):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        if "prefix.do" in url:
            return SimpleNamespace(
                raise_for_status=lambda: None,
                text='callback({"stockInfo":[{"stockId":7609,"code":"00700","name":"TENCENT"}]});',
            )
        result = [
            {
                "TITLE": "ANNUAL RESULTS ANNOUNCEMENT",
                "DATE_TIME": "18/03/2026 16:30",
                "LONG_TEXT": "Announcements and Notices - [Final Results / Dividend or Distribution]",
                "FILE_LINK": "/listedco/listconews/sehk/2026/0318/1.pdf",
                "STOCK_CODE": "00700<br/>80700",
            },
            {
                "TITLE": "GRANT OF AWARDS",
                "DATE_TIME": "17/03/2026 19:00",
                "LONG_TEXT": "Announcements and Notices - [Share Scheme]",
                "FILE_LINK": "/listedco/listconews/sehk/2026/0317/2.pdf",
                "STOCK_CODE": "00700",
            },
        ]
        return reply({"result": __import__("json").dumps(result), "recordCnt": 2})

    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "value_data.py",
            "announcements",
            "0700.HK",
            "--category",
            "annual",
            "--start-date",
            "2026-03-01",
            "--end-date",
            "2026-03-31",
            "--top",
            "10",
        ],
    )
    assert value_data.main() is None
    result = json.loads(capsys.readouterr().out)
    assert result["source"] == "hkexnews"
    assert result["announcements"] == [
        {
            "title": "ANNUAL RESULTS ANNOUNCEMENT",
            "date": "2026-03-18",
            "published_at": "2026-03-18T16:30:00+08:00",
            "session_date": "2026-03-19",
            "category": "annual",
            "pdf_url": "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0318/1.pdf",
            "type": "Announcements and Notices - [Final Results / Dividend or Distribution]",
        }
    ]
    assert (result["total"], result["total_basis"]) == (1, "matched_in_loaded_rows")
    dividend = value_data.announcements(
        Namespace(symbol="0700.HK", category="dividend", start_date="2026-03-01", end_date="2026-03-31", top=10)
    )
    assert [row["category"] for row in dividend["announcements"]] == ["dividend"]
    assert calls[0][1]["name"] == "00700"
    assert calls[1][1]["stockId"] == 7609


def test_us_disclosures_use_accepted_time_and_early_close(monkeypatch):
    import sec_edgar

    rows = [
        {"date": "2025-12-01", "acceptance_datetime": t} for t in ("2025-11-28T17:59:00Z", "2025-11-28T18:01:00Z", None)
    ]
    monkeypatch.setattr(sec_edgar, "filings", lambda *a: dict(announcements=rows))
    result = value_data.announcements(
        Namespace(symbol="AAPL", category="all", start_date="2025-11-01", end_date="2025-12-02", top=10)
    )
    assert [r.get("session_date") for r in result["announcements"]] == ["2025-11-28", "2025-12-01", None]


def test_cninfo_midnight_is_date_only_and_after_close_rolls_forward(monkeypatch, capsys):
    from datetime import datetime

    monkeypatch.setattr("requests.get", lambda *a, **k: reply({"stockList": [{"code": "600519", "orgId": "id"}]}))
    data = [
        {
            "secCode": "600519",
            "announcementTitle": "公告",
            "announcementTime": int(datetime.fromisoformat("2025-03-07T" + time + "+08:00").timestamp() * 1000),
            "adjunctUrl": f"finalpage/2025-03-07/{i}.PDF",
        }
        for i, time in enumerate(["00:00", "16:30"])
    ]
    monkeypatch.setattr("requests.post", lambda *a, **k: reply({"totalAnnouncement": 2, "announcements": data}))
    monkeypatch.setattr(
        sys,
        "argv",
        ["value_data.py", "announcements", "600519", "--start-date", "2025-03-01", "--end-date", "2025-03-10"],
    )
    assert value_data.main() is None
    first, second = json.loads(capsys.readouterr().out)["announcements"]
    assert first["date"] == "2025-03-07" and "published_at" not in first
    assert second["session_date"] == "2025-03-10" and second["published_at"] == "2025-03-07T16:30:00+08:00"
