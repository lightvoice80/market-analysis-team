#!/usr/bin/env python3
"""Fetch line-level financial facts for a US filer from SEC EDGAR (data.sec.gov).

This is the primary-source route for US base figures in the Market Analysis
Team modeling layer (Phase 2). It uses the free data.sec.gov XBRL APIs —
no API key, only a declared User-Agent, per SEC fair-access rules
(<= 10 requests/second; this script makes at most 2 requests).

Usage:
    python3 edgar_fetch.py MSFT [--year 2026] [--form 10-K]
    python3 edgar_fetch.py --cik 789019 [--year 2026]

Prints one JSON object to stdout:
    {company, cik, ticker, items: {<item>: {value, unit, form, period_end,
     filed, concept, taxonomy} | null, ...}, source}

Items: revenue, operating_income, net_income, cash_and_equivalents,
short_term_investments, debt_current, long_term_debt, total_debt,
operating_lease_liability, finance_lease_liability, lease_liabilities_total,
shares_outstanding, shares_diluted_wavg.

Concept fallbacks are tried in order (e.g. revenue:
RevenueFromContractWithCustomerExcludingAssessedTax ->
RevenueFromContractWithCustomerIncludingAssessedTax -> Revenues ->
SalesRevenueNet). Flow items are matched to full-year durations
(300-400 days) in 10-K filings; in 10-Q filings they are matched to
the year-to-date cumulative duration (60-400 days accepted, longest
duration preferred — a Q3 YTD period is ~270 days, so the 10-K window
would return nothing). Balance items are instant facts.
Exits non-zero with the error on stderr when the fetch fails, so callers
can fall back instead of treating the failure as no data.
"""

import argparse
import json
import os
import sys
import urllib.request
from datetime import date

UA = os.environ.get(
    "SEC_EDGAR_USER_AGENT",
    "MarketAnalysisTeam research contact@example.com",
)
HEADERS = {"User-Agent": UA, "Accept-Encoding": "gzip, deflate", "Host": None}

# item -> list of (taxonomy, concept) tried in order
CONCEPTS = {
    "revenue": [
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        # CRWD and other gross-revenue filers report only the
        # IncludingAssessedTax variant (759 CY2024 frame facts — verified
        # live 2026-12-03); without it revenue came back null for CRWD.
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
        ("us-gaap", "SalesRevenueGoodsNet"),
    ],
    "operating_income": [("us-gaap", "OperatingIncomeLoss")],
    "net_income": [
        ("us-gaap", "NetIncomeLoss"),
        ("us-gaap", "ProfitLoss"),
    ],
    "cash_and_equivalents": [
        ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
        ("us-gaap", "Cash"),
    ],
    "cash_and_short_term_investments": [
        ("us-gaap", "CashCashEquivalentsAndShortTermInvestments"),
    ],
    "short_term_investments": [
        ("us-gaap", "ShortTermInvestments"),
        ("us-gaap", "MarketableSecuritiesCurrent"),
        ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
    ],
    "debt_current": [
        ("us-gaap", "DebtCurrent"),
        ("us-gaap", "LongTermDebtCurrent"),
        ("us-gaap", "ShortTermBorrowings"),
        # Appended last (aggregate concepts above already include them
        # when reported): live usage verified 2026-12-03 via frames —
        # CommercialPaper 90 facts, OtherShortTermBorrowings 120 facts
        # (CY2024Q4I).
        ("us-gaap", "CommercialPaper"),
        ("us-gaap", "OtherShortTermBorrowings"),
    ],
    "long_term_debt": [
        ("us-gaap", "LongTermDebtNoncurrent"),
        ("us-gaap", "LongTermDebt"),
    ],
    "operating_lease_liability": [
        ("us-gaap", "OperatingLeaseLiabilityNoncurrent"),
    ],
    "operating_lease_liability_current": [
        ("us-gaap", "OperatingLeaseLiabilityCurrent"),
    ],
    "finance_lease_liability": [
        ("us-gaap", "FinanceLeaseLiabilityNoncurrent"),
    ],
    "finance_lease_liability_current": [
        ("us-gaap", "FinanceLeaseLiabilityCurrent"),
    ],
    "shares_outstanding": [
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
    ],
    "shares_diluted_wavg": [
        ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    ],
}

FLOW_ITEMS = {"revenue", "operating_income", "net_income", "shares_diluted_wavg"}


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        import gzip

        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def resolve_cik(identifier):
    """Return (cik_int, ticker, name). Identifier may be a ticker or a CIK."""
    if identifier.isdigit():
        return int(identifier), None, None
    data = get_json("https://www.sec.gov/files/company_tickers.json")
    for row in data.values():
        if row["ticker"].upper() == identifier.upper():
            return int(row["cik_str"]), row["ticker"], row["title"]
    raise SystemExit(f"FETCH FAILED: ticker not found in EDGAR map: {identifier}")


