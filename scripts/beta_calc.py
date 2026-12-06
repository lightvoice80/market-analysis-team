#!/usr/bin/env python3
"""Compute a stock's beta from price data (modeling-layer beta standard).

Beta standard (SKILL.md, Build the model): the model's beta is COMPUTED,
not picked from a vendor range — an OLS regression of the stock's monthly
returns on its benchmark's monthly returns over 3 years of month-end
closes. Benchmark: KOSPI (^KS11) for Korean listings, S&P 500 (^GSPC) for
US listings, unless --benchmark overrides. Vendor betas (yfinance etc.)
are reported alongside as a cross-check range only; if the computed beta
falls outside the vendor range, the analysis must flag it rather than
silently choosing one.

Run with the OpenBB virtual environment python (yfinance provider):
    <openbb-venv>/bin/python beta_calc.py 005930.KS
    <openbb-venv>/bin/python beta_calc.py MSFT

Output: one JSON object on stdout with the computed beta, regression
diagnostics (n months, correlation, R-squared, return window), the vendor
beta cross-check, and the exact tickers/window used, so the figure can be
cited in a model input's source note with its as-of date.
"""

import argparse
import json
import math
import sys
from datetime import date, timedelta


def default_benchmark(symbol: str) -> str:
    if symbol.endswith(".KS") or symbol.endswith(".KQ"):
        return "^KS11"
    return "^GSPC"


def month_end_closes(series):
    """Collapse a daily/monthly close series to one close per calendar month
    (the last available observation in that month)."""
    by_month = {}
    for ts, px in series.items():
        if px is None or (isinstance(px, float) and math.isnan(px)):
            continue
        by_month[(ts.year, ts.month)] = float(px)
    return by_month


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("symbol", help="yfinance symbol, e.g. 005930.KS or MSFT")
    ap.add_argument("--benchmark", default=None,
                    help="benchmark symbol (default: ^KS11 for .KS/.KQ, else ^GSPC)")
    ap.add_argument("--years", type=float, default=3.0, help="lookback window in years (default 3)")
    args = ap.parse_args()

    bench = args.benchmark or default_benchmark(args.symbol)
    end = date.today()
    start = end - timedelta(days=int(args.years * 365.25) + 45)  # pad for month alignment

    try:
        import yfinance as yf
    except ImportError:
        print("FETCH FAILED: yfinance not importable — run with the OpenBB venv python",
              file=sys.stderr)
        return 1

    try:
        raw = yf.download([args.symbol, bench], start=start.isoformat(),
                          end=(end + timedelta(days=1)).isoformat(),
                          interval="1mo", auto_adjust=False, progress=False)
        closes = raw["Close"]
        stock_m = month_end_closes(closes[args.symbol].dropna())
        bench_m = month_end_closes(closes[bench].dropna())
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1

    months = sorted(set(stock_m) & set(bench_m))
    if len(months) < 13:
        print(f"FETCH FAILED: only {len(months)} aligned months — insufficient for a 3y monthly beta",
              file=sys.stderr)
        return 1
    # use the most recent (years*12 + 1) month-ends so returns span the window
    want = int(round(args.years * 12)) + 1
    months = months[-want:]
    rs, rb = [], []
    for prev, cur in zip(months, months[1:]):
        rs.append(stock_m[cur] / stock_m[prev] - 1.0)
        rb.append(bench_m[cur] / bench_m[prev] - 1.0)
    n = len(rs)
    ms = sum(rs) / n
    mb = sum(rb) / n
    cov = sum((a - ms) * (b - mb) for a, b in zip(rs, rb))
    var = sum((b - mb) ** 2 for b in rb)
    var_s = sum((a - ms) ** 2 for a in rs)
    if var == 0:
        print("FETCH FAILED: benchmark variance is zero", file=sys.stderr)
        return 1
    beta = cov / var
    corr = cov / math.sqrt(var * var_s) if var_s else 0.0

    vendor_beta = None
    try:
        info = yf.Ticker(args.symbol).info
        vb = info.get("beta")
        vendor_beta = float(vb) if vb is not None else None
    except Exception:  # noqa: BLE001 - cross-check only; never fatal
        vendor_beta = None

    out = {
        "symbol": args.symbol,
        "benchmark": bench,
        "as_of": end.isoformat(),
        "window": {
            "first_month_end": f"{months[0][0]:04d}-{months[0][1]:02d}",
            "last_month_end": f"{months[-1][0]:04d}-{months[-1][1]:02d}",
            "monthly_returns": n,
        },
        "beta_computed": beta,
        "correlation": corr,
        "r_squared": corr * corr,
        "vendor_beta_yfinance": vendor_beta,
        "method": "OLS slope of stock monthly returns on benchmark monthly returns, "
                  f"{args.years:g}-year window of month-end closes (yfinance)",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
