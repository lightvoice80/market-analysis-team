#!/usr/bin/env python3
"""Build a single-stock valuation model workbook + summary JSON. (v2)

Implements the modeling layer of the Market Analysis Team skill
(see modeling-layer-design.md). Every derived value in the workbook is a
live Excel formula; Python only replicates the same math for the summary
JSON and for verification.

Usage:
    python3 model_build.py input.json --out workbook.xlsx --summary summary.json

Input JSON schema (all money values in raw currency units):
{
  "company": str, "ticker": str, "currency": str, "tier": 1|2,
  "current_price": {"value": float, "as_of": str, "source": str},
  "shares_outstanding": {"value": float, "as_of": str, "source": str},
  "preferred": {                                        // optional; REQUIRED when
                                                        // preferred shares are outstanding
     "shares": float,                                   // preferred shares outstanding
     "price": {"value": float, "as_of": str, "source": str},  // optional — see below
     "price_basis": str                                 // e.g. "latest close, same date as current_price"
  },
  "net_cash": {"value": float, "source": str},          // negative = net debt
  "base_year": {"label": "FY2025",
                "revenue": {"value": float, "source": str, "as_of": str},
                "operating_income": {"value": float, "source": str}  // optional
               },
  "drivers": [{"name": str, "share": float}],           // shares sum to 1.0
  "scenarios": {                                        // bull/base/bear
     "bull": {"probability": 0.25,
              "drivers": {"<driver name>": {"growth": [g1, g2, g3]}
                          // OR {"volume_growth": [...], "price_growth": [...]}
                          //    -> growth derived: (1+v)(1+p)-1   [v2, upgrade 2]
                         },
              "operating_margin": [m1, m2, m3],
              "fcf_margin": [f1, f2, f3],
              "da_pct_revenue": 0.07,
              "exit_ps": 1.6, "exit_ev_ebitda": 9.0},     // ev/ebitda optional
     "base": {...}, "bear": {...}},
  "valuation": {"wacc": 0.09, "terminal_growth": 0.025},
  "sensitivity": {"rev_deltas": [...], "mult_deltas": [...]},   // optional
  "consensus_proxy": {...} | null,
  "invalidation": str,
  "assumptions": [{"item": str, "value": str, "basis": str, "confidence": str}],

  // ---- v2 optional blocks (absent = exact v1 behaviour) ----
  "quarterly": {                                        // [v2, upgrade 1a]
     "year_index": 0,                                   // forecast year detailed
     "actual_quarters": [{"label": "1Q26", "revenue": float, "source": str}, ...],
     "estimate_quarter_label": "4Q26"                   // residual = annual - actuals
     // optional explicit: "estimate_quarter_by_scenario": {"bull": v, "base": v, "bear": v}
  },
  "balance_sheet": {                                    // [v2, upgrade 1b]
     "opening_cash": float, "opening_debt": float,
     "opening_nwc": float,                              // informational
     "wc_pct_revenue": float,                           // dWC_y = pct * (rev_y - rev_{y-1})
     "tax_rate": float,
     "interest_rate_cash": float, "interest_rate_debt": float,
     "capex_pct_revenue": [c1, c2, c3],                 // or "capex": [abs, ...]
     "da_pct_revenue": [d1, d2, d3],                    // optional, overrides scenario da
     "dividends": [v1, v2, v3], "buybacks": [v1, v2, v3],
     "buyback_price": float,                            // default: current price
     "sbc": [s1, s2, s3],                               // optional: stock-based comp, absolute
     "sbc_pct_revenue": [p1, p2, p3],                   // optional: SBC as % of revenue
     "share_issuance_pct": [i1, i2, i3]                 // optional: net new shares issued
                                                        // per year, % of opening share count
  },
  // SBC may also be set per scenario (scenarios.<s>.sbc / .sbc_pct_revenue);
  // resolution mirrors da_pct_revenue: balance_sheet-level wins over
  // scenario-level, absolute values win over % of revenue.
  "fade": {                                             // [v2, upgrade 3]
     "years": 5,
     "normalized_growth": float,
     "normalized_fcf_margin": float,                    // default for all scenarios
     "normalized_fcf_margin_by_scenario": {"bull": f, "base": f, "bear": f}  // optional
  },
  "monte_carlo": {                                      // optional supplement
     "enabled": true, "trials": 10000, "seed": 42       // fixed seed = reproducible
  }
}

With the balance-sheet block present, FCF is built from components
(after-tax operating income + D&A - capex - change in working capital)
instead of the fcf_margin shortcut, cash and share count roll forward,
and per-share targets use the rolled exit-year share count.

SBC convention (added 2026-12-03, from the CRWD live run): for
SBC-heavy issuers the component build above silently understated cash
FCF (CRWD: ~15% modeled vs ~30% actual cash generation) because it had
no stock-based-compensation add-back, and the share roll-forward only
supported decreases while SBC issuance grows the count (~+2%/yr for
CRWD). With the optional sbc line present, the component build is
    FCF = after-tax operating income + D&A + SBC - capex - dWC
and with share_issuance_pct present the share roll is
    shares_y = shares_{y-1} + issuance - buyback cancellations.
The convention that keeps this honest: the SBC add-back pairs with
GAAP operating margins (SBC already expensed inside operating income).
Cash FCF includes the add-back; the dilution it causes is charged
through the share roll-forward — never both ignored, never
double-counted. If the scenario operating margins are non-GAAP (SBC
excluded), do NOT enable the sbc line (that would double-count); use
the share-issuance roll alone and state the margin basis explicitly.
Absent both fields, behaviour is exactly the pre-patch behaviour.

Preferred-share convention (added 2026-12-03): when the input carries a
"preferred" block, every method first produces a TOTAL equity value and
the preferred claim is taken out before dividing by common shares:
    common target = (total equity value - preferred shares x pref price)
                    / common shares          [treatment: "market_value"]
The preferred is carried at its market value, not as an equal claimant:
preferred stock trades at its own price (usually a discount to common),
and that market price is what a common holder's residual claim actually
gives up. If the block has no price, the builder falls back to treating
preferred as an equal claimant — target = total equity value /
(common shares + preferred shares) — and flags the fallback loudly
(summary key "preferred_treatment": "equal_claim_fallback", plus a
warning row on the assumptions sheet). The summary also reports
"targets_pre_preferred" (the old common-only division) alongside the
official post-treatment "targets". Without a "preferred" block the
behaviour is exactly the pre-2026-12-03 behaviour.

Net-cash convention (fixed 2026-12-03): the EV/EBITDA method, like the
DCF methods, uses the OPENING (valuation-date) net cash — the standard
analyst convention for forward-multiple targets:
    EV target = (exit EBITDA x exit multiple + opening net cash) / shares
The exit-year rolled net cash stays visible on the BS roll-forward sheet
but is NOT added in the EV method: adding undiscounted exit cash on top
of exit EV double-counts the cash the exit multiple already prices.
For transparency the summary also reports what the retired convention
(exit net cash, undiscounted) would have given, under the key
"old_convention_ev_ebitda". Without a balance-sheet block, opening and
exit net cash are both the net_cash input, so the two conventions agree.

Monte Carlo supplement (optional "monte_carlo" block, trial-adopted
2026-12-03): when enabled, every scenario-driven driver (driver growth —
or volume/price components separately — operating and FCF margins,
D&A rate, exit multiples, fade normalized margin) is sampled per
forecast year from a triangular distribution whose min/mode/max are the
bear/base/bull values (base clamped into the bear-bull range), and each
trial is priced with the SAME replica math as the deterministic build
(the per-path math lives in _paths/_bs_roll/_targets for exactly this
reason). The summary gains a "monte_carlo" section (per-method
P10/P25/P50/P75/P90, mean, stdev, P(target < reference price), the
discrete three-scenario downside probability as a cross-check, and a
skew warning when a method's MC P50 deviates >25% from its
probability-weighted headline) and the workbook gains a "Monte Carlo"
sheet of simulation values (not formulas). Fixed seed -> reproducible.
Known limitation: drivers and years are sampled INDEPENDENTLY (no
cross-driver or cross-year correlation), so the tails are indicative,
not a true joint distribution. The layer is a supplement for
uncertainty language only: it never changes the headline targets, the
blended/anchor ranges, or any gate. Absent or disabled, outputs are
identical to the pre-MC builder.

Quality gates (enforced):
  - scenario probabilities must sum to 1.0 (else exit non-zero, no outputs)
  - driver shares must sum to 1.0
  - DCF terminal-value share > 80% -> warning flag in summary + assumptions
    sheet; when the fade block is present the gate applies to the faded DCF
  - balance-sheet check (roll-forward identity) must be 0 when BS present
  - quarterly sum must tie to the annual build (check row; 0 in residual mode)
  - actuals (base-year figures, price, shares, net cash) are input constants,
    never formulas
"""

import argparse
import datetime
import json
import sys

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

SCEN = ["bull", "base", "bear"]
SCEN_KR = {"bull": "Bull (강세)", "base": "Base (기본)", "bear": "Bear (약세)"}
ERROR_LITERALS = {"#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#N/A", "#NUM!", "#NULL!"}
BOLD = Font(bold=True)
FMT_NUM = "#,##0"
FMT_DEC = "#,##0.00"
FMT_PCT = "0.0%"

BS_SHEET = "재무상태표·자본롤포워드"
Q_SHEET = "분기 빌드"
# BS sheet input-cell layout (fixed so the IS sheet can reference it early)
BS_CASH, BS_DEBT, BS_NWC, BS_WCPCT, BS_TAX, BS_RCASH, BS_RDEBT, BS_BBPRICE = 4, 5, 6, 7, 8, 9, 10, 11
BS_DIV_ROW, BS_BB_ROW = 12, 13
BS_ISS_ROW = 14  # share-issuance % input row (written only when present)