def pick_fact(facts, taxonomy, concept, form_prefix, year, flow):
    """Pick the best fact for one concept from a companyfacts payload."""
    units = facts.get("facts", {}).get(taxonomy, {}).get(concept, {}).get("units", {})
    if not units:
        return None
    # Prefer USD for money, shares for share counts; else first unit.
    unit = None
    for pref in ("USD", "shares"):
        if pref in units:
            unit = pref
            break
    if unit is None:
        unit = next(iter(units))
    quarterly = bool(form_prefix) and form_prefix.startswith("10-Q")
    cands = []
    for f in units[unit]:
        form = f.get("form", "")
        if form_prefix and not form.startswith(form_prefix):
            continue
        end = f.get("end")
        if not end:
            continue
        if flow:
            start = f.get("start")
            if not start:
                continue
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if quarterly:
                # 10-Q flows are YTD cumulatives (Q3 ~270 days) alongside
                # single quarters (~90 days); the 10-K full-year window
                # would reject them all (CRWD 10-Q revenue/OI/NI were
                # null for this reason, not only the concept gap).
                if not (60 <= days <= 400):
                    continue
            elif not (300 <= days <= 400):
                continue
        if year and int(end[:4]) != year:
            continue
        cands.append(f)
    if not cands:
        return None
    # Latest filed wins (restatements supersede), then latest period end.
    # For 10-Q flows, ties (same filing, same period end) break toward
    # the longest duration so the YTD cumulative beats the single
    # quarter — the cumulative-basis convention used across the skill.
    if quarterly and flow:
        cands.sort(key=lambda f: (f.get("filed", ""), f["end"],
                                  (date.fromisoformat(f["end"])
                                   - date.fromisoformat(f["start"])).days),
                   reverse=True)
    else:
        cands.sort(key=lambda f: (f.get("filed", ""), f["end"]), reverse=True)
    f = cands[0]
    return {
        "value": f["val"],
        "unit": unit,
        "form": f.get("form"),
        "period_end": f["end"],
        "period_start": f.get("start"),
        "filed": f.get("filed"),
        "concept": concept,
        "taxonomy": taxonomy,
        "accession": f.get("accn"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identifier", nargs="?", help="Ticker (MSFT) or CIK number")
    parser.add_argument("--cik", type=int, default=None, help="CIK (overrides identifier)")
    parser.add_argument("--year", type=int, default=None,
                        help="Fiscal period-end year to select (default: latest 10-K year)")
    parser.add_argument("--form", default="10-K", help="Form prefix to match (default 10-K; use 10-Q for quarterly)")
    args = parser.parse_args()

    if args.cik:
        cik, ticker, name = args.cik, None, None
    elif args.identifier:
        cik, ticker, name = resolve_cik(args.identifier)
    else:
        parser.error("give a ticker or --cik")

    cik10 = f"{cik:010d}"
    try:
        facts = get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json")
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1

    form_prefix = args.form.rstrip("/A") if args.form.endswith("/A") else args.form
    items = {}
    for item, concepts in CONCEPTS.items():
        got = None
        for taxonomy, concept in concepts:
            got = pick_fact(facts, taxonomy, concept, form_prefix, args.year,
                            flow=item in FLOW_ITEMS)
            if got:
                break
        items[item] = got

    # Derived totals (only from fetched components; null when incomplete).
    def val(key):
        return items[key]["value"] if items.get(key) else None

    dc, ltd = val("debt_current"), val("long_term_debt")
    items["total_debt"] = (
        {"value": (dc or 0) + (ltd or 0), "unit": "USD",
         "note": "derived: debt_current + long_term_debt from fetched facts",
         "components": ["debt_current", "long_term_debt"]}
        if (dc is not None or ltd is not None) else None
    )
    lease_parts = [val(k) for k in ("operating_lease_liability",
                                    "operating_lease_liability_current",
                                    "finance_lease_liability",
                                    "finance_lease_liability_current")]
    items["lease_liabilities_total"] = (
        {"value": sum(p for p in lease_parts if p is not None), "unit": "USD",
         "note": "derived: operating + finance lease liabilities (current + noncurrent) from fetched facts",
         "components_present": [k for k, p in zip(
             ("operating_lease_liability", "operating_lease_liability_current",
              "finance_lease_liability", "finance_lease_liability_current"),
             lease_parts) if p is not None]}
        if any(p is not None for p in lease_parts) else None
    )

    out = {
        "company": facts.get("entityName") or name,
        "cik": cik,
        "ticker": ticker or (args.identifier.upper() if args.identifier and not args.identifier.isdigit() else None),
        "items": items,
        "source": f"SEC EDGAR data.sec.gov companyfacts CIK{cik10} (fetched via edgar_fetch.py)",
    }
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
