#!/usr/bin/env python3
"""expected_return_calc.py — 기대수익 산출 (expected return per entry zone) calculator.

Replaces the prose procedure that used to live in the 실전 매매 플랜 section of
the Market Analysis Team skill. The computation is deterministic arithmetic on
PUBLISHED figures only; this script refuses anything else:

  Input JSON:
  {
    "horizon_years": 1.0,                      // plan horizon; != 1 triggers annualization
    "scenarios": {                             // the report's published per-scenario
      "bull": {"prob": 0.30, "target": 248.83},// targets for the primary method and
      "base": {"prob": 0.45, "target": 135.35},// their published probabilities.
      "bear": {"prob": 0.25, "target": 57.05}   // Probabilities MUST sum to 1.0.
    },
    "dps_annual": 0.0,                         // sourced current annualized DPS (0 = non-payer)
    "mc_mean": 131.0,                          // optional: Monte Carlo mean target
    "zones": [                                 // entry zones as price ranges
      {"name": "1차", "low": 100.0, "high": 120.0}
    ],
    "tranches": [                              // optional blended figure
      {"zone": "1차", "fraction": 0.5}
    ]
  }

  Per zone, computed at the zone midpoint and at the top edge:
    기대수익률   = Σ prob × (scenario target / entry − 1)
    배당수익률   = dps_annual / entry           (shown separately, then a total)
    손익비       = Σ positive scenario contributions / Bear-case loss from entry
                   (if the Bear target >= entry there is no Bear-case loss and
                   the script says so instead of printing a ratio)
    MC 교차검증  = mc_mean / entry − 1          (when mc_mean is given)
    민감도       = 기대수익률 with Bull/Bear probabilities shifted ±10pp,
                   renormalized, Base unchanged — shown as a range

  Usage:
      python3 expected_return_calc.py input.json [--json]

  Exit code: 0 = computed, 2 = refused (probabilities do not sum to 1.0,
  missing scenario target/probability, or a zone without low/high).
"""
import argparse
import json
import sys

TOL = 1e-9


def refuse(msg: str) -> int:
    print(f"REFUSED: {msg}")
    return 2


def zone_figures(entry: float, scenarios: dict, dps: float, mc_mean, horizon: float) -> dict:
    contribs = {}
    for name, sc in scenarios.items():
        contribs[name] = sc["prob"] * (sc["target"] / entry - 1.0)
    exp_ret = sum(contribs.values())
    div_yield = dps / entry if entry else 0.0
    pos = sum(c for c in contribs.values() if c > 0)
    bear = scenarios.get("bear")
    bear_loss = None
    ratio = None
    if bear is not None:
        bear_ret = bear["target"] / entry - 1.0
        if bear_ret < 0:
            bear_loss = -bear["prob"] * bear_ret  # probability-weighted downside contribution
            ratio = (pos / bear_loss) if bear_loss > 0 else None
    out = {
        "entry": entry,
        "expected_return": exp_ret,
        "dividend_yield": div_yield,
        "total_return": exp_ret + div_yield,
        "upside_contribution": pos,
        "bear_loss_contribution": bear_loss,
        "reward_risk": ratio,
        "bear_case_note": None if ratio is not None else "Bear target at or above entry — no Bear-case loss; ratio not printed.",
    }
    if mc_mean is not None:
        out["mc_expected_return"] = mc_mean / entry - 1.0
    if horizon and horizon != 1.0:
        out["expected_return_annualized"] = (1.0 + exp_ret) ** (1.0 / horizon) - 1.0
    # sensitivity: shift bull/bear ±10pp, renormalize, base unchanged
    sens = {}
    for label, d_bull, d_bear in (("bull+10pp/bear-10pp", +0.10, -0.10), ("bull-10pp/bear+10pp", -0.10, +0.10)):
        adj = {k: dict(v) for k, v in scenarios.items()}
        if "bull" in adj:
            adj["bull"]["prob"] = max(0.0, adj["bull"]["prob"] + d_bull)
        if "bear" in adj:
            adj["bear"]["prob"] = max(0.0, adj["bear"]["prob"] + d_bear)
        total = sum(v["prob"] for v in adj.values())
        if total <= 0:
            continue
        for v in adj.values():
            v["prob"] /= total
        sens[label] = sum(v["prob"] * (v["target"] / entry - 1.0) for v in adj.values())
    if sens:
        out["sensitivity_range"] = [min(sens.values()), max(sens.values())]
        out["sensitivity_detail"] = sens
    return out


