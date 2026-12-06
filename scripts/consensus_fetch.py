#!/usr/bin/env python3
"""Fetch Korean consensus estimates from FnGuide Company Guide (primary)
with a Naver Finance cross-check / fallback, and print them as JSON.

Run with system python3 (stdlib only):
    python3 consensus_fetch.py 005930

Primary source: FnGuide Company Guide public pages (wcomp.fnguide.com).
  - Snapshot page: consensus summary (rating, mean target, FY1 EPS, PER,
    number of estimating institutions) and the page as-of date.
  - Consensus page: the Consensus summary row and the per-institution
    target-price table (median/high/low below are computed from those
    listed institutions).
  - Yearly revenue / operating-income / EPS estimates come from the same
    internal JSON data call the Consensus page's JS grid uses
    (/CompanyInfo/getCnsPerforTrend) — discovered 2026-12-03; it returns
    the grid (actuals + estimate years flagged EP_CHK="E") in one payload.
    Amounts there are in 억원 (hundreds of millions of KRW, per the
    page's own unit label) and are converted to KRW.
Fallback / cross-check: Naver m.stock integration API, whose consensus
block is itself sourced from FnGuide (createDate, recommMean,
priceTargetMean, estimated EPS). If FnGuide is unreachable or its page
structure has changed, the output degrades to the Naver values alone and
says so in `method` / `notes` instead of failing silently.

Low-frequency use only (once per analysed name); results carry their
source and as-of date. Exits non-zero with the error on stderr when both
sources fail.
"""

import argparse
import json
import re
import statistics
import sys
import time
import urllib.request
from http.cookiejar import CookieJar

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
BASE = "https://wcomp.fnguide.com"
PAUSE = 0.6  # polite spacing between requests to the same host


def make_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar())
    )


