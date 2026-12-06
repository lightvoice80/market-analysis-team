#!/usr/bin/env python3
"""Fetch historical equity prices through OpenBB and print them as CSV.

Run with the OpenBB virtual environment python:
    <openbb-venv>/bin/python obb_fetch.py SYMBOL [--provider yfinance] [--start YYYY-MM-DD]

Prints a header line starting with # giving the symbol, provider, and row
count, followed by CSV rows of date, open, high, low, close, volume.
Exits non-zero with the error on stderr when the fetch fails, so callers
can fall back to web search instead of treating the failure as no data.
"""

import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", help="Ticker, for example AAPL or 005930.KS")
    parser.add_argument("--provider", default="yfinance")
    parser.add_argument("--start", default=None, help="Start date YYYY-MM-DD")
    args = parser.parse_args()

    try:
        from openbb import obb

        kwargs = {"provider": args.provider}
        if args.start:
            kwargs["start_date"] = args.start
        result = obb.equity.price.historical(args.symbol, **kwargs)
        df = result.to_dataframe()
    except Exception as exc:  # noqa: BLE001 - report any fetch failure uniformly
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1

    print(f"# symbol={args.symbol} provider={args.provider} rows={len(df)}")
    cols = [c for c in ["open", "high", "low", "close", "volume"] if c in df.columns]
    out = df[cols].copy()
    out.index.name = "date"
    out.to_csv(sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
