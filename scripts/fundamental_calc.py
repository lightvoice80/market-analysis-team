#!/usr/bin/env python3
"""Fundamental statement diagnostics for the Market Analysis Team skill.

Takes annual (plus optionally one latest-quarter) statement items in the
JSON shape our fetchers emit (dart_web_fetch.py / edgar_fetch.py style:
each period carries an `items` dict of raw filing values) and computes
statement-level diagnostics — margins, DuPont, ROIC, cash quality,
working-capital cycle, Altman Z'', Piotroski F — every value derived
from filing actuals with the formula named in the output.

Self-implemented textbook formulas; standard library only.

Input JSON:
{
  "company": "...", "ticker": "...", "currency": "KRW|USD",
  "periods": [                      # annual periods, oldest -> newest
    {"label": "FY2024", "period_end": "2024-12-31",
     "items": {revenue, cost_of_revenue, gross_profit, operating_income,
               ebitda, depreciation_amortization, pretax_income,
               income_tax_expense, net_income, operating_cash_flow,
               capex, total_assets, total_liabilities, total_equity,
               current_assets, current_liabilities, cash_and_equivalents,
               short_term_investments, total_debt, receivables,
               inventory, payables, retained_earnings, sbc,
               shares_outstanding, shares_diluted_wavg, dividends_paid}},
    ...],
  "latest_quarter": {same shape} | null
}

Conventions (stated in the output as well):
- capex / dividends_paid / buybacks are taken as positive amounts
  (absolute values are applied to whatever sign the fetcher emitted).
- Averages (DuPont, accrual ratio) use the mean of the current and
  prior year-end balances; the first period therefore has no DuPont.
- ROIC = NOPAT / invested capital, where NOPAT = operating_income x
  (1 - effective tax rate), the effective tax rate is
  income_tax_expense / pretax_income clamped to [0%, 35%] (implied as
  (pretax - net_income) / pretax when no tax line is given, and labeled
  as implied), and invested capital = total_debt + total_equity
  (year-end, interest-bearing debt as supplied in total_debt).
- EBITDA is used only when supplied (or operating_income + D&A when
  both are present); it is never reconstructed from partial D&A lines.
- FCF = operating_cash_flow - capex. FCF conversion is FCF / EBITDA
  when EBITDA exists, otherwise FCF / operating_cash_flow, and the
  output labels which denominator was used.
- CCC uses year-end balances: DSO = receivables / revenue x 365,
  DIO = inventory / cost_of_revenue x 365, DPO = payables /
  cost_of_revenue x 365. Any missing leg makes CCC null, not partial.
- Altman Z'' (non-manufacturer variant) =
  6.56 x (working capital / total assets) + 3.26 x (retained earnings
  / total assets) + 6.72 x (EBIT / total assets) + 1.05 x (book equity
  / total liabilities); EBIT is operating income as supplied.
  Zones: > 2.60 safe, 1.10-2.60 grey, < 1.10 distress.
- Piotroski F-score: the standard 9 signals on the two most recent
  annual periods (needs shares_outstanding for the issuance signal;
  shares_diluted_wavg is accepted as a labeled proxy).

Missing inputs produce null plus a reason string — never an estimate.

Usage:
  python3 fundamental_calc.py input.json [--md]
Prints JSON; with --md also prints markdown tables after the JSON.
"""

import json
import sys


def g(items, key):
    v = items.get(key)
    return v if isinstance(v, (int, float)) else None