def get(opener, url, referer=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    if referer:
        req.add_header("Referer", referer)
    with opener.open(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def num(text):
    if text is None:
        return None
    text = text.replace(",", "").strip()
    if text in ("", "-", "N/A"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_snapshot(html):
    """Consensus summary + as-of date from the Snapshot page."""
    out = {}
    m = re.search(r"시세현황.{0,120}?\[(\d{4})/(\d{2})/(\d{2})\]", html, re.S)
    if m:
        out["as_of"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    # The 투자의견 table: header 투자의견/목표주가/EPS/PER/추정기관수, one body row.
    idx = html.find("추정기관수")
    if idx >= 0:
        row = re.search(
            r"<tbody>\s*<tr[^>]*>(.*?)</tr>", html[idx:], re.S
        )
        if row:
            cells = re.findall(r"<td[^>]*>([^<]*)</td>", row.group(1))
            if len(cells) >= 5:
                out["rating"] = num(cells[0])
                out["target_mean"] = num(cells[1])
                out["fy1_eps"] = num(cells[2])
                out["fy1_per"] = num(cells[3])
                inst = num(cells[4])
                out["institutions"] = int(inst) if inst is not None else None
    m = re.search(r'id="giName"[^>]*>([^<]+)<', html)
    if m:
        out["company"] = m.group(1).strip()
    return out


def parse_consensus_page(html):
    """Consensus summary row + per-institution table from the Consensus page."""
    out = {"institutions_detail": []}
    m = re.search(
        r'<td class="l">Consensus</td>\s*<td class="c">[^<]*</td>\s*'
        r'<td class="r">([\d,]+)</td>\s*<td class="r">([\d,]+)</td>\s*'
        r'<td class="r[^"]*">([-\d.]+)</td>\s*<td class="r">([\d.]+)</td>',
        html,
    )
    if m:
        out["target_mean"] = num(m.group(1))
        out["target_mean_prev"] = num(m.group(2))
        out["target_mean_change_pct"] = num(m.group(3))
        out["rating"] = num(m.group(4))
    for name, date, target, _prev, _chg, rating in re.findall(
        r'<td class="l">([^<]+)</td>\s*<td class="c">(\d{4}/\d{2}/\d{2})</td>\s*'
        r'<td class="r">([\d,]+)</td>\s*<td class="r">([\d,]*)</td>\s*'
        r'<td class="r[^"]*">([-\d.]*)</td>\s*<td class="r">([\d.]*)</td>',
        html,
    ):
        out["institutions_detail"].append(
            {
                "institution": name.strip(),
                "date": date.replace("/", "-"),
                "target": num(target),
                "rating": num(rating),
            }
        )
    return out


def parse_trend(payload):
    """Yearly estimates from the getCnsPerforTrend JSON payload.

    Amounts are in 억원 (1e8 KRW); the EPS row is in KRW.
    Only years flagged EP_CHK == "E" are estimates.
    """
    ds = payload.get("dataset", {})
    years = {h["CD"]: h for h in ds.get("header", [])}
    wanted = {"매출액": "revenue", "영업이익": "op", "EPS": "eps"}
    per_year = {}
    for row in ds.get("data", []):
        key = wanted.get(row.get("NAME", "").strip())
        if not key or row.get("LVL") != 1:
            continue
        for cd, hdr in years.items():
            if hdr.get("EP_CHK") != "E":
                continue
            val = num(row.get(cd))
            if val is None:
                continue
            fy = hdr["YYMM"]  # e.g. "2026/12"
            entry = per_year.setdefault(fy, {"fy": fy})
            entry[key] = val if key == "eps" else val * 100_000_000
    return [per_year[k] for k in sorted(per_year)]


def fetch_fnguide(code):
    opener = make_opener()
    snap = parse_snapshot(get(opener, f"{BASE}/CompanyInfo/Snapshot?cmp_cd={code}"))
    time.sleep(PAUSE)
    cons_html = get(opener, f"{BASE}/CompanyInfo/Consensus?cmp_cd={code}")
    cons = parse_consensus_page(cons_html)
    time.sleep(PAUSE)
    raw = get(
        opener,
        f"{BASE}/CompanyInfo/getCnsPerforTrend?cmp_cd={code}"
        "&consol_typ=C&freq_typ=Y&data_typ=2",
        referer=f"{BASE}/CompanyInfo/Consensus?cmp_cd={code}",
    )
    yearly = parse_trend(json.loads(raw))
    return snap, cons, yearly


def fetch_naver(code):
    req = urllib.request.Request(
        f"https://m.stock.naver.com/api/stock/{code}/integration",
        headers={"User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        d = json.loads(resp.read().decode("utf-8", errors="replace"))
    ci = d.get("consensusInfo") or {}
    totals = {it.get("code"): it for it in d.get("totalInfos", [])}
    return {
        "source": "Naver Finance (m.stock.naver.com integration API)",
        "as_of": ci.get("createDate"),
        "rating": num(ci.get("recommMean")),
        "target_mean": num(ci.get("priceTargetMean")),
        "fy1_eps": num((totals.get("cnsEps") or {}).get("value", "").replace("원", "")),
        "fy1_per": num((totals.get("cnsPer") or {}).get("value", "").replace("배", "")),
        "company": d.get("stockName"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("code", help="6-digit Korean stock code, e.g. 005930")
    args = parser.parse_args()
    code = args.code.strip()
    if not re.fullmatch(r"\d{6}", code):
        print("FETCH FAILED: code must be 6 digits", file=sys.stderr)
        return 1

    naver, naver_err = None, None
    try:
        naver = fetch_naver(code)
    except Exception as exc:  # noqa: BLE001
        naver_err = f"{type(exc).__name__} {exc}"

    try:
        snap, cons, yearly = fetch_fnguide(code)
        if snap.get("target_mean") is None and cons.get("target_mean") is None:
            raise ValueError("FnGuide pages parsed but no consensus summary found")
    except Exception as exc:  # noqa: BLE001
        if naver is None:
            print(
                f"FETCH FAILED: FnGuide failed ({type(exc).__name__} {exc}); "
                f"Naver also failed ({naver_err})",
                file=sys.stderr,
            )
            return 1
        out = {
            "ticker": code,
            "company": naver.get("company"),
            "source": naver["source"],
            "method": "fallback: FnGuide unreachable/unparsable, Naver only",
            "as_of": naver.get("as_of"),
            "currency": "KRW",
            "institutions": None,
            "rating_consensus": naver.get("rating"),
            "target_mean": naver.get("target_mean"),
            "target_median": None,
            "fy1_eps": naver.get("fy1_eps"),
            "fy1_per": naver.get("fy1_per"),
            "yearly_estimates": [],
            "notes": [
                "FnGuide primary failed; yearly estimates and institution "
                "count unavailable on the Naver fallback.",
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    targets = [
        d["target"] for d in cons["institutions_detail"] if d.get("target")
    ]
    out = {
        "ticker": code,
        "company": snap.get("company") or (naver or {}).get("company"),
        "source": "FnGuide Company Guide (wcomp.fnguide.com)",
        "method": (
            "Snapshot + Consensus pages (server-rendered) for the summary "
            "and per-institution table; /CompanyInfo/getCnsPerforTrend "
            "JSON data call (the Consensus page's own grid call) for "
            "yearly estimates"
        ),
        "as_of": snap.get("as_of"),
        "currency": "KRW",
        "institutions": snap.get("institutions"),
        "rating_consensus": snap.get("rating") or cons.get("rating"),
        "target_mean": snap.get("target_mean") or cons.get("target_mean"),
        "target_mean_prev": cons.get("target_mean_prev"),
        "target_mean_change_pct": cons.get("target_mean_change_pct"),
        "target_median": statistics.median(targets) if targets else None,
        "target_high": max(targets) if targets else None,
        "target_low": min(targets) if targets else None,
        "target_median_basis": (
            f"computed from the {len(targets)} listed institutions on the "
            "Consensus page"
        ),
        "fy1_eps": snap.get("fy1_eps"),
        "fy1_per": snap.get("fy1_per"),
        "yearly_estimates": [
            {
                "fy": y["fy"],
                "revenue_krw": y.get("revenue"),
                "op_krw": y.get("op"),
                "eps_krw": y.get("eps"),
            }
            for y in yearly
        ],
        "institutions_detail": cons["institutions_detail"],
    }
    if naver is not None:
        out["cross_check_naver"] = {
            "source": naver["source"],
            "as_of": naver.get("as_of"),
            "target_mean": naver.get("target_mean"),
            "rating": naver.get("rating"),
            "fy1_eps": naver.get("fy1_eps"),
            "target_mean_matches": naver.get("target_mean") == out["target_mean"],
            "fy1_eps_matches": naver.get("fy1_eps") == out["fy1_eps"],
        }
    else:
        out["cross_check_naver"] = {"error": naver_err}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
