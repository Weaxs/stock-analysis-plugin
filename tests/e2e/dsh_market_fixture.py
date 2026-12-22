"""Market CLI boundary for the disposable dsh web profile."""

import json
import sys


def main():
    command = sys.argv[1]
    if command == "quotes":
        result = [{"name": f"Sample {s}", "price": 123.45, "change_pct": 1.5} for s in sys.argv[2].split(",")]
    elif command == "klines":
        result = [[] for _ in sys.argv[2].split(",")]
    elif command == "market_stats":
        result = {"up_count": 1234, "flat_count": 88, "down_count": 4321}
    elif command == "resolve":
        result = []
    else:
        result = {"error": "Market overview unavailable in offline fixture"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