def div(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def pct(x):
    return None if x is None else round(x * 100, 2)


def period_diag(cur, prev):
    """Diagnostics for one annual period; prev may be None."""
    it = cur["items"]
    pit = prev["items"] if prev else {}
    out = {"label": cur["label"], "period_end": cur.get("period_end")}
    notes = {}

    rev = g(it, "revenue")
    gp = g(it, "gross_profit")
    if gp is None and rev is not None and g(it, "cost_of_revenue") is not None:
        gp = rev - g(it, "cost_of_revenue")
    oi = g(it, "operating_income")
    ebitda = g(it, "ebitda")
    if ebitda is None and oi is not None and g(it, "depreciation_amortization") is not None:
        ebitda = oi + g(it, "depreciation_amortization")
    ni = g(it, "net_income")
    ocf = g(it, "operating_cash_flow")
    capex = g(it, "capex")
    capex = abs(capex) if capex is not None else None
    ta = g(it, "total_assets")
    te = g(it, "total_equity")
    tl = g(it, "total_liabilities")

    out["margins_pct"] = {
        "gross": pct(div(gp, rev)),
        "operating": pct(div(oi, rev)),
        "ebitda": pct(div(ebitda, rev)),
        "net": pct(div(ni, rev)),
    }
    if ebitda is None:
        notes["ebitda"] = "no EBITDA supplied and no single D&A line — not reconstructed"

    # --- DuPont 3-factor on averages -------------------------------------
    if prev and None not in (ni, rev, ta, te,
                             g(pit, "total_assets"), g(pit, "total_equity")):
        avg_ta = (ta + g(pit, "total_assets")) / 2
        avg_te = (te + g(pit, "total_equity")) / 2
        margin = div(ni, rev)
        turnover = div(rev, avg_ta)
        leverage = div(avg_ta, avg_te)
        out["dupont"] = {
            "formula": "ROE = (NI/revenue) x (revenue/avg assets) x (avg assets/avg equity)",
            "net_margin": round(margin, 4) if margin is not None else None,
            "asset_turnover": round(turnover, 4) if turnover is not None else None,
            "leverage": round(leverage, 4) if leverage is not None else None,
            "roe_pct": pct(margin * turnover * leverage)
            if None not in (margin, turnover, leverage) else None,
        }
    else:
        out["dupont"] = None
        notes["dupont"] = "needs prior-year assets/equity for averages"

    # --- ROIC -------------------------------------------------------------
    tax_rate = None
    tax_basis = None
    pretax = g(it, "pretax_income")
    tax = g(it, "income_tax_expense")
    if tax is not None and pretax:
        tax_rate = tax / pretax
        tax_basis = "reported income_tax_expense / pretax_income"
    elif pretax and ni is not None:
        tax_rate = (pretax - ni) / pretax
        tax_basis = "implied: (pretax - net_income) / pretax"
    if tax_rate is not None:
        tax_rate = min(max(tax_rate, 0.0), 0.35)
    debt = g(it, "total_debt")
    if oi is not None and tax_rate is not None and debt is not None and te is not None:
        nopat = oi * (1 - tax_rate)
        ic = debt + te
        out["roic"] = {
            "formula": "NOPAT / (total_debt + total_equity), year-end",
            "tax_rate_used_pct": pct(tax_rate),
            "tax_basis": tax_basis,
            "roic_pct": pct(div(nopat, ic)),
        }
    else:
        out["roic"] = None
        notes["roic"] = "needs operating income, a tax basis, total_debt and equity"

    # --- Cash quality -------------------------------------------------------
    fcf = None
    if ocf is not None and capex is not None:
        fcf = ocf - capex
    conv = None
    conv_label = None
    if fcf is not None and ebitda:
        conv, conv_label = div(fcf, ebitda), "FCF / EBITDA"
    elif fcf is not None and ocf:
        conv, conv_label = div(fcf, ocf), "FCF / operating cash flow (EBITDA unavailable)"
    avg_ta = None
    if prev and ta is not None and g(pit, "total_assets") is not None:
        avg_ta = (ta + g(pit, "total_assets")) / 2
    out["cash_quality"] = {
        "fcf": fcf,
        "ocf_to_ni": round(div(ocf, ni), 3) if div(ocf, ni) is not None else None,
        "accrual_ratio_pct": pct(div(ni - ocf, avg_ta))
        if ni is not None and ocf is not None and avg_ta else None,
        "accrual_formula": "(net income - operating cash flow) / average total assets",
        "fcf_conversion": round(conv, 3) if conv is not None else None,
        "fcf_conversion_basis": conv_label,
        "fcf_margin_pct": pct(div(fcf, rev)),
    }
    if out["cash_quality"]["accrual_ratio_pct"] is None:
        notes["accrual_ratio"] = "needs prior-year total assets for the average"

    # --- SBC ----------------------------------------------------------------
    sbc = g(it, "sbc")
    out["sbc_pct_revenue"] = pct(div(sbc, rev))
    dil = g(it, "shares_diluted_wavg")
    pdil = g(pit, "shares_diluted_wavg") if prev else None
    out["diluted_share_growth_pct"] = pct(div(dil - pdil, pdil)) if dil and pdil else None

    # --- Working capital cycle ------------------------------------------------
    dso = div(g(it, "receivables"), rev)
    dio = div(g(it, "inventory"), g(it, "cost_of_revenue"))
    dpo = div(g(it, "payables"), g(it, "cost_of_revenue"))
    out["ccc_days"] = {
        "dso": round(dso * 365, 1) if dso is not None else None,
        "dio": round(dio * 365, 1) if dio is not None else None,
        "dpo": round(dpo * 365, 1) if dpo is not None else None,
        "ccc": round((dso + dio - dpo) * 365, 1)
        if None not in (dso, dio, dpo) else None,
        "basis": "year-end balances",
    }
    if out["ccc_days"]["ccc"] is None:
        notes["ccc"] = "a CCC leg is missing (receivables/inventory/payables/cost)"

    # --- Capex intensity -------------------------------------------------------
    da = g(it, "depreciation_amortization")
    out["capex_intensity"] = {
        "capex_to_revenue_pct": pct(div(capex, rev)),
        "capex_to_da": round(div(capex, da), 3) if div(capex, da) is not None else None,
    }

    # --- Net cash ----------------------------------------------------------------
    cash = g(it, "cash_and_equivalents")
    sti = g(it, "short_term_investments") or 0
    if cash is not None and debt is not None:
        out["net_cash"] = cash + sti - debt
    else:
        out["net_cash"] = None
        notes["net_cash"] = "needs cash and total_debt"

    # --- Altman Z'' -----------------------------------------------------------------
    ca, cl = g(it, "current_assets"), g(it, "current_liabilities")
    re_ = g(it, "retained_earnings")
    if None not in (ca, cl, ta, re_, oi, te, tl) and ta and tl:
        z = (6.56 * (ca - cl) / ta + 3.26 * re_ / ta
             + 6.72 * oi / ta + 1.05 * te / tl)
        out["altman_z_double_prime"] = {
            "score": round(z, 2),
            "variant": "Z'' (non-manufacturer): 6.56 WC/TA + 3.26 RE/TA + 6.72 EBIT/TA + 1.05 BVE/TL; EBIT = operating income",
            "zone": "safe" if z > 2.60 else ("grey" if z >= 1.10 else "distress"),
        }
    else:
        out["altman_z_double_prime"] = None
        notes["altman"] = "needs current assets/liabilities, retained earnings, EBIT, equity, liabilities"

    out["notes"] = notes
    return out


def piotroski(cur, prev):
    """9-signal F-score on the two most recent annuals."""
    if prev is None:
        return None, "needs two annual periods"
    c, p = cur["items"], prev["items"]
    sig = {}

    def avg_ta(it, pit):
        a, b = g(it, "total_assets"), g(pit, "total_assets")
        return (a + b) / 2 if a is not None and b is not None else g(it, "total_assets")

    roa_c = div(g(c, "net_income"), avg_ta(c, p))
    roa_p = div(g(p, "net_income"), g(p, "total_assets"))
    sig["roa_positive"] = None if roa_c is None else int(roa_c > 0)
    ocf = g(c, "operating_cash_flow")
    sig["ocf_positive"] = None if ocf is None else int(ocf > 0)
    sig["roa_improving"] = None if None in (roa_c, roa_p) else int(roa_c > roa_p)
    sig["accrual_ocf_above_ni"] = (
        None if ocf is None or g(c, "net_income") is None
        else int(ocf > g(c, "net_income")))
    lev_c = div(g(c, "total_debt"), avg_ta(c, p))
    lev_p = div(g(p, "total_debt"), g(p, "total_assets"))
    sig["leverage_falling"] = None if None in (lev_c, lev_p) else int(lev_c < lev_p)
    cr_c = div(g(c, "current_assets"), g(c, "current_liabilities"))
    cr_p = div(g(p, "current_assets"), g(p, "current_liabilities"))
    sig["liquidity_improving"] = None if None in (cr_c, cr_p) else int(cr_c > cr_p)
    sh_c = g(c, "shares_outstanding") or g(c, "shares_diluted_wavg")
    sh_p = g(p, "shares_outstanding") or g(p, "shares_diluted_wavg")
    sig["no_new_share_issuance"] = (
        None if None in (sh_c, sh_p) else int(sh_c <= sh_p))
    if sig["no_new_share_issuance"] is not None and g(c, "shares_outstanding") is None:
        sig["no_new_share_issuance_basis"] = "diluted weighted-average shares (proxy)"
    gm_c = div(g(c, "gross_profit"), g(c, "revenue"))
    if gm_c is None and g(c, "revenue") and g(c, "cost_of_revenue") is not None:
        gm_c = (g(c, "revenue") - g(c, "cost_of_revenue")) / g(c, "revenue")
    gm_p = div(g(p, "gross_profit"), g(p, "revenue"))
    if gm_p is None and g(p, "revenue") and g(p, "cost_of_revenue") is not None:
        gm_p = (g(p, "revenue") - g(p, "cost_of_revenue")) / g(p, "revenue")
    sig["gross_margin_improving"] = None if None in (gm_c, gm_p) else int(gm_c > gm_p)
    at_c = div(g(c, "revenue"), avg_ta(c, p))
    at_p = div(g(p, "revenue"), g(p, "total_assets"))
    sig["asset_turnover_improving"] = None if None in (at_c, at_p) else int(at_c > at_p)

    scored = [v for v in sig.values() if isinstance(v, int)]
    return {
        "signals": sig,
        "score": sum(scored),
        "signals_scored": len(scored),
        "note": "signals that could not be computed are null and excluded from the denominator",
    }, None


def main():
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
    periods = data["periods"]
    diags = []
    for i, per in enumerate(periods):
        diags.append(period_diag(per, periods[i - 1] if i else None))
    f, ferr = piotroski(periods[-1], periods[-2] if len(periods) > 1 else None)
    result = {
        "company": data.get("company"),
        "ticker": data.get("ticker"),
        "currency": data.get("currency"),
        "diagnostics": diags,
        "piotroski_latest": f if f else {"score": None, "reason": ferr},
        "definitions": {
            "roic": "NOPAT/(total_debt+total_equity); NOPAT = operating income x (1 - effective tax rate clamped to [0,35%])",
            "fcf": "operating cash flow - capex (absolute)",
            "accrual_ratio": "(net income - operating cash flow) / average total assets",
            "altman": "Z'' non-manufacturer variant (book equity; zones 2.60 / 1.10)",
            "ccc": "year-end balances, 365-day year",
        },
    }
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if "--md" in sys.argv:
        print("\n<!-- MARKDOWN -->\n")
        print("| 기간 | 매출총이익률 | 영업이익률 | EBITDA마진 | 순이익률 | ROE (DuPont) | ROIC | OCF/NI | 발생액비율 | FCF전환 | SBC/매출 | CCC (일) | 순현금 | Z'' |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for d in diags:
            m = d["margins_pct"]
            z = d["altman_z_double_prime"]
            print("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                d["label"],
                m["gross"], m["operating"], m["ebitda"], m["net"],
                d["dupont"]["roe_pct"] if d["dupont"] else None,
                d["roic"]["roic_pct"] if d["roic"] else None,
                d["cash_quality"]["ocf_to_ni"],
                d["cash_quality"]["accrual_ratio_pct"],
                d["cash_quality"]["fcf_conversion"],
                d["sbc_pct_revenue"],
                d["ccc_days"]["ccc"],
                d["net_cash"],
                z["score"] if z else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