def compute(spec: dict) -> dict:
    scenarios = spec.get("scenarios") or {}
    for name in ("bull", "base", "bear"):
        sc = scenarios.get(name)
        if not sc or sc.get("target") is None or sc.get("prob") is None:
            raise ValueError(f"scenario '{name}' missing target or probability — published figures only")
    total_prob = sum(sc["prob"] for sc in scenarios.values())
    if abs(total_prob - 1.0) > 1e-6:
        raise ValueError(f"scenario probabilities sum to {total_prob:.4f}, not 1.0")
    horizon = spec.get("horizon_years", 1.0)
    dps = spec.get("dps_annual", 0.0) or 0.0
    mc_mean = spec.get("mc_mean")
    zones_out = []
    zone_mid_exp = {}
    for z in spec.get("zones") or []:
        if z.get("low") is None or z.get("high") is None:
            raise ValueError(f"zone '{z.get('name')}' missing low/high")
        mid = (z["low"] + z["high"]) / 2.0
        entry_figs = {"midpoint": zone_figures(mid, scenarios, dps, mc_mean, horizon)}
        if z["high"] != mid:
            entry_figs["top_edge"] = zone_figures(z["high"], scenarios, dps, mc_mean, horizon)
        zones_out.append({"name": z.get("name"), "low": z["low"], "high": z["high"], "entries": entry_figs})
        zone_mid_exp[z.get("name")] = entry_figs["midpoint"]["total_return"]
    result = {"horizon_years": horizon, "zones": zones_out}
    tranches = spec.get("tranches")
    if tranches:
        deployed = sum(t["fraction"] for t in tranches)
        blended = sum(t["fraction"] * zone_mid_exp[t["zone"]] for t in tranches if t["zone"] in zone_mid_exp)
        result["blended"] = {
            "deployed_fraction": deployed,
            "reserved_fraction": max(0.0, 1.0 - deployed),
            "blended_total_return_on_deployed": (blended / deployed) if deployed > 0 else None,
            "note": "Reserved (un-deployed) tranche is excluded from the blended figure and shown separately.",
        }
    return result


def pct(x):
    return "—" if x is None else f"{x * 100:+.2f}%"


def render(result: dict) -> str:
    lines = [f"기대수익 산출 (horizon {result['horizon_years']}y)"]
    for z in result["zones"]:
        lines.append(f"\n[{z['name']}] 구간 {z['low']} ~ {z['high']}")
        for label, f in z["entries"].items():
            lines.append(f"  진입 {f['entry']:.2f} ({label}): 기대수익률 {pct(f['expected_return'])}"
                         f" + 배당 {pct(f['dividend_yield'])} = 총 {pct(f['total_return'])}")
            if f.get("reward_risk") is not None:
                lines.append(f"    손익비 {f['reward_risk']:.2f} (상승 기여 {pct(f['upside_contribution'])} / Bear 손실 기여 {pct(-(f['bear_loss_contribution'] or 0))})")
            elif f.get("bear_case_note"):
                lines.append(f"    손익비: {f['bear_case_note']}")
            if "mc_expected_return" in f:
                lines.append(f"    MC 교차검증 기대수익률 {pct(f['mc_expected_return'])}")
            if "sensitivity_range" in f:
                lo, hi = f["sensitivity_range"]
                lines.append(f"    민감도 (Bull/Bear ±10pp): {pct(lo)} ~ {pct(hi)}")
            if "expected_return_annualized" in f:
                lines.append(f"    연율화 기대수익률 {pct(f['expected_return_annualized'])}")
    if "blended" in result:
        b = result["blended"]
        lines.append(f"\n블렌디드 (투입 {b['deployed_fraction'] * 100:.0f}%, 예비 {b['reserved_fraction'] * 100:.0f}% 별도): "
                     f"투입분 총기대수익률 {pct(b['blended_total_return_on_deployed'])}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    with open(args.path, encoding="utf-8") as f:
        spec = json.load(f)
    try:
        result = compute(spec)
    except ValueError as e:
        return refuse(str(e))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
