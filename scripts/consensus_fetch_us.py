#!/usr/bin/env python3
"""Fetch US consensus estimates from yfinance analyst data (primary) with
a Nasdaq API ratings cross-check, and print them as JSON.

Run with the OpenBB virtual environment python (yfinance lives there):
    <openbb-venv>/bin/python consensus_fetch_us.py MSFT

Primary: yfinance — analyst price targets (mean/median/high/low, number
of opinions, recommendation), earnings estimates and revenue estimates
for the current fiscal year (0y) and next fiscal year (+1y), each with
its own analyst count. yfinance does not publish operating-income
estimates, so `op` is always null for US names; revenue and EPS only.
yfinance carries no as-of timestamp of its own: `as_of` is the fetch
date and `as_of_basis` says so.

Cross-check: Nasdaq's public analyst ratings API (Zacks-sourced) —
mean rating label and the analyst count behind it. It currently returns
no target-price consensus, so it cross-checks the opinion side only.
Exits non-zero with the error on stderr when yfinance fails.
"""

import argparse
import datetime
import json
import re
import sys
import urllib.request

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def nasdaq_cross_check(ticker):
    req = urllib.request.Request(
        f"https://api.nasdaq.com/api/analyst/{ticker.upper()}/ratings",
        headers={"User-Agent": UA, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        d = json.loads(resp.read().decode("utf-8", errors="replace"))
    data = d.get("data") or {}
    count = None
    m = re.search(r"Based on (\d+) analysts", data.get("ratingsSummary") or "")
    if m:
        count = int(m.group(1))
    return {
        "source": "Nasdaq analyst ratings API (Zacks)",
        "mean_rating": data.get("meanRatingType"),
        "analysts": count,
    }


def est_row(df, period):
    if df is None or period not in df.index:
        return None
    row = df.loc[period]
    avg = row.get("avg")
    n = row.get("numberOfAnalysts")
    return {
        "avg": float(avg) if avg is not None else None,
        "analysts": int(n) if n is not None else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticker", help="US ticker, e.g. MSFT")
    args = parser.parse_args()
    ticker = args.ticker.strip().upper()

    try:
        import yfinance as yf

        t = yf.Ticker(ticker)
        info = t.info or {}
        if not info.get("targetMeanPrice"):
            raise ValueError("yfinance returned no analyst targets")
        ee = t.earnings_estimate
        rev = t.revenue_estimate
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1

    estimates = []
    for period in ("0y", "+1y"):
        e = est_row(ee, period)
        r = est_row(rev, period)
        if e is None and r is None:
            continue
        estimates.append(
            {
                "period": period,
                "revenue_avg_usd": (r or {}).get("avg"),
                "revenue_analysts": (r or {}).get("analysts"),
                "op_usd": None,
                "eps_avg_usd": (e or {}).get("avg"),
                "eps_analysts": (e or {}).get("analysts"),
            }
        )

    out = {
        "ticker": ticker,
        "company": info.get("longName") or info.get("shortName"),
        "source": "yfinance analyst data",
        "as_of": datetime.date.today().isoformat(),
        "as_of_basis": "fetch date (yfinance publishes no as-of timestamp)",
        "currency": info.get("currency", "USD"),
        "opinions": info.get("numberOfAnalystOpinions"),
        "recommendation": info.get("recommendationKey"),
        "recommendation_mean": info.get("recommendationMean"),
        "target_mean": info.get("targetMeanPrice"),
        "target_median": info.get("targetMedianPrice"),
        "target_high": info.get("targetHighPrice"),
        "target_low": info.get("targetLowPrice"),
        "estimates": estimates,
        "notes": [
            "Operating-income estimates are not published by yfinance; "
            "revenue and EPS only."
        ],
    }
    try:
        out["cross_check_nasdaq"] = nasdaq_cross_check(ticker)
    except Exception as exc:  # noqa: BLE001
        out["cross_check_nasdaq"] = {"error": f"{type(exc).__name__} {exc}"}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
