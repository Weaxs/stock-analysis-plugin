"""Market CLI boundary for the disposable dsh web profile."""

import json
import sys


def main():
    command = sys.argv[1]
    if command == "quotes":
        result = [{"name": f"Sample {s}", "price": 123.45, "change_pct": 1.5} for s in sys.argv[2].split(",")]
    elif command == "klines":
        result = [[] for _ in sys.argv[2].split(",")]
    elif command == "kline":
        result = [
            dict(date=day, open=10, high=12, low=9, close=11, source="fixture", adjusted="none")
            for day in ["2026-03-20", "2026-03-23"]
        ]
    elif command == "announcements":
        result = {
            "source": "sec_edgar",
            "announcements": [
                dict(date="2026-03-19", title="Older report", document_url="https://www.sec.gov/Archives/old.htm"),
                dict(date="2026-03-20", title="Morning report", document_url="https://www.sec.gov/Archives/am.htm"),
                dict(
                    date="2026-03-20",
                    title="After close",
                    acceptance_datetime="2026-03-20T21:00:00Z",
                    session_date="2026-03-23",
                    filing_url="https://www.sec.gov/Archives/pm.htm",
                ),
            ],
        }
    elif command == "stock_info":
        result = {"sector": "Technology"}
    elif command == "market_stats":
        result = {"up_count": 1234, "flat_count": 88, "down_count": 4321}
    elif command == "resolve":
        result = []
    else:
        result = {"error": "Market overview unavailable in offline fixture"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