def fail(msg):
    print(f"MODEL BUILD FAILED: {msg}", file=sys.stderr)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input")
    ap.add_argument("--out", required=True)
    ap.add_argument("--summary", required=True)
    args = ap.parse_args()

    with open(args.input, encoding="utf-8") as fh:
        inp = json.load(fh)

    tier = int(inp.get("tier", 2))
    scen_in = inp["scenarios"]
    # ---- quality gate: probabilities sum to 100% ----
    prob_sum = sum(float(scen_in[s]["probability"]) for s in SCEN)
    if abs(prob_sum - 1.0) > 1e-9:
        return fail(f"scenario probabilities sum to {prob_sum:.4f}, must be 1.0 (100%)")
    drivers = inp["drivers"]
    share_sum = sum(float(d["share"]) for d in drivers)
    if abs(share_sum - 1.0) > 1e-9:
        return fail(f"driver shares sum to {share_sum:.4f}, must be 1.0")
    n_years = len(scen_in["base"]["operating_margin"])
    for s in SCEN:
        if len(scen_in[s]["operating_margin"]) != n_years or len(scen_in[s]["fcf_margin"]) != n_years:
            return fail(f"scenario {s}: margin paths must all have {n_years} years")
        for d in drivers:
            spec = scen_in[s]["drivers"][d["name"]]
            if "growth" in spec:
                if len(spec["growth"]) != n_years:
                    return fail(f"scenario {s} driver {d['name']}: growth path must have {n_years} years")
            elif "volume_growth" in spec and "price_growth" in spec:
                if len(spec["volume_growth"]) != n_years or len(spec["price_growth"]) != n_years:
                    return fail(f"scenario {s} driver {d['name']}: component paths must have {n_years} years")
            else:
                return fail(f"scenario {s} driver {d['name']}: needs 'growth' or volume/price components")

    wacc = float(inp["valuation"]["wacc"])
    tg = float(inp["valuation"]["terminal_growth"])
    if not wacc > tg:
        return fail("WACC must exceed terminal growth for DCF")

    base_rev = float(inp["base_year"]["revenue"]["value"])
    shares = float(inp["shares_outstanding"]["value"])
    net_cash = float(inp["net_cash"]["value"])
    price = float(inp["current_price"]["value"])

    # ---- preferred shares (optional block; absent = pre-existing behaviour) ----
    pref = inp.get("preferred")
    pref_shares = float(pref["shares"]) if pref else 0.0
    pref_price = None
    if pref and pref.get("price") and pref["price"].get("value") is not None:
        pref_price = float(pref["price"]["value"])
    if pref and pref_price is not None:
        pref_treatment = "market_value"
        pref_value = pref_shares * pref_price
    elif pref:
        pref_treatment = "equal_claim_fallback"
        pref_value = None
    else:
        pref_treatment = None
        pref_value = None

    def apply_pref_val(equity_value, shr):
        """Total equity value -> per-common-share target under the preferred
        treatment, given the (possibly rolled) common share count."""
        if pref_treatment == "market_value":
            return (equity_value - pref_value) / shr
        if pref_treatment == "equal_claim_fallback":
            return equity_value / (shr + pref_shares)
        return equity_value / shr

    def apply_pref(equity_value, s):
        return apply_pref_val(equity_value, shares_val[s])

    # ---- v2 blocks ----
    bs = inp.get("balance_sheet") if tier == 2 else None
    fade = inp.get("fade") if tier == 2 else None
    qtr = inp.get("quarterly")
    if bs:
        for key in ("dividends", "buybacks"):
            if len(bs.get(key, [])) != n_years:
                return fail(f"balance_sheet.{key} must have {n_years} years")
        if "capex" in bs and len(bs["capex"]) != n_years:
            return fail("balance_sheet.capex must have n_years entries")
        if "capex_pct_revenue" in bs and len(bs["capex_pct_revenue"]) != n_years:
            return fail("balance_sheet.capex_pct_revenue must have n_years entries")
        for key in ("sbc", "sbc_pct_revenue", "share_issuance_pct"):
            if key in bs and len(bs[key]) != n_years:
                return fail(f"balance_sheet.{key} must have {n_years} entries")
    for s in SCEN:
        for key in ("sbc", "sbc_pct_revenue"):
            if key in scen_in[s] and len(scen_in[s][key]) != n_years:
                return fail(f"scenario {s}: {key} must have {n_years} entries")

    # effective driver growth (upgrade 2: components derive growth)
    eff_growth = {}   # eff_growth[scen][driver_name] = [g1..gn]
    comp_drivers = set()
    for s in SCEN:
        eff_growth[s] = {}
        for d in drivers:
            spec = scen_in[s]["drivers"][d["name"]]
            if "growth" in spec:
                eff_growth[s][d["name"]] = [float(x) for x in spec["growth"]]
            else:
                comp_drivers.add(d["name"])
                eff_growth[s][d["name"]] = [
                    (1.0 + float(v)) * (1.0 + float(p)) - 1.0
                    for v, p in zip(spec["volume_growth"], spec["price_growth"])]

    # ================= Python replication of the model math =================
    # The per-path math lives in _paths / _bs_roll / _targets so the Monte
    # Carlo layer further down reuses exactly the same code — one
    # implementation, no divergent copy of the formulas.
    da_paths = {}
    for s in SCEN:
        if bs and bs.get("da_pct_revenue"):
            da_paths[s] = [float(x) for x in bs["da_pct_revenue"]]
        else:
            da_paths[s] = [float(scen_in[s].get("da_pct_revenue", 0.0))] * n_years

    def _paths(growth_map, opm, fcfm, da_path):
        """One revenue path -> (revenue, operating income, EBITDA, FCF at
        the fcf_margin shortcut). growth_map: driver name -> growth list."""
        totals = []
        for yi in range(n_years):
            tot = 0.0
            for d in drivers:
                r = base_rev * float(d["share"])
                for k in range(yi + 1):
                    r *= 1.0 + growth_map[d["name"]][k]
                tot += r
            totals.append(tot)
        op = [totals[i] * float(opm[i]) for i in range(n_years)]
        eb = [op[i] + totals[i] * da_path[i] for i in range(n_years)]
        fm = [totals[i] * float(fcfm[i]) for i in range(n_years)]
        return totals, op, eb, fm

    rev = {}
    opinc = {}
    ebitda = {}
    fcf_margin_based = {}
    for s in SCEN:
        sc = scen_in[s]
        rev[s], opinc[s], ebitda[s], fcf_margin_based[s] = _paths(
            eff_growth[s], sc["operating_margin"], sc["fcf_margin"], da_paths[s])

    # SBC / share-issuance resolution (2026-12-03 patch; absent = None =
    # pre-patch behaviour). Mirrors the da_pct_revenue pattern:
    # balance_sheet-level wins over scenario-level, absolute over %.
    sbc_abs_paths = {s: None for s in SCEN}   # absolute SBC per scenario-year
    sbc_pct_eff = {s: None for s in SCEN}     # effective % of revenue (MC scaling)
    sbc_src = {s: None for s in SCEN}         # "abs" | "pct" | None per scenario
    sbc_present = False
    iss_pct = None
    if bs:
        if bs.get("share_issuance_pct") is not None:
            iss_pct = [float(x) for x in bs["share_issuance_pct"]]
        for s in SCEN:
            abs_v = pct_v = None
            if bs.get("sbc") is not None:
                abs_v, sbc_src[s] = [float(x) for x in bs["sbc"]], "abs"
            elif bs.get("sbc_pct_revenue") is not None:
                pct_v, sbc_src[s] = [float(x) for x in bs["sbc_pct_revenue"]], "pct"
            elif scen_in[s].get("sbc") is not None:
                abs_v, sbc_src[s] = [float(x) for x in scen_in[s]["sbc"]], "abs"
            elif scen_in[s].get("sbc_pct_revenue") is not None:
                pct_v, sbc_src[s] = [float(x) for x in scen_in[s]["sbc_pct_revenue"]], "pct"
            if pct_v is not None:
                abs_v = [rev[s][yi] * pct_v[yi] for yi in range(n_years)]
                sbc_pct_eff[s] = pct_v
            elif abs_v is not None:
                sbc_pct_eff[s] = [abs_v[yi] / rev[s][yi] if rev[s][yi] else 0.0
                                  for yi in range(n_years)]
            sbc_abs_paths[s] = abs_v
            sbc_present = sbc_present or abs_v is not None

    # balance-sheet replication (upgrade 1b)
    bs_py = None
    _bs_roll = None
    fcf = {s: list(fcf_margin_based[s]) for s in SCEN}
    if bs:
        tax = float(bs.get("tax_rate", 0.0))
        wc_pct = float(bs.get("wc_pct_revenue", 0.0))
        r_cash = float(bs.get("interest_rate_cash", 0.0))
        r_debt = float(bs.get("interest_rate_debt", 0.0))
        bb_price = float(bs.get("buyback_price", price))
        open_cash = float(bs["opening_cash"])
        open_debt = float(bs["opening_debt"])

        def _bs_roll(rev_p, opinc_p, da_path, sbc_abs=None, sbc_pct=None,
                     iss_pct_p=None):
            """One path -> (component-built FCF list, roll-forward dict).
            sbc_abs/sbc_pct: the SBC add-back for this path (absolute
            values win); iss_pct_p: net new issuance per year as a
            fraction of the opening share count. All optional — absent
            means zero, i.e. the pre-patch mechanics."""
            cash = open_cash
            shr = shares
            cash_path, shr_path, fcf_bs, sbc_used = [], [], [], []
            prev_rev = base_rev
            for yi in range(n_years):
                capex = (float(bs["capex"][yi]) if "capex" in bs
                         else rev_p[yi] * float(bs["capex_pct_revenue"][yi]))
                dwc = wc_pct * (rev_p[yi] - prev_rev)
                prev_rev = rev_p[yi]
                if sbc_abs is not None:
                    sbc_y = float(sbc_abs[yi])
                elif sbc_pct is not None:
                    sbc_y = rev_p[yi] * float(sbc_pct[yi])
                else:
                    sbc_y = 0.0
                sbc_used.append(sbc_y)
                f = (opinc_p[yi] * (1.0 - tax) + rev_p[yi] * da_path[yi]
                     + sbc_y - capex - dwc)
                fcf_bs.append(f)
                net_int = cash * r_cash - open_debt * r_debt
                cash = cash + f - float(bs["dividends"][yi]) - float(bs["buybacks"][yi]) + net_int
                issued = shr * float(iss_pct_p[yi]) if iss_pct_p is not None else 0.0
                shr = shr + issued - float(bs["buybacks"][yi]) / bb_price
                cash_path.append(cash)
                shr_path.append(shr)
            return fcf_bs, {
                "exit_net_cash": cash_path[-1] - open_debt,
                "opening_net_cash": open_cash - open_debt,
                "exit_shares": shr_path[-1],
                "cash_path": cash_path, "shares_path": shr_path,
                "sbc_path": sbc_used,
                "balance_check": (cash_path[-1] - open_debt) - (
                    (open_cash - open_debt) + sum(fcf_bs)
                    - sum(float(x) for x in bs["dividends"]) - sum(float(x) for x in bs["buybacks"])
                    + sum((cash_path[i - 1] if i else open_cash) * r_cash - open_debt * r_debt
                          for i in range(n_years))),
            }

        bs_py = {}
        for s in SCEN:
            fcf[s], bs_py[s] = _bs_roll(rev[s], opinc[s], da_paths[s],
                                        sbc_abs=sbc_abs_paths[s],
                                        iss_pct_p=iss_pct)

    shares_val = {s: (bs_py[s]["exit_shares"] if bs_py else shares) for s in SCEN}
    # EV/EBITDA net-cash convention (fixed 2026-12-03): OPENING net cash.
    # opening_net_cash is scenario-independent (open_cash - open_debt).
    opening_nc = bs_py["base"]["opening_net_cash"] if bs_py else net_cash
    netcash_ev = {s: opening_nc for s in SCEN}
    netcash_ev_old = {s: (bs_py[s]["exit_net_cash"] if bs_py else net_cash) for s in SCEN}
    netcash_dcf = opening_nc  # same for all scenarios

    def _targets(rev_p, ebitda_p, fcf_p, exit_ps_v, exit_ev_v, shr_val,
                 nc_ev, nc_ev_old, nc_dcf, m_norm):
        """One path -> per-method per-share targets (post- and pre-preferred
        treatment) plus DCF diagnostics. m_norm is the fade normalized FCF
        margin for this path (None when the fade block is inactive)."""
        out = {}
        eq_ps = rev_p[-1] * exit_ps_v
        out["ps_pre"] = eq_ps / shr_val
        out["ps"] = apply_pref_val(eq_ps, shr_val)
        if exit_ev_v is not None:
            ev = ebitda_p[-1] * exit_ev_v
            out["ev_pre"] = (ev + nc_ev) / shr_val
            out["ev"] = apply_pref_val(ev + nc_ev, shr_val)
            out["ev_old_pre"] = (ev + nc_ev_old) / shr_val
            out["ev_old"] = apply_pref_val(ev + nc_ev_old, shr_val)
        else:
            out["ev"] = out["ev_old"] = out["ev_pre"] = out["ev_old_pre"] = None
        pv_fcf = sum(fcf_p[i] / (1 + wacc) ** (i + 1) for i in range(n_years))
        tv = fcf_p[-1] * (1 + tg) / (wacc - tg)
        pv_tv = tv / (1 + wacc) ** n_years
        out["tv_share"] = pv_tv / (pv_fcf + pv_tv) if (pv_fcf + pv_tv) else 0.0
        eq_dcf = pv_fcf + pv_tv + nc_dcf
        out["dcf_pre"] = eq_dcf / shr_val if tier == 2 else None
        out["dcf"] = apply_pref_val(eq_dcf, shr_val) if tier == 2 else None
        out["faded"] = out["faded_pre"] = out["faded_tv_share"] = None
        out["faded_pv_fcf"] = out["faded_pv_tv"] = None
        if fade and tier == 2:
            f_years = int(fade.get("years", 5))
            g_norm = float(fade["normalized_growth"])
            g_exit = rev_p[-1] / rev_p[-2] - 1.0 if n_years >= 2 else 0.0
            m_exit = fcf_p[-1] / rev_p[-1]
            pv = sum(fcf_p[i] / (1 + wacc) ** (i + 1) for i in range(n_years))
            r_k = rev_p[-1]
            fcf_last = fcf_p[-1]
            for k in range(1, f_years + 1):
                frac = k / f_years
                g_k = g_exit + (g_norm - g_exit) * frac
                m_k = m_exit + (m_norm - m_exit) * frac
                r_k = r_k * (1.0 + g_k)
                fcf_last = r_k * m_k
                pv += fcf_last / (1 + wacc) ** (n_years + k)
            tv_f = fcf_last * (1 + tg) / (wacc - tg)
            pv_tv_f = tv_f / (1 + wacc) ** (n_years + f_years)
            out["faded_pv_fcf"] = pv
            out["faded_pv_tv"] = pv_tv_f
            out["faded_tv_share"] = pv_tv_f / (pv + pv_tv_f) if (pv + pv_tv_f) else 0.0
            out["faded_pre"] = (pv + pv_tv_f + nc_dcf) / shr_val
            out["faded"] = apply_pref_val(pv + pv_tv_f + nc_dcf, shr_val)
        return out

    mult_target, ev_target, ev_target_old, dcf_target, tv_share = {}, {}, {}, {}, {}
    mult_target_pre, ev_target_pre, ev_target_old_pre, dcf_target_pre = {}, {}, {}, {}
    faded = None
    if fade and tier == 2:
        faded = {"years": int(fade.get("years", 5)), "targets": {}, "tv_share": {},
                 "pv_fcf_all": {}, "pv_tv": {}, "targets_pre": {}}
    for s in SCEN:
        sc = scen_in[s]
        m_norm = None
        if faded:
            m_norm = float(fade.get("normalized_fcf_margin_by_scenario", {}).get(
                s, fade["normalized_fcf_margin"]))
        t = _targets(rev[s], ebitda[s], fcf[s], float(sc["exit_ps"]),
                     (float(sc["exit_ev_ebitda"]) if sc.get("exit_ev_ebitda") else None),
                     shares_val[s], netcash_ev[s], netcash_ev_old[s], netcash_dcf, m_norm)
        mult_target[s] = t["ps"]
        mult_target_pre[s] = t["ps_pre"]
        ev_target[s] = t["ev"]
        ev_target_pre[s] = t["ev_pre"]
        ev_target_old[s] = t["ev_old"]
        ev_target_old_pre[s] = t["ev_old_pre"]
        tv_share[s] = t["tv_share"]
        dcf_target[s] = t["dcf"]
        dcf_target_pre[s] = t["dcf_pre"]
        if faded:
            faded["targets"][s] = t["faded"]
            faded["targets_pre"][s] = t["faded_pre"]
            faded["tv_share"][s] = t["faded_tv_share"]
            faded["pv_fcf_all"][s] = t["faded_pv_fcf"]
            faded["pv_tv"][s] = t["faded_pv_tv"]

    # quarterly replication (upgrade 1a)
    qtr_py = None
    if qtr:
        yi_q = int(qtr.get("year_index", 0))
        actual_sum = sum(float(q["revenue"]) for q in qtr.get("actual_quarters", []))
        qtr_py = {"year_index": yi_q, "actual_sum": actual_sum, "tie_diff": {}, "q_estimate": {}}
        explicit = qtr.get("estimate_quarter_by_scenario")
        for s in SCEN:
            q_est = float(explicit[s]) if explicit else rev[s][yi_q] - actual_sum
            qtr_py["q_estimate"][s] = q_est
            qtr_py["tie_diff"][s] = (actual_sum + q_est) - rev[s][yi_q]

    def wavg(d):
        return sum(float(scen_in[s]["probability"]) * d[s] for s in SCEN if d[s] is not None)

    w_mult = wavg(mult_target)
    w_ev = wavg(ev_target) if any(v is not None for v in ev_target.values()) else None
    w_ev_old = wavg(ev_target_old) if any(v is not None for v in ev_target_old.values()) else None
    w_dcf = wavg(dcf_target) if tier == 2 else None
    w_faded = wavg(faded["targets"]) if faded else None
    w_mult_pre = wavg(mult_target_pre)
    w_ev_pre = wavg(ev_target_pre) if any(v is not None for v in ev_target_pre.values()) else None
    w_ev_old_pre = wavg(ev_target_old_pre) if any(v is not None for v in ev_target_old_pre.values()) else None
    w_dcf_pre = wavg(dcf_target_pre) if tier == 2 else None
    w_faded_pre = wavg(faded["targets_pre"]) if faded else None
    weighted_candidates = [v for v in [w_mult, w_ev, w_dcf] if v is not None]
    blended_range = [min(weighted_candidates), max(weighted_candidates)]
    blended_faded = None
    if faded:
        cand = [v for v in [w_mult, w_ev, w_faded] if v is not None]
        blended_faded = [min(cand), max(cand)]
    spread_pct = None
    if w_mult and w_dcf:
        spread_pct = abs(w_mult - w_dcf) / ((w_mult + w_dcf) / 2) * 100.0
    spread_faded_pct = None
    if w_mult and w_faded:
        spread_faded_pct = abs(w_mult - w_faded) / ((w_mult + w_faded) / 2) * 100.0

    base_ps = float(scen_in["base"]["exit_ps"])
    implied_exit_rev = price * shares / base_ps
    implied_cagr = (implied_exit_rev / base_rev) ** (1.0 / n_years) - 1.0
    implied_pos = None
    if rev["bull"][-1] != rev["bear"][-1]:
        implied_pos = (implied_exit_rev - rev["bear"][-1]) / (rev["bull"][-1] - rev["bear"][-1])

    if faded:
        tv_warn_primary = {s: bool(faded["tv_share"][s] > 0.80) for s in SCEN}
    else:
        tv_warn_primary = {s: bool(tv_share[s] > 0.80) for s in SCEN}
    flags = {
        "probabilities_sum_to_100pct": True,
        "driver_shares_sum_to_1": True,
        "terminal_value_share_gt_80pct": tv_warn_primary,
        "terminal_value_warning": any(tv_warn_primary.values()),
        "terminal_value_share_gt_80pct_old_dcf": {s: bool(tv_share[s] > 0.80) for s in SCEN} if tier == 2 else None,
        "terminal_value_share_gt_80pct_faded_dcf": ({s: bool(faded["tv_share"][s] > 0.80) for s in SCEN} if faded else None),
        "methods_spread_gt_30pct": bool(spread_pct is not None and spread_pct > 30.0),
        "balance_sheet_check_zero": (all(abs(bs_py[s]["balance_check"]) < 1.0 for s in SCEN) if bs_py else None),
        "quarterly_ties_to_annual": (all(abs(qtr_py["tie_diff"][s]) < 1.0 for s in SCEN) if qtr_py else None),
        "consensus_proxy": "present" if inp.get("consensus_proxy") else "missing_soften_conclusion_one_notch",
        "tier": tier,
    }
    if pref:
        flags["preferred_treatment"] = pref_treatment

    # ================= Monte Carlo distribution layer (optional) =================
    # Supplement only: each scenario-driven driver is sampled from a
    # triangular distribution (bear=min, base=mode, bull=max) per forecast
    # year and priced through _paths/_bs_roll/_targets — the same replica
    # math as the deterministic build above. Headline targets, blended
    # ranges and gates are NOT touched by this layer.
    mc_cfg = inp.get("monte_carlo") or {}
    mc_py = None
    if mc_cfg.get("enabled"):
        import time as _time
        _t0 = _time.perf_counter()
        trials = int(mc_cfg.get("trials", 10000))
        seed = int(mc_cfg.get("seed", 42))
        ref_in = inp.get("reference_price")
        if isinstance(ref_in, dict):
            ref_price = float(ref_in["value"])
        elif ref_in is not None:
            ref_price = float(ref_in)
        else:
            ref_price = price
        try:
            import numpy as _np
            _rng = _np.random.default_rng(seed)
            _engine = "numpy"

            def _draw(lo, mode, hi, n):
                if hi - lo <= 0.0:
                    return [float(mode)] * n
                return _rng.triangular(lo, mode, hi, size=n).tolist()
        except Exception:
            import random as _random
            _rng = _random.Random(seed)
            _engine = "stdlib"

            def _draw(lo, mode, hi, n):
                if hi - lo <= 0.0:
                    return [float(mode)] * n
                return [_rng.triangular(lo, hi, mode) for _ in range(n)]

        def _tri(vals):
            """{scen: value} -> (lo, mode, hi); base is the mode, clamped
            into the [bear, bull] span (a scenario triple need not be
            monotonic for every driver, e.g. component volume paths)."""
            allv = [float(vals[s]) for s in SCEN]
            bv = float(vals["base"])
            lo, hi = min(allv), max(allv)
            return lo, min(max(bv, lo), hi), hi

        # --- draw every parameter up front, in a fixed order (seeded) ---
        drv_draws = {}
        for d in drivers:
            nm = d["name"]
            base_spec = scen_in["base"]["drivers"][nm]
            if "growth" in base_spec:
                per_year = []
                for yi in range(n_years):
                    lo, mode, hi = _tri({s: scen_in[s]["drivers"][nm]["growth"][yi] for s in SCEN})
                    per_year.append(_draw(lo, mode, hi, trials))
                drv_draws[nm] = {"growth": per_year}
            else:
                entry = {}
                for comp in ("volume_growth", "price_growth"):
                    per_year = []
                    for yi in range(n_years):
                        lo, mode, hi = _tri({s: scen_in[s]["drivers"][nm][comp][yi] for s in SCEN})
                        per_year.append(_draw(lo, mode, hi, trials))
                    entry[comp] = per_year
                drv_draws[nm] = entry
        opm_draws, fcfm_draws = [], []
        for yi in range(n_years):
            lo, mode, hi = _tri({s: scen_in[s]["operating_margin"][yi] for s in SCEN})
            opm_draws.append(_draw(lo, mode, hi, trials))
            lo, mode, hi = _tri({s: scen_in[s]["fcf_margin"][yi] for s in SCEN})
            fcfm_draws.append(_draw(lo, mode, hi, trials))
        fixed_da = ([float(x) for x in bs["da_pct_revenue"]]
                    if (bs and bs.get("da_pct_revenue")) else None)
        da_draws = None
        if fixed_da is None:
            lo, mode, hi = _tri({s: scen_in[s].get("da_pct_revenue", 0.0) for s in SCEN})
            da_draws = _draw(lo, mode, hi, trials)
        lo, mode, hi = _tri({s: scen_in[s]["exit_ps"] for s in SCEN})
        ps_draws = _draw(lo, mode, hi, trials)
        ev_draws = None
        if all(scen_in[s].get("exit_ev_ebitda") for s in SCEN):
            lo, mode, hi = _tri({s: scen_in[s]["exit_ev_ebitda"] for s in SCEN})
            ev_draws = _draw(lo, mode, hi, trials)
        mnorm_draws, mnorm_fixed = None, None
        if fade and tier == 2:
            by_s = fade.get("normalized_fcf_margin_by_scenario")
            if by_s:
                lo, mode, hi = _tri({s: by_s.get(s, fade["normalized_fcf_margin"]) for s in SCEN})
                mnorm_draws = _draw(lo, mode, hi, trials)
            else:
                mnorm_fixed = float(fade["normalized_fcf_margin"])

        # --- run the trials through the same replica math ---
        samples = {"ps_multiple": [], "ev_ebitda": [], "dcf": [], "dcf_faded": []}
        for t in range(trials):
            growth_map = {}
            for d in drivers:
                nm = d["name"]
                ent = drv_draws[nm]
                if "growth" in ent:
                    growth_map[nm] = [ent["growth"][yi][t] for yi in range(n_years)]
                else:
                    growth_map[nm] = [
                        (1.0 + ent["volume_growth"][yi][t]) * (1.0 + ent["price_growth"][yi][t]) - 1.0
                        for yi in range(n_years)]
            da_p = fixed_da if fixed_da is not None else [da_draws[t]] * n_years
            rev_p, opinc_p, ebitda_p, fcf_mb_p = _paths(
                growth_map,
                [opm_draws[yi][t] for yi in range(n_years)],
                [fcfm_draws[yi][t] for yi in range(n_years)],
                da_p)
            if bs:
                # MC trials price SBC off the base scenario's effective
                # % of revenue (scales with the sampled revenue path)
                # and reuse the deterministic issuance path.
                fcf_p, bs_t = _bs_roll(rev_p, opinc_p, da_p,
                                       sbc_pct=sbc_pct_eff["base"],
                                       iss_pct_p=iss_pct)
                shr_t = bs_t["exit_shares"]
                nc_old_t = bs_t["exit_net_cash"]
            else:
                fcf_p = fcf_mb_p
                shr_t = shares
                nc_old_t = net_cash
            m_norm_t = None
            if fade and tier == 2:
                m_norm_t = mnorm_draws[t] if mnorm_draws is not None else mnorm_fixed
            tt = _targets(rev_p, ebitda_p, fcf_p, ps_draws[t],
                          (ev_draws[t] if ev_draws is not None else None),
                          shr_t, opening_nc, nc_old_t, netcash_dcf, m_norm_t)
            samples["ps_multiple"].append(tt["ps"])
            if tt["ev"] is not None:
                samples["ev_ebitda"].append(tt["ev"])
            if tt["dcf"] is not None:
                samples["dcf"].append(tt["dcf"])
            if tt["faded"] is not None:
                samples["dcf_faded"].append(tt["faded"])

        def _stats(arr):
            a = sorted(arr)
            n = len(a)
            mean = sum(a) / n
            var = sum((x - mean) ** 2 for x in a) / n

            def pct(q):
                if n == 1:
                    return a[0]
                rank = (q / 100.0) * (n - 1)
                lo_i = int(rank)
                frac = rank - lo_i
                if lo_i + 1 >= n:
                    return a[-1]
                return a[lo_i] + frac * (a[lo_i + 1] - a[lo_i])

            return {"p10": pct(10), "p25": pct(25), "p50": pct(50), "p75": pct(75),
                    "p90": pct(90), "mean": mean, "stdev": var ** 0.5,
                    "prob_below_reference": sum(1 for x in a if x < ref_price) / n,
                    "prob_below_current": sum(1 for x in a if x < price) / n}

        disc_targets = {"ps_multiple": mult_target, "ev_ebitda": ev_target,
                        "dcf": dcf_target,
                        "dcf_faded": (faded["targets"] if faded else None)}
        headlines = {"ps_multiple": w_mult, "ev_ebitda": w_ev,
                     "dcf": w_dcf, "dcf_faded": w_faded}
        methods_mc = {}
        mc_warnings = []
        for mk in ("ps_multiple", "ev_ebitda", "dcf", "dcf_faded"):
            arr = samples[mk]
            if not arr:
                continue
            st = _stats(arr)
            dt = disc_targets[mk]
            disc = None
            if dt is not None:
                disc = sum(float(scen_in[s]["probability"]) for s in SCEN
                           if dt[s] is not None and dt[s] < ref_price)
            entry = {
                "p10": st["p10"], "p25": st["p25"], "p50": st["p50"],
                "p75": st["p75"], "p90": st["p90"],
                "mean": st["mean"], "stdev": st["stdev"],
                "prob_below_reference_price": st["prob_below_reference"],
                "discrete_scenario_prob_below_reference": disc,
                "weighted_headline_target": headlines[mk],
            }
            if ref_price != price:
                entry["prob_below_current_price"] = st["prob_below_current"]
            hw = headlines[mk]
            if hw:
                dev = abs(st["p50"] - hw) / abs(hw)
                entry["p50_deviation_from_headline_pct"] = dev * 100.0
                entry["skew_warning"] = bool(dev > 0.25)
                if dev > 0.25:
                    mc_warnings.append(
                        f"{mk}: MC P50 {st['p50']:,.2f} deviates {dev * 100:.1f}% from the "
                        f"probability-weighted headline {hw:,.2f} (>25%) — distribution skew flag")
            methods_mc[mk] = entry
        mc_py = {
            "enabled": True,
            "trials": trials,
            "seed": seed,
            "engine": _engine,
            "sampling": "triangular per driver-year (bear=min, base=mode clamped, bull=max); "
                        "component drivers sample volume and price separately; drivers and "
                        "years sampled independently — no cross-driver or cross-year correlation",
            "reference_price": ref_price,
            "current_price": price,
            "methods": methods_mc,
            "warnings": mc_warnings,
            "runtime_seconds": round(_time.perf_counter() - _t0, 3),
            "note": "Supplement only: headline targets, the blended/anchor ranges and "
                    "rating rules are unchanged. Independent sampling makes the tails "
                    "indicative, not a true joint distribution.",
        }

    # ================= Workbook (all derived values are formulas) =================
    wb = Workbook()

    # ---- Sheet 1: 기초 수치 (actuals = input constants only) ----
    ws = wb.active
    ws.title = "기초 수치"
    ws["A1"] = f"{inp['company']} ({inp['ticker']}) 모델 — 기초 수치"
    ws["A1"].font = BOLD
    ws.append([])
    ws.append(["항목", "값", "단위", "출처", "기준일"])
    for c in ws[3]:
        c.font = BOLD
    cp, so, nc, by = inp["current_price"], inp["shares_outstanding"], inp["net_cash"], inp["base_year"]
    rows_base = [
        ("현재 주가", price, inp["currency"], cp["source"], cp["as_of"]),
        ("발행주식수", shares, "주", so["source"], so["as_of"]),
        ("순현금 (음수=순차입)", net_cash, inp["currency"], nc["source"], nc.get("as_of", "")),
        (f"기준연도 매출 ({by['label']})", base_rev, inp["currency"], by["revenue"]["source"], by["revenue"].get("as_of", "")),
    ]
    if by.get("operating_income"):
        rows_base.append((f"기준연도 영업이익 ({by['label']})", float(by["operating_income"]["value"]),
                          inp["currency"], by["operating_income"]["source"], by["operating_income"].get("as_of", "")))
    rows_base += [
        ("WACC (DCF 할인율)", wacc, "비율", "가정 — 가정과 한계 시트 참조", ""),
        ("영구성장률", tg, "비율", "가정 — 가정과 한계 시트 참조", ""),
    ]
    for r in rows_base:
        ws.append(list(r))
    addr_price = "'기초 수치'!$B$4"
    addr_shares = "'기초 수치'!$B$5"
    addr_netcash = "'기초 수치'!$B$6"
    addr_baserev = "'기초 수치'!$B$7"
    wacc_row = 8 + (1 if by.get("operating_income") else 0)
    addr_wacc = f"'기초 수치'!$B${wacc_row}"
    addr_tg = f"'기초 수치'!$B${wacc_row + 1}"
    for row in ws.iter_rows(min_row=4, max_row=wacc_row + 1, min_col=2, max_col=2):
        for cell in row:
            cell.number_format = FMT_PCT if cell.row >= wacc_row else FMT_NUM
    # preferred-share inputs (constants) + market-value claim (formula)
    pref_shares_addr = pref_value_addr = None
    if pref:
        ws.append(["우선주 주식수", pref_shares, "주", pref.get("shares_source", ""), pref.get("shares_as_of", "")])
        pref_shares_addr = f"'기초 수치'!$B${ws.max_row}"
        ws.cell(row=ws.max_row, column=2).number_format = FMT_NUM
        if pref_price is not None:
            ws.append(["우선주 가격", pref_price, inp["currency"],
                       pref["price"].get("source", ""), pref["price"].get("as_of", "")])
            pref_price_row = ws.max_row
            ws.cell(row=pref_price_row, column=2).number_format = FMT_NUM
            ws.append(["우선주 지분가치 (주식수×가격)",
                       f"={pref_shares_addr}*'기초 수치'!$B${pref_price_row}", inp["currency"],
                       "우선주 처리: 시장가치 기준 — 방법별 총지분가치에서 차감 후 보통주로 나눔", ""])
            pref_value_addr = f"'기초 수치'!$B${ws.max_row}"
            ws.cell(row=ws.max_row, column=2).number_format = FMT_NUM
        ws.append(["우선주 처리 방식", pref_treatment, "",
                   "market_value = 우선주를 시장가격으로 차감 / equal_claim_fallback = 가격 미확보로 동등 청구권 처리 (주의 — 요약 JSON에도 플래그)", ""])
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["D"].width = 70

    # ---- Sheet 2: 드라이버·매출 빌드 ----
    ws2 = wb.create_sheet("드라이버·매출 빌드")
    ws2["A1"] = "드라이버별 매출 빌드 (성장률·비중은 가정 입력, 매출은 전부 수식)"
    ws2["A1"].font = BOLD
    hdr = ["시나리오", "드라이버", "기준 비중"]
    for yi in range(n_years):
        hdr += [f"Y{yi+1} 성장률", f"Y{yi+1} 매출"]
    ws2.append([])
    ws2.append(hdr)
    for c in ws2[3]:
        c.font = BOLD
    driver_total_addr = {}
    driver_row_of = {}   # (scen, driver) -> row in ws2
    r = 4
    for s in SCEN:
        sc = scen_in[s]
        first_row = r
        for d in drivers:
            ws2.cell(row=r, column=1, value=SCEN_KR[s])
            ws2.cell(row=r, column=2, value=d["name"])
            ws2.cell(row=r, column=3, value=float(d["share"])).number_format = FMT_PCT
            driver_row_of[(s, d["name"])] = r
            for yi in range(n_years):
                gcol = 4 + yi * 2
                rcol = 5 + yi * 2
                spec = sc["drivers"][d["name"]]
                gc = ws2.cell(row=r, column=gcol)
                gc.number_format = FMT_PCT
                if "growth" in spec:
                    gc.value = float(spec["growth"][yi])
                # component drivers: growth cell filled later with a formula
                share_ref = f"$C{r}"
                if yi == 0:
                    formula = f"={addr_baserev}*{share_ref}*(1+{get_column_letter(gcol)}{r})"
                else:
                    prev = f"{get_column_letter(rcol - 2)}{r}"
                    formula = f"={prev}*(1+{get_column_letter(gcol)}{r})"
                c = ws2.cell(row=r, column=rcol, value=formula)
                c.number_format = FMT_NUM
            r += 1
        ws2.cell(row=r, column=1, value=SCEN_KR[s]).font = BOLD
        ws2.cell(row=r, column=2, value="합계 매출").font = BOLD
        for yi in range(n_years):
            rcol = 5 + yi * 2
            col = get_column_letter(rcol)
            c = ws2.cell(row=r, column=rcol, value=f"=SUM({col}{first_row}:{col}{r-1})")
            c.number_format = FMT_NUM
            c.font = BOLD
            driver_total_addr[(s, yi)] = f"'드라이버·매출 빌드'!${col}${r}"
        r += 2
    # upgrade 2: price x volume component block; growth cells reference it
    if comp_drivers:
        r += 1
        ws2.cell(row=r, column=1, value="가격×물량 분해 (성장률 = (1+물량)×(1+가격)−1, 수식)").font = BOLD
        r += 1
        ws2.append([])  # keep row alignment simple; header next
        hdr_row = r
        for ci, h in enumerate(["시나리오", "드라이버", "연도", "물량 성장률", "가격 성장률"], start=1):
            c = ws2.cell(row=hdr_row, column=ci, value=h)
            c.font = BOLD
        r += 1
        for s in SCEN:
            for d in drivers:
                if d["name"] not in comp_drivers:
                    continue
                spec = scen_in[s]["drivers"][d["name"]]
                grow_row = driver_row_of[(s, d["name"])]
                for yi in range(n_years):
                    ws2.cell(row=r, column=1, value=SCEN_KR[s])
                    ws2.cell(row=r, column=2, value=d["name"])
                    ws2.cell(row=r, column=3, value=f"Y{yi+1}")
                    ws2.cell(row=r, column=4, value=float(spec["volume_growth"][yi])).number_format = FMT_PCT
                    ws2.cell(row=r, column=5, value=float(spec["price_growth"][yi])).number_format = FMT_PCT
                    gcol = get_column_letter(4 + yi * 2)
                    ws2.cell(row=grow_row, column=4 + yi * 2,
                             value=f"=(1+'드라이버·매출 빌드'!$D${r})*(1+'드라이버·매출 빌드'!$E${r})-1")
                    r += 1

    # ---- Sheet 3: 손익·FCF 빌드 (Tier 2) ----
    is_addr = {}
    fcf_row_label = "FCF"
    if tier == 2:
        ws3 = wb.create_sheet("손익·FCF 빌드")
        ws3["A1"] = "손익·FCF 빌드 (마진은 가정 입력, 금액은 전부 수식)"
        ws3["A1"].font = BOLD
        ws3.append([])
        ws3.append(["시나리오", "항목"] + [f"Y{yi+1}" for yi in range(n_years)])
        for c in ws3[3]:
            c.font = BOLD
        labels = ["매출", "영업이익률", "영업이익", "D&A (매출 대비)", "EBITDA", "FCF 마진", "FCF"]
        if bs:
            labels += ["세후영업이익", "CAPEX (매출 대비)", "CAPEX", "운전자본 변동 ΔWC"]
            if sbc_present:
                labels += ["주식보상비용 SBC (매출 대비)", "주식보상비용 SBC"]
            labels += ["FCF (BS 빌드)"]
            fcf_row_label = "FCF (BS 빌드)"
        tax_ref = f"'{BS_SHEET}'!$B${BS_TAX}"
        wcpct_ref = f"'{BS_SHEET}'!$B${BS_WCPCT}"
        r = 4
        for s in SCEN:
            sc = scen_in[s]
            block = {}
            for lab in labels:
                ws3.cell(row=r, column=1, value=SCEN_KR[s])
                ws3.cell(row=r, column=2, value=lab)
                block[lab] = r
                r += 1
            da_path = ([float(x) for x in bs["da_pct_revenue"]] if bs and bs.get("da_pct_revenue")
                       else [float(sc.get("da_pct_revenue", 0.0))] * n_years)
            for yi in range(n_years):
                col = get_column_letter(3 + yi)
                ws3.cell(row=block["매출"], column=3 + yi, value=f"={driver_total_addr[(s, yi)]}").number_format = FMT_NUM
                ws3.cell(row=block["영업이익률"], column=3 + yi, value=float(sc["operating_margin"][yi])).number_format = FMT_PCT
                ws3.cell(row=block["영업이익"], column=3 + yi,
                         value=f"={col}{block['매출']}*{col}{block['영업이익률']}").number_format = FMT_NUM
                ws3.cell(row=block["D&A (매출 대비)"], column=3 + yi, value=da_path[yi]).number_format = FMT_PCT
                ws3.cell(row=block["EBITDA"], column=3 + yi,
                         value=f"={col}{block['영업이익']}+{col}{block['매출']}*{col}{block['D&A (매출 대비)']}").number_format = FMT_NUM
                ws3.cell(row=block["FCF 마진"], column=3 + yi, value=float(sc["fcf_margin"][yi])).number_format = FMT_PCT
                ws3.cell(row=block["FCF"], column=3 + yi,
                         value=f"={col}{block['매출']}*{col}{block['FCF 마진']}").number_format = FMT_NUM
                if bs:
                    ws3.cell(row=block["세후영업이익"], column=3 + yi,
                             value=f"={col}{block['영업이익']}*(1-{tax_ref})").number_format = FMT_NUM
                    if "capex" in bs:
                        ws3.cell(row=block["CAPEX (매출 대비)"], column=3 + yi,
                                 value=f"={float(bs['capex'][yi])}/{col}{block['매출']}").number_format = FMT_PCT
                        ws3.cell(row=block["CAPEX"], column=3 + yi, value=float(bs["capex"][yi])).number_format = FMT_NUM
                    else:
                        ws3.cell(row=block["CAPEX (매출 대비)"], column=3 + yi,
                                 value=float(bs["capex_pct_revenue"][yi])).number_format = FMT_PCT
                        ws3.cell(row=block["CAPEX"], column=3 + yi,
                                 value=f"={col}{block['매출']}*{col}{block['CAPEX (매출 대비)']}").number_format = FMT_NUM
                    prev_rev = f"{get_column_letter(2 + yi)}{block['매출']}" if yi > 0 else addr_baserev
                    ws3.cell(row=block["운전자본 변동 ΔWC"], column=3 + yi,
                             value=f"={wcpct_ref}*({col}{block['매출']}-{prev_rev})").number_format = FMT_NUM
                    if sbc_present:
                        # Mirror the CAPEX pattern: absolute input -> the
                        # % row is a formula; % input -> the amount row is.
                        if sbc_src[s] == "abs":
                            ws3.cell(row=block["주식보상비용 SBC (매출 대비)"], column=3 + yi,
                                     value=f"={float(sbc_abs_paths[s][yi])}/{col}{block['매출']}").number_format = FMT_PCT
                            ws3.cell(row=block["주식보상비용 SBC"], column=3 + yi,
                                     value=float(sbc_abs_paths[s][yi])).number_format = FMT_NUM
                        else:
                            ws3.cell(row=block["주식보상비용 SBC (매출 대비)"], column=3 + yi,
                                     value=float(sbc_pct_eff[s][yi])).number_format = FMT_PCT
                            ws3.cell(row=block["주식보상비용 SBC"], column=3 + yi,
                                     value=f"={col}{block['매출']}*{col}{block['주식보상비용 SBC (매출 대비)']}").number_format = FMT_NUM
                    fcf_formula = (f"={col}{block['세후영업이익']}+{col}{block['매출']}*{col}{block['D&A (매출 대비)']}"
                                   f"-{col}{block['CAPEX']}-{col}{block['운전자본 변동 ΔWC']}")
                    if sbc_present:
                        fcf_formula += f"+{col}{block['주식보상비용 SBC']}"
                    ws3.cell(row=block["FCF (BS 빌드)"], column=3 + yi,
                             value=fcf_formula).number_format = FMT_NUM
            is_addr[s] = block
            r += 1

    # ---- Sheet 4 (v2): 재무상태표·자본롤포워드 ----
    bs_addr = {}
    if bs:
        wsb = wb.create_sheet(BS_SHEET)
        wsb["A1"] = "재무상태표·자본 롤포워드 (개시 잔고·배당·자사주는 입력, 롤포워드는 전부 수식)"
        wsb["A1"].font = BOLD
        wsb.append([])
        wsb.append(["공통 입력", "값"])
        for c in wsb[3]:
            c.font = BOLD
        inputs_bs = [
            ("개시 현금", float(bs["opening_cash"]), FMT_NUM),
            ("개시 차입금", float(bs["opening_debt"]), FMT_NUM),
            ("개시 순운전자본 (참고)", float(bs.get("opening_nwc", 0.0)), FMT_NUM),
            ("운전자본 매출 비율", float(bs.get("wc_pct_revenue", 0.0)), FMT_PCT),
            ("유효세율", float(bs.get("tax_rate", 0.0)), FMT_PCT),
            ("현금 이자율", float(bs.get("interest_rate_cash", 0.0)), FMT_PCT),
            ("차입 이자율", float(bs.get("interest_rate_debt", 0.0)), FMT_PCT),
            ("자사주 매입 단가", float(bs.get("buyback_price", price)), FMT_NUM),
        ]
        rr = 4
        for lab, val, fmt in inputs_bs:
            wsb.cell(row=rr, column=1, value=lab)
            wsb.cell(row=rr, column=2, value=val).number_format = fmt
            rr += 1
        wsb.cell(row=BS_DIV_ROW, column=1, value="배당 (연도별)").font = BOLD
        wsb.cell(row=BS_BB_ROW, column=1, value="자사주 매입 (연도별)").font = BOLD
        if iss_pct is not None:
            wsb.cell(row=BS_ISS_ROW, column=1, value="신규 발행 비율 (연도별, 기초 주식수 대비)").font = BOLD
        for yi in range(n_years):
            col = 3 + yi
            wsb.cell(row=BS_DIV_ROW, column=col, value=float(bs["dividends"][yi])).number_format = FMT_NUM
            wsb.cell(row=BS_BB_ROW, column=col, value=float(bs["buybacks"][yi])).number_format = FMT_NUM
            if iss_pct is not None:
                wsb.cell(row=BS_ISS_ROW, column=col, value=float(iss_pct[yi])).number_format = FMT_PCT
            wsb.cell(row=3, column=col, value=f"Y{yi+1}").font = BOLD
        cash_ref = f"'{BS_SHEET}'!$B${BS_CASH}"
        debt_ref = f"'{BS_SHEET}'!$B${BS_DEBT}"
        rcash_ref = f"'{BS_SHEET}'!$B${BS_RCASH}"
        rdebt_ref = f"'{BS_SHEET}'!$B${BS_RDEBT}"
        bbprice_ref = f"'{BS_SHEET}'!$B${BS_BBPRICE}"
        r = 15
        wsb.cell(row=r, column=1, value="시나리오별 롤포워드").font = BOLD
        r += 1
        bs_labels = ["기초 현금", "FCF (BS 빌드)", "배당", "자사주 매입", "순이자", "기말 현금",
                     "차입금", "순현금 (기말)", "기초 주식수"]
        if iss_pct is not None:
            bs_labels += ["신규 발행 주식수"]
        bs_labels += ["자사주 소각 주식수", "기말 주식수", "검산 (0이어야 함)"]
        for s in SCEN:
            blk = {}
            for lab in bs_labels:
                wsb.cell(row=r, column=1, value=SCEN_KR[s])
                wsb.cell(row=r, column=2, value=lab)
                blk[lab] = r
                r += 1
            # B column = opening (Y0)
            wsb.cell(row=blk["기초 현금"], column=2, value=f"={cash_ref}").number_format = FMT_NUM
            wsb.cell(row=blk["기말 현금"], column=2, value=f"=B{blk['기초 현금']}").number_format = FMT_NUM
            wsb.cell(row=blk["차입금"], column=2, value=f"={debt_ref}").number_format = FMT_NUM
            wsb.cell(row=blk["순현금 (기말)"], column=2,
                     value=f"=B{blk['기말 현금']}-B{blk['차입금']}").number_format = FMT_NUM
            wsb.cell(row=blk["기초 주식수"], column=2, value=f"={addr_shares}").number_format = FMT_NUM
            if iss_pct is not None:
                wsb.cell(row=blk["신규 발행 주식수"], column=2, value=0).number_format = FMT_NUM
            wsb.cell(row=blk["자사주 소각 주식수"], column=2, value=0).number_format = FMT_NUM
            if iss_pct is not None:
                wsb.cell(row=blk["기말 주식수"], column=2,
                         value=f"=B{blk['기초 주식수']}+B{blk['신규 발행 주식수']}-B{blk['자사주 소각 주식수']}").number_format = FMT_NUM
            else:
                wsb.cell(row=blk["기말 주식수"], column=2,
                         value=f"=B{blk['기초 주식수']}-B{blk['자사주 소각 주식수']}").number_format = FMT_NUM
            for yi in range(n_years):
                ci = 3 + yi
                col = get_column_letter(ci)
                prev = get_column_letter(ci - 1)
                wsb.cell(row=blk["기초 현금"], column=ci, value=f"={prev}{blk['기말 현금']}").number_format = FMT_NUM
                fcf_ref = f"'손익·FCF 빌드'!${col}${is_addr[s]['FCF (BS 빌드)']}"
                wsb.cell(row=blk["FCF (BS 빌드)"], column=ci, value=f"={fcf_ref}").number_format = FMT_NUM
                wsb.cell(row=blk["배당"], column=ci, value=f"={col}${BS_DIV_ROW}").number_format = FMT_NUM
                wsb.cell(row=blk["자사주 매입"], column=ci, value=f"={col}${BS_BB_ROW}").number_format = FMT_NUM
                wsb.cell(row=blk["순이자"], column=ci,
                         value=f"={col}{blk['기초 현금']}*{rcash_ref}-{debt_ref}*{rdebt_ref}").number_format = FMT_NUM
                wsb.cell(row=blk["기말 현금"], column=ci,
                         value=(f"={col}{blk['기초 현금']}+{col}{blk['FCF (BS 빌드)']}-{col}{blk['배당']}"
                                f"-{col}{blk['자사주 매입']}+{col}{blk['순이자']}")).number_format = FMT_NUM
                wsb.cell(row=blk["차입금"], column=ci, value=f"={debt_ref}").number_format = FMT_NUM
                wsb.cell(row=blk["순현금 (기말)"], column=ci,
                         value=f"={col}{blk['기말 현금']}-{col}{blk['차입금']}").number_format = FMT_NUM
                wsb.cell(row=blk["기초 주식수"], column=ci, value=f"={prev}{blk['기말 주식수']}").number_format = FMT_NUM
                if iss_pct is not None:
                    wsb.cell(row=blk["신규 발행 주식수"], column=ci,
                             value=f"={col}{blk['기초 주식수']}*{col}${BS_ISS_ROW}").number_format = FMT_NUM
                wsb.cell(row=blk["자사주 소각 주식수"], column=ci,
                         value=f"={col}{blk['자사주 매입']}/{bbprice_ref}").number_format = FMT_NUM
                if iss_pct is not None:
                    wsb.cell(row=blk["기말 주식수"], column=ci,
                             value=f"={col}{blk['기초 주식수']}+{col}{blk['신규 발행 주식수']}-{col}{blk['자사주 소각 주식수']}").number_format = FMT_NUM
                else:
                    wsb.cell(row=blk["기말 주식수"], column=ci,
                             value=f"={col}{blk['기초 주식수']}-{col}{blk['자사주 소각 주식수']}").number_format = FMT_NUM
            last_col = get_column_letter(3 + n_years - 1)
            first_col = get_column_letter(3)
            chk = (f"={last_col}{blk['순현금 (기말)']}-(( {cash_ref}-{debt_ref})"
                   f"+SUM({first_col}{blk['FCF (BS 빌드)']}:{last_col}{blk['FCF (BS 빌드)']})"
                   f"-SUM({first_col}{blk['배당']}:{last_col}{blk['배당']})"
                   f"-SUM({first_col}{blk['자사주 매입']}:{last_col}{blk['자사주 매입']})"
                   f"+SUM({first_col}{blk['순이자']}:{last_col}{blk['순이자']}))")
            wsb.cell(row=blk["검산 (0이어야 함)"], column=3 + n_years - 1, value=chk).number_format = FMT_NUM
            bs_addr[s] = {
                "netcash_exit": f"'{BS_SHEET}'!${last_col}${blk['순현금 (기말)']}",
                "netcash_open": f"'{BS_SHEET}'!$B${blk['순현금 (기말)']}",
                "shares_exit": f"'{BS_SHEET}'!${last_col}${blk['기말 주식수']}",
                "check": f"'{BS_SHEET}'!${last_col}${blk['검산 (0이어야 함)']}",
            }
            r += 1
        wsb.column_dimensions["A"].width = 14
        wsb.column_dimensions["B"].width = 22

    # valuation share / net-cash references (rolled shares when BS present;
    # EV/EBITDA uses the OPENING net cash — fixed convention, see docstring)
    shares_val_ref = {s: (bs_addr[s]["shares_exit"] if bs else addr_shares) for s in SCEN}

    def pref_wrap(equity_formula, s):
        """Total-equity-value formula -> per-common-share target formula,
        applying the preferred treatment. Without a preferred block this
        returns exactly the pre-existing formula shape."""
        if pref_treatment == "market_value":
            return f"=({equity_formula}-{pref_value_addr})/{shares_val_ref[s]}"
        if pref_treatment == "equal_claim_fallback":
            return f"=({equity_formula})/({shares_val_ref[s]}+{pref_shares_addr})"
        return f"={equity_formula}/{shares_val_ref[s]}"
    netcash_ev_ref = {s: (bs_addr[s]["netcash_open"] if bs else addr_netcash) for s in SCEN}
    netcash_ev_old_ref = {s: (bs_addr[s]["netcash_exit"] if bs else addr_netcash) for s in SCEN}
    netcash_dcf_ref = bs_addr["base"]["netcash_open"] if bs else addr_netcash

    # ---- Sheet (v2): 분기 빌드 ----
    qtr_addr = {}
    if qtr:
        wsq = wb.create_sheet(Q_SHEET)
        wsq["A1"] = "분기 빌드 — 실제 분기는 입력, 추정 분기는 연간 빌드의 잔차(수식). 합계는 연간 빌드와 일치해야 함"
        wsq["A1"].font = BOLD
        wsq.append([])
        wsq.append(["분기/항목", "Bull", "Base", "Bear", "비고"])
        for c in wsq[3]:
            c.font = BOLD
        yi_q = int(qtr.get("year_index", 0))
        first_q_row = wsq.max_row + 1
        for q in qtr.get("actual_quarters", []):
            wsq.append([q["label"] + " (실제)", float(q["revenue"]), float(q["revenue"]), float(q["revenue"]),
                        q.get("source", "")])
            wsq.cell(row=wsq.max_row, column=2).number_format = FMT_NUM
            wsq.cell(row=wsq.max_row, column=3).number_format = FMT_NUM
            wsq.cell(row=wsq.max_row, column=4).number_format = FMT_NUM
        last_q_row = wsq.max_row
        explicit = qtr.get("estimate_quarter_by_scenario")
        est_label = qtr.get("estimate_quarter_label", "추정 분기")
        wsq.append([est_label + " (추정)"] + [
            (float(explicit[s]) if explicit else
             f"={driver_total_addr[(s, yi_q)]}-SUM({get_column_letter(2+i)}{first_q_row}:{get_column_letter(2+i)}{last_q_row})")
            for i, s in enumerate(SCEN)] + ["연간 빌드 잔차 — 가정" if not explicit else "입력 가정"])
        est_row = wsq.max_row
        for ci in range(2, 5):
            wsq.cell(row=est_row, column=ci).number_format = FMT_NUM
        wsq.append(["분기 합계"] + [
            f"=SUM({get_column_letter(2+i)}{first_q_row}:{get_column_letter(2+i)}{est_row})" for i in range(3)] + [""])
        sum_row = wsq.max_row
        for ci in range(2, 5):
            wsq.cell(row=sum_row, column=ci).number_format = FMT_NUM
        wsq.append(["검산: 합계 − 연간 빌드 (0이어야 함)"] + [
            f"={get_column_letter(2+i)}{sum_row}-{driver_total_addr[(s, yi_q)]}" for i, s in enumerate(SCEN)] + [""])
        chk_row = wsq.max_row
        for ci in range(2, 5):
            wsq.cell(row=chk_row, column=ci).number_format = FMT_NUM
        qtr_addr = {"check_row": chk_row, "est_row": est_row}
        wsq.column_dimensions["A"].width = 36
        wsq.column_dimensions["E"].width = 60

    # ---- Sheet: 밸류에이션 ----
    ws4 = wb.create_sheet("밸류에이션")
    ws4["A1"] = "밸류에이션 (확률·멀티플은 입력, 목표가는 전부 수식)"
    ws4["A1"].font = BOLD
    ws4.append([])
    ws4.append(["시나리오", "확률", "Exit P/S", "Exit EV/EBITDA"])
    for c in ws4[3]:
        c.font = BOLD
    for i, s in enumerate(SCEN):
        rr = 4 + i
        ws4.cell(row=rr, column=1, value=SCEN_KR[s])
        ws4.cell(row=rr, column=2, value=float(scen_in[s]["probability"])).number_format = FMT_PCT
        ws4.cell(row=rr, column=3, value=float(scen_in[s]["exit_ps"])).number_format = FMT_DEC
        if scen_in[s].get("exit_ev_ebitda"):
            ws4.cell(row=rr, column=4, value=float(scen_in[s]["exit_ev_ebitda"])).number_format = FMT_DEC
    prob_ref = {s: f"'밸류에이션'!$B${4 + i}" for i, s in enumerate(SCEN)}
    ps_ref = {s: f"'밸류에이션'!$C${4 + i}" for i, s in enumerate(SCEN)}
    evm_ref = {s: f"'밸류에이션'!$D${4 + i}" for i, s in enumerate(SCEN)}

    ws4.append([])
    ws4.append(["항목", "Bull", "Base", "Bear", "확률가중"])
    hrow = ws4.max_row
    for c in ws4[hrow]:
        c.font = BOLD

    def result_row(label, formulas, fmt=FMT_DEC):
        ws4.append([label] + formulas)
        rr = ws4.max_row
        for ci in range(2, 6):
            ws4.cell(row=rr, column=ci).number_format = fmt
        return rr

    def weighted_fix(row):
        ws4.cell(row=row, column=5,
                 value="=" + "+".join(f"{prob_ref[s]}*{get_column_letter(2+i)}{row}" for i, s in enumerate(SCEN)))

    last_col = get_column_letter(3 + n_years - 1)
    exit_rev_row = result_row("Exit 연도 매출",
                              [f"={driver_total_addr[(s, n_years - 1)]}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
    weighted_fix(exit_rev_row)
    mult_row = result_row("멀티플법(P/S) 목표가",
                          [pref_wrap(f"{get_column_letter(2+i)}{exit_rev_row}*{ps_ref[s]}", s) for i, s in enumerate(SCEN)] + ["=0"])
    weighted_fix(mult_row)
    if pref:
        mult_pre_row = result_row("멀티플법(P/S) 목표가 (우선주 반영 전, 참고용)",
                                  [f"={get_column_letter(2+i)}{exit_rev_row}*{ps_ref[s]}/{shares_val_ref[s]}" for i, s in enumerate(SCEN)] + ["=0"])
        weighted_fix(mult_pre_row)
    ev_row = None
    if any(scen_in[s].get("exit_ev_ebitda") for s in SCEN) and tier == 2:
        ev_row = result_row("EV/EBITDA법 목표가 (개시 순현금 기준)",
                            [pref_wrap(f"({f"'손익·FCF 빌드'!${last_col}${is_addr[s]['EBITDA']}"}*{evm_ref[s]}+{netcash_ev_ref[s]})", s) for s in SCEN] + ["=0"])
        weighted_fix(ev_row)
        if pref:
            ev_pre_row = result_row("EV/EBITDA법 목표가 (우선주 반영 전, 참고용)",
                                    [f"=({f"'손익·FCF 빌드'!${last_col}${is_addr[s]['EBITDA']}"}*{evm_ref[s]}+{netcash_ev_ref[s]})/{shares_val_ref[s]}" for s in SCEN] + ["=0"])
            weighted_fix(ev_pre_row)
        # transparency only: the retired convention (exit net cash, undiscounted)
        ev_old_row = result_row("EV/EBITDA법 목표가 (구 컨벤션: Exit 순현금 무할인, 참고용)",
                                [pref_wrap(f"({f"'손익·FCF 빌드'!${last_col}${is_addr[s]['EBITDA']}"}*{evm_ref[s]}+{netcash_ev_old_ref[s]})", s) for s in SCEN] + ["=0"])
        weighted_fix(ev_old_row)
    tvshare_row = None
    dcf_row = None
    if tier == 2:
        pv_fcf_expr, pv_tv_expr = {}, {}
        for s in SCEN:
            blk = is_addr[s]
            pv_fcf_expr[s] = "+".join(
                f"'손익·FCF 빌드'!${get_column_letter(3+yi)}${blk[fcf_row_label]}/(1+{addr_wacc})^{yi+1}" for yi in range(n_years))
            fcf_last = f"'손익·FCF 빌드'!${last_col}${blk[fcf_row_label]}"
            pv_tv_expr[s] = f"({fcf_last}*(1+{addr_tg})/({addr_wacc}-{addr_tg}))/(1+{addr_wacc})^{n_years}"
        pvf_row = result_row("DCF: FCF 현재가치 합", [f"={pv_fcf_expr[s]}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
        weighted_fix(pvf_row)
        pvt_row = result_row("DCF: 터미널가치 현재가치", [f"={pv_tv_expr[s]}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
        weighted_fix(pvt_row)
        tvshare_row = result_row("DCF: 터미널가치 비중",
                                 [f"={get_column_letter(2+i)}{pvt_row}/({get_column_letter(2+i)}{pvf_row}+{get_column_letter(2+i)}{pvt_row})" for i in range(3)] + ["=0"],
                                 fmt=FMT_PCT)
        weighted_fix(tvshare_row)
        dcf_row = result_row("DCF법 목표가",
                             [pref_wrap(f"({get_column_letter(2+i)}{pvf_row}+{get_column_letter(2+i)}{pvt_row}+{netcash_dcf_ref})", s) for i, s in enumerate(SCEN)] + ["=0"])
        weighted_fix(dcf_row)
        if pref:
            dcf_pre_row = result_row("DCF법 목표가 (우선주 반영 전, 참고용)",
                                     [f"=({get_column_letter(2+i)}{pvf_row}+{get_column_letter(2+i)}{pvt_row}+{netcash_dcf_ref})/{shares_val_ref[s]}" for i, s in enumerate(SCEN)] + ["=0"])
            weighted_fix(dcf_pre_row)

        # ---- upgrade 3: cycle-normalization fade DCF ----
        if fade:
            f_years = int(fade.get("years", 5))
            ws4.append([])
            ws4.append(["페이드 DCF 설정 (사이클 정상화)"])
            ws4.cell(row=ws4.max_row, column=1).font = BOLD
            ws4.append(["페이드 연수", f_years])
            fade_years_ref = f"'밸류에이션'!$B${ws4.max_row}"
            ws4.append(["정상화 매출성장률", float(fade["normalized_growth"])])
            ws4.cell(row=ws4.max_row, column=2).number_format = FMT_PCT
            fade_gnorm_ref = f"'밸류에이션'!$B${ws4.max_row}"
            ws4.append(["정상화 FCF 마진", "Bull", "Base", "Bear"])
            for i, s in enumerate(SCEN):
                mv = float(fade.get("normalized_fcf_margin_by_scenario", {}).get(
                    s, fade["normalized_fcf_margin"]))
                ws4.cell(row=ws4.max_row, column=2 + i, value=mv).number_format = FMT_PCT
            fade_mnorm_ref = {s: f"'밸류에이션'!${get_column_letter(2+i)}${ws4.max_row}" for i, s in enumerate(SCEN)}
            ws4.append([])
            ws4.append(["항목", "Bull", "Base", "Bear", "확률가중"])
            for c in ws4[ws4.max_row]:
                c.font = BOLD
            prev_col = get_column_letter(3 + n_years - 2) if n_years >= 2 else None
            exrev_f_row = result_row("페이드: Exit 매출",
                                     [f"='손익·FCF 빌드'!${last_col}${is_addr[s]['매출']}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
            weighted_fix(exrev_f_row)
            exg_row = result_row("페이드: Exit 매출성장률",
                                 [(f"={get_column_letter(2+i)}{exrev_f_row}/'손익·FCF 빌드'!${prev_col}${is_addr[s]['매출']}-1"
                                   if prev_col else "=0") for i, s in enumerate(SCEN)] + ["=0"], fmt=FMT_PCT)
            weighted_fix(exg_row)
            exm_row = result_row("페이드: Exit FCF 마진",
                                 [f"='손익·FCF 빌드'!${last_col}${is_addr[s][fcf_row_label]}/'손익·FCF 빌드'!${last_col}${is_addr[s]['매출']}" for s in SCEN] + ["=0"],
                                 fmt=FMT_PCT)
            weighted_fix(exm_row)
            pvf_f_expr, pvt_f_expr = {}, {}
            for i, s in enumerate(SCEN):
                col = get_column_letter(2 + i)
                rev_e = f"{col}{exrev_f_row}"
                g_e = f"{col}{exg_row}"
                m_e = f"{col}{exm_row}"
                # fade-year FCF present values
                terms = []
                prod = "1"
                for k in range(1, f_years + 1):
                    g_k = f"({g_e}+({fade_gnorm_ref}-{g_e})*{k}/{fade_years_ref})"
                    prod = f"{prod}*(1+{g_k})" if prod != "1" else f"(1+{g_k})"
                    m_k = f"({m_e}+({fade_mnorm_ref[s]}-{m_e})*{k}/{fade_years_ref})"
                    terms.append(f"({rev_e}*{prod}*{m_k})/(1+{addr_wacc})^{n_years + k}")
                pvf_f_expr[s] = pv_fcf_expr[s] + "+" + "+".join(terms)
                m_f = f"({m_e}+({fade_mnorm_ref[s]}-{m_e})*{f_years}/{fade_years_ref})"
                fcf_final = f"({rev_e}*{prod}*{m_f})"
                pvt_f_expr[s] = f"(({fcf_final}*(1+{addr_tg})/({addr_wacc}-{addr_tg})))/(1+{addr_wacc})^{n_years + f_years}"
            pvff_row = result_row("페이드 DCF: FCF 현재가치 (본구간+페이드)",
                                  [f"={pvf_f_expr[s]}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
            weighted_fix(pvff_row)
            pvtf_row = result_row("페이드 DCF: 터미널가치 현재가치",
                                  [f"={pvt_f_expr[s]}" for s in SCEN] + ["=0"], fmt=FMT_NUM)
            weighted_fix(pvtf_row)
            tvf_row = result_row("페이드 DCF: 터미널가치 비중",
                                 [f"={get_column_letter(2+i)}{pvtf_row}/({get_column_letter(2+i)}{pvff_row}+{get_column_letter(2+i)}{pvtf_row})" for i in range(3)] + ["=0"],
                                 fmt=FMT_PCT)
            weighted_fix(tvf_row)
            dcff_row = result_row("페이드 DCF법 목표가",
                                  [pref_wrap(f"({get_column_letter(2+i)}{pvff_row}+{get_column_letter(2+i)}{pvtf_row}+{netcash_dcf_ref})", s) for i, s in enumerate(SCEN)] + ["=0"])
            weighted_fix(dcff_row)
            if pref:
                dcff_pre_row = result_row("페이드 DCF법 목표가 (우선주 반영 전, 참고용)",
                                          [f"=({get_column_letter(2+i)}{pvff_row}+{get_column_letter(2+i)}{pvtf_row}+{netcash_dcf_ref})/{shares_val_ref[s]}" for i, s in enumerate(SCEN)] + ["=0"])
                weighted_fix(dcff_pre_row)
            fade_rows = {"tvshare_row": tvf_row, "dcf_row": dcff_row}
        else:
            fade_rows = None
    else:
        fade_rows = None
    ws4.column_dimensions["A"].width = 28

    # ---- Sheet 5: 역산 ----
    ws5 = wb.create_sheet("역산")
    ws5["A1"] = "역산 — 현재 주가가 내포하는 기대치 (전부 수식)"
    ws5["A1"].font = BOLD
    ws5.append([])
    ws5.append(["항목", "값"])
    for c in ws5[3]:
        c.font = BOLD
    base_ps_ref = ps_ref["base"]
    imp_rows = [
        ("현재 시가총액", f"={addr_price}*{addr_shares}", FMT_NUM),
        (f"내포 Exit 매출 (Base P/S {float(scen_in['base']['exit_ps'])}배 적용)",
         f"=B4/{base_ps_ref}", FMT_NUM),
        ("내포 매출 CAGR (기준연도→Exit 연도)", f"=(B5/{addr_baserev})^(1/{n_years})-1", FMT_PCT),
        ("Base 시나리오 Exit 매출", f"={driver_total_addr[('base', n_years-1)]}", FMT_NUM),
        ("Bear 시나리오 Exit 매출", f"={driver_total_addr[('bear', n_years-1)]}", FMT_NUM),
        ("Bull 시나리오 Exit 매출", f"={driver_total_addr[('bull', n_years-1)]}", FMT_NUM),
        ("내포 위치 (0=Bear, 1=Bull)", f"=(B5-B8)/(B9-B8)", FMT_DEC),
    ]
    for lab, formula, fmt in imp_rows:
        ws5.append([lab, formula])
        ws5.cell(row=ws5.max_row, column=2).number_format = fmt
    ws5.append(["해석", "내포 위치가 0.5 미만이면 현재가는 Base보다 약한 경로를 반영 중이라는 뜻. 단, 멀티플 자체의 적정성은 별도 판단."])
    ws5.column_dimensions["A"].width = 44
    ws5.column_dimensions["B"].width = 26

    # ---- Sheet 6: 민감도 (Tier 2) ----
    if tier == 2:
        ws6 = wb.create_sheet("민감도")
        ws6["A1"] = "민감도 — Base 목표가(P/S법): 행=Exit 매출 변동, 열=Exit P/S 변동 (전부 수식)"
        ws6["A1"].font = BOLD
        sens = inp.get("sensitivity", {"rev_deltas": [-0.10, -0.05, 0.0, 0.05, 0.10],
                                        "mult_deltas": [-0.4, -0.2, 0.0, 0.2, 0.4]})
        ws6.append([])
        ws6.append(["매출 변동 \\ P/S 변동"] + [float(x) for x in sens["mult_deltas"]])
        for c in ws6[3]:
            c.font = BOLD
            if c.column > 1:
                c.number_format = FMT_DEC
        base_exit_rev_ref = driver_total_addr[("base", n_years - 1)]
        for rd in sens["rev_deltas"]:
            ws6.append([float(rd)])
            rr = ws6.max_row
            ws6.cell(row=rr, column=1).number_format = FMT_PCT
            for ci in range(len(sens["mult_deltas"])):
                col = get_column_letter(2 + ci)
                c = ws6.cell(row=rr, column=2 + ci,
                             value=pref_wrap(f"({base_exit_rev_ref}*(1+$A{rr})*({base_ps_ref}+{col}$3))", "base"))
                c.number_format = FMT_NUM
        ws6.column_dimensions["A"].width = 22

    # ---- Sheet 7: 가정과 한계 ----
    ws7 = wb.create_sheet("가정과 한계")
    ws7["A1"] = "가정과 한계 — 전 가정의 근거·신뢰도와 품질 게이트"
    ws7["A1"].font = BOLD
    ws7.append([])
    ws7.append(["항목", "값/가정", "근거", "신뢰도"])
    for c in ws7[3]:
        c.font = BOLD
    for a in inp.get("assumptions", []):
        ws7.append([a.get("item", ""), a.get("value", ""), a.get("basis", ""), a.get("confidence", "")])
    if pref:
        if pref_treatment == "market_value":
            ws7.append(["우선주 처리 (컨벤션)", f"우선주 {pref_shares:,.0f}주 × {pref_price:,.0f} = 지분가치 차감 (market_value)",
                        f"우선주는 시장가격으로 평가해 방법별 총지분가치에서 차감한 뒤 보통주로 나눈다. 가격 출처: {pref['price'].get('source', '')} ({pref['price'].get('as_of', '')}). 가격 기준: {pref.get('price_basis', '')}. 반영 전 목표가는 밸류에이션 시트 참고 행과 요약 JSON의 targets_pre_preferred에 병기", "규칙"])
        else:
            ws7.append(["우선주 처리 (컨벤션) — ⚠ 폴백 발동", f"우선주 {pref_shares:,.0f}주를 동등 청구권으로 처리 (equal_claim_fallback)",
                        "⚠ 우선주 가격을 확보하지 못해 우선주를 보통주와 동등한 청구권으로 간주했다. 우선주는 통상 할인 거래되므로 이 처리는 보통주 목표가를 과소 방향으로 민다. 가격 확보 시 market_value 처리로 재실행할 것", "규칙 (폴백)"])
    ws7.append(["EV/EBITDA법 순현금 기준 (컨벤션)", "개시(평가일) 순현금",
                "전방 멀티플 목표가의 표준 컨벤션. Exit 롤포워드 순현금은 재무상태표 시트에 표시만 하고 EV법에 더하지 않는다 — Exit EV에 Exit 현금을 무할인으로 더하면 이중 계산이 되기 때문 (2026-12-03 수정). 구 컨벤션 값은 밸류에이션 시트 참고 행과 요약 JSON의 old_convention_ev_ebitda에 병기", "규칙"])
    if bs and sbc_present:
        ws7.append(["주식보상비용 SBC 처리 (컨벤션)", "현금 FCF에 환입 + 희석은 주식수 롤포워드로 부과",
                    "SBC는 비현금 비용이라 컴포넌트 FCF (세후영업이익 + D&A + SBC − CAPEX − ΔWC)에 환입한다. 전제: 시나리오 영업이익률이 GAAP 기준 (SBC 차감 후)일 것 — non-GAAP 마진에 환입하면 이중 계산이다. 환입한 SBC의 대가인 희석은 share_issuance_pct의 주식수 롤포워드로 함께 부과한다: 환입만 하고 희석을 빼먹거나, 둘 다 무시하거나, 이중 계산하지 않는다 (2026-12-03 패치)", "규칙"])
    if bs and iss_pct is not None:
        ws7.append(["주식수 롤포워드 (컨벤션)", "기말 주식수 = 기초 + 신규 발행 − 자사주 소각",
                    "신규 발행은 연도별 기초 주식수 × share_issuance_pct (SBC 발행 등). 자사주 매입 소각만 있던 기존 롤포워드는 SBC형 발행자의 주식수 증가를 담지 못해 주당 가치를 과대평가했다 (2026-12-03 패치)", "규칙"])
    ws7.append(["시나리오 확률 합계 (게이트: 100%여야 함)", "=SUM('밸류에이션'!$B$4:$B$6)", "품질 게이트", ""])
    ws7.cell(row=ws7.max_row, column=2).number_format = FMT_PCT
    if tier == 2 and tvshare_row:
        for i, s in enumerate(SCEN):
            col = get_column_letter(2 + i)
            ws7.append([f"터미널가치 비중 (구형 DCF) — {SCEN_KR[s]}", f"='밸류에이션'!{col}{tvshare_row}", "품질 게이트", ""])
            ws7.cell(row=ws7.max_row, column=2).number_format = FMT_PCT
            ws7.append([f"터미널가치 경고 (구형 DCF) — {SCEN_KR[s]}",
                        f"=IF('밸류에이션'!{col}{tvshare_row}>0.8,\"⚠ 경고: 터미널 가치 비중 80% 초과\",\"정상\")",
                        "80% 초과 시 DCF 신뢰도 하향", ""])
    if tier == 2 and fade_rows:
        for i, s in enumerate(SCEN):
            col = get_column_letter(2 + i)
            ws7.append([f"터미널가치 비중 (페이드 DCF, 게이트 적용 대상) — {SCEN_KR[s]}",
                        f"='밸류에이션'!{col}{fade_rows['tvshare_row']}", "품질 게이트 (v2)", ""])
            ws7.cell(row=ws7.max_row, column=2).number_format = FMT_PCT
            ws7.append([f"터미널가치 경고 (페이드 DCF) — {SCEN_KR[s]}",
                        f"=IF('밸류에이션'!{col}{fade_rows['tvshare_row']}>0.8,\"⚠ 경고: 터미널 가치 비중 80% 초과\",\"정상\")",
                        "80% 초과 시 DCF 신뢰도 하향", ""])
    if bs:
        for s in SCEN:
            ws7.append([f"재무상태표 검산 (0이어야 함) — {SCEN_KR[s]}", f"={bs_addr[s]['check']}", "품질 게이트 (v2)", ""])
            ws7.cell(row=ws7.max_row, column=2).number_format = FMT_NUM
    if qtr:
        for i, s in enumerate(SCEN):
            col = get_column_letter(2 + i)
            ws7.append([f"분기 합계 검산 (0이어야 함) — {SCEN_KR[s]}",
                        f"='{Q_SHEET}'!{col}{qtr_addr['check_row']}", "품질 게이트 (v2)", ""])
            ws7.cell(row=ws7.max_row, column=2).number_format = FMT_NUM
    proxy = inp.get("consensus_proxy")
    if proxy:
        ws7.append(["컨센서스 대리값 (실제 컨센서스 아님)", proxy.get("target_price", ""),
                    f"{proxy.get('source','')} / {proxy.get('as_of','')}", "대리값으로 명시"])
    else:
        ws7.append(["컨센서스 대리값", "미확인", "대리값 미확보 — 결론 강도 1단계 하향 (스킬 규칙)", ""])
    ws7.append(["반증 조건", inp.get("invalidation", ""), "", ""])
    ws7.append(["모델의 한계", "목표가는 가정의 산물이다. 모델의 효용은 정확도가 아니라 어느 가정에서 틀릴 수 있는지가 보이는 데 있다.", "설계안 11절", ""])
    ws7.column_dimensions["A"].width = 40
    ws7.column_dimensions["B"].width = 34
    ws7.column_dimensions["C"].width = 60

    # ---- Monte Carlo sheet (simulation VALUES, not formulas) ----
    if mc_py:
        ws7.append(["몬테카를로 분포 (보조 지표)",
                    f"시행 {mc_py['trials']:,}회 · 시드 {mc_py['seed']} · {mc_py['engine']} 삼각분포 샘플링",
                    "헤드라인 목표가·앵커 범위·등급 규칙을 변경하지 않는 불확실성 보조 지표. 드라이버를 연도별·항목별 독립 샘플링(교차 상관 없음)하므로 꼬리는 참고용. 상세 분포는 'Monte Carlo' 시트와 요약 JSON의 monte_carlo 절 참조",
                    "보조"])
        wsm = wb.create_sheet("Monte Carlo")
        wsm["A1"] = "Monte Carlo 분포 — 시뮬레이션 산출값 (라이브 수식이 아님). 헤드라인 목표가를 대체하지 않는 보조 지표"
        wsm["A1"].font = BOLD
        wsm.append([])
        wsm.append(["시행 횟수", mc_py["trials"], "시드", mc_py["seed"], "엔진", mc_py["engine"]])
        wsm.append(["기준가 (reference)", mc_py["reference_price"], "현재가", mc_py["current_price"],
                    "생성일", datetime.date.today().isoformat()])
        for ci in (2, 4):
            wsm.cell(row=wsm.max_row, column=ci).number_format = FMT_NUM
        wsm.append(["한계", "드라이버·연도 독립 샘플링 (교차 상관 없음) — 꼬리는 실제 결합분포보다 넓거나 좁을 수 있음. 삼각분포: Bear=최소, Base=최빈(구간 내로 클램프), Bull=최대. 고정 시드로 재현 가능"])
        wsm.append([])
        wsm.append(["방법", "P10", "P25", "P50", "P75", "P90", "평균", "표준편차",
                    "P(목표가<기준가)", "이산 시나리오 P(<기준가)", "확률가중 헤드라인", "P50 괴리율", "왜도 경고"])
        for c in wsm[wsm.max_row]:
            c.font = BOLD
        MC_LABELS = {"ps_multiple": "멀티플법 (P/S)", "ev_ebitda": "EV/EBITDA법",
                     "dcf": "DCF법 (구형)", "dcf_faded": "페이드 DCF법"}
        for mk in ("ps_multiple", "ev_ebitda", "dcf", "dcf_faded"):
            e = mc_py["methods"].get(mk)
            if not e:
                continue
            wsm.append([MC_LABELS[mk], e["p10"], e["p25"], e["p50"], e["p75"], e["p90"],
                        e["mean"], e["stdev"], e["prob_below_reference_price"],
                        e["discrete_scenario_prob_below_reference"], e["weighted_headline_target"],
                        (e.get("p50_deviation_from_headline_pct", 0.0) / 100.0),
                        ("⚠ 왜도 경고 (P50 괴리 >25%)" if e.get("skew_warning") else "정상")])
            rr = wsm.max_row
            for ci in list(range(2, 9)) + [11]:
                wsm.cell(row=rr, column=ci).number_format = FMT_NUM
            for ci in (9, 10, 12):
                wsm.cell(row=rr, column=ci).number_format = FMT_PCT
        wsm.column_dimensions["A"].width = 20

    wb.save(args.out)

    # ---- verification: scan formulas + error literals ----
    chk = load_workbook(args.out)
    fcount = 0
    ecount = 0
    for sh in chk.worksheets:
        for row in sh.iter_rows():
            for cell in row:
                v = cell.value
                if isinstance(v, str) and v.startswith("="):
                    fcount += 1
                if isinstance(v, str) and v in ERROR_LITERALS:
                    ecount += 1
    if ecount:
        return fail(f"workbook contains {ecount} error-literal cells")

    summary = {
        "company": inp["company"], "ticker": inp["ticker"], "currency": inp["currency"],
        "tier": tier,
        "model_version": 2,
        "current_price": price, "current_price_as_of": cp["as_of"],
        "base_year": by["label"], "base_revenue": base_rev,
        "forecast_exit_revenue": {s: rev[s][-1] for s in SCEN},
        "targets": {
            "ps_multiple": {**{s: mult_target[s] for s in SCEN}, "weighted": w_mult},
            "ev_ebitda": ({**{s: ev_target[s] for s in SCEN}, "weighted": w_ev} if w_ev is not None else None),
            "dcf": ({**{s: dcf_target[s] for s in SCEN}, "weighted": w_dcf} if w_dcf is not None else None),
            "dcf_faded": ({**{s: faded["targets"][s] for s in SCEN}, "weighted": w_faded} if faded else None),
        },
        # EV/EBITDA net-cash basis: opening (valuation-date) — fixed 2026-12-03.
        # old_convention_ev_ebitda = retired treatment (exit net cash, undiscounted),
        # reported for transparency only; never used in ranges or ratings.
        "ev_ebitda_net_cash_basis": "opening",
        "old_convention_ev_ebitda": ({**{s: ev_target_old[s] for s in SCEN}, "weighted": w_ev_old} if w_ev_old is not None else None),
        "blended_weighted_range": blended_range,
        "blended_weighted_range_faded": blended_faded,
        "methods_spread_pct": spread_pct,
        "methods_spread_pct_faded": spread_faded_pct,
        "implied_expectations": {
            "implied_exit_revenue_at_base_ps": implied_exit_rev,
            "implied_revenue_cagr": implied_cagr,
            "position_between_bear_and_bull": implied_pos,
        },
        "terminal_value_share": {s: tv_share[s] for s in SCEN} if tier == 2 else None,
        "terminal_value_share_faded": ({s: faded["tv_share"][s] for s in SCEN} if faded else None),
        "quarterly": ({"year_index": qtr_py["year_index"], "actual_sum": qtr_py["actual_sum"],
                       "estimate_quarter": qtr_py["q_estimate"], "tie_diff": qtr_py["tie_diff"]} if qtr_py else None),
        "balance_sheet": ({s: {"exit_net_cash": bs_py[s]["exit_net_cash"],
                               "opening_net_cash": bs_py[s]["opening_net_cash"],
                               "exit_shares": bs_py[s]["exit_shares"],
                               "balance_check": bs_py[s]["balance_check"]} for s in SCEN} if bs_py else None),
        "quality_gates": flags,
        "verification": {"formula_count": fcount, "error_count": ecount},
        "note": "Test/analysis model output from stated assumptions — not a recommendation.",
    }
    if pref:
        # Preferred-share treatment (2026-12-03): "targets" above are the
        # official POST-treatment values; the pre-treatment (common-only
        # division) values are reported here for transparency.
        summary["model_version"] = 3
        summary["preferred_treatment"] = pref_treatment
        summary["preferred"] = {
            "shares": pref_shares,
            "price": pref_price,
            "price_as_of": (pref["price"].get("as_of") if pref_price is not None else None),
            "price_source": (pref["price"].get("source") if pref_price is not None else None),
            "price_basis": pref.get("price_basis"),
            "equity_value": pref_value,  # null under equal_claim_fallback
            "treatment": pref_treatment,
        }
        summary["targets_pre_preferred"] = {
            "ps_multiple": {**{s: mult_target_pre[s] for s in SCEN}, "weighted": w_mult_pre},
            "ev_ebitda": ({**{s: ev_target_pre[s] for s in SCEN}, "weighted": w_ev_pre} if w_ev_pre is not None else None),
            "ev_ebitda_old_convention": ({**{s: ev_target_old_pre[s] for s in SCEN}, "weighted": w_ev_old_pre} if w_ev_old_pre is not None else None),
            "dcf": ({**{s: dcf_target_pre[s] for s in SCEN}, "weighted": w_dcf_pre} if w_dcf_pre is not None else None),
            "dcf_faded": ({**{s: faded["targets_pre"][s] for s in SCEN}, "weighted": w_faded_pre} if faded else None),
        }
    if bs_py and (sbc_present or iss_pct is not None):
        # SBC / share-issuance extension (2026-12-03 patch). Only written
        # when the new inputs are present — summaries without them stay
        # byte-identical to the pre-patch builder.
        summary["balance_sheet_extensions"] = {
            "sbc_addback_paths": ({s: bs_py[s]["sbc_path"] for s in SCEN}
                                  if sbc_present else None),
            "share_issuance_pct": iss_pct,
            "convention": ("SBC added back in the component FCF build "
                           "(pairs with GAAP operating margins); the "
                           "dilution is charged through the share "
                           "roll-forward (issuance - buyback "
                           "cancellations) — never both ignored, never "
                           "double-counted."),
        }
    if mc_py:
        summary["monte_carlo"] = mc_py
    with open(args.summary, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    print(f"OK {inp['ticker']}: formulas={fcount} errors={ecount} "
          f"weighted P/S={w_mult:,.2f}" + (f" DCF={w_dcf:,.2f}" if w_dcf else "") +
          (f" fadedDCF={w_faded:,.2f}" if w_faded else "") +
          f" blended_range={blended_range[0]:,.2f}~{blended_range[1]:,.2f} {inp['currency']}")
    if mc_py:
        for wmsg in mc_py["warnings"]:
            print(f"MC WARNING: {wmsg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
