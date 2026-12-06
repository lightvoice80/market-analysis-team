#!/usr/bin/env python3
"""Fetch line-level consolidated financial statements from the DART main
site (dart.fss.or.kr) — the SERVER-SIDE route that does not use the
OpenDART API host.

Why this exists: opendart.fss.or.kr is transport-blocked from the
server environment this runs in (empty reply / RemoteDisconnected),
but dart.fss.or.kr answers normally. dart_fetch.py (the API route)
stays the primary route when reachable; this helper mirrors its
CLI/output contract using only
public main-site pages — no login, no credentials:

  1. corp resolution: /corp/searchExistAll.ax (exact registered name ->
     8-digit corp_code). A 6-digit stock code is first resolved to a name
     through the existing KRX connector helper (isu_base_info), then the
     same DART lookup. An 8-digit corp_code is accepted directly.
  2. filing list: POST /dsab001/search.ax (the integrated-search AJAX the
     site itself uses) -> rows with rcpNo, report name, receipt date.
  3. statements: GET /dsaf001/main.do?rcpNo=... (viewer page; its inline
     TOC gives per-section dcmNo/eleId/offset/length), then
     GET /report/viewer.do?... per section (연결 재무상태표 / 연결
     손익계산서 / 연결 현금흐름표 / 차입금 주석) and parse the HTML
     tables. Amounts in the viewer are in the unit printed on the
     statement (보통 백만원) and are converted to KRW.

Coverage vs the API route (fnlttSinglAcntAll): the same ACCOUNT_MAP keys
are produced for BS/IS/CF items, PLUS lease liabilities split out of the
borrowings note (유동/비유동 리스부채 — the API route only finds these
when they are separate BS lines, which for 삼성전자 they are not).
Income-statement section matching handles the realistic title family —
연결 손익계산서 is preferred, but issuers that present a single
combined statement title it 연결 포괄손익계산서 (지니언스 does; its
income statement was missed entirely before the 2026-12-03 patch
because the matcher excluded 포괄). The 연결/별도 boundary is never
crossed: a 별도 statement is never substituted for a 연결 one.
Differences: 유동성장기부채 is the combined balance-sheet line on the
web (note detail is in the borrowings note), there is no XBRL account_id,
and --shares is NOT supported here (주식의 총수 현황 stays with the API
route / browser route).

Amount basis: annual reports = full-year figures; quarter/half income
items use the 누적 (cumulative) column, mirroring dart_fetch.py's
thstrm_add_amount convention — the 3-month figure is also returned as
value_3m when the statement prints one.

Usage:
    python3 dart_web_fetch.py 005930 --year 2025 [--report 사업보고서]
    python3 dart_web_fetch.py 삼성전자 --year 2026 --report 3분기
    python3 dart_web_fetch.py 005930 --list [--year 2026]

Report codes: 사업보고서 11011, 반기 11012, 1분기 11013, 3분기 11014
(also accepted directly). Consolidated (CFS) by default; --separate = OFS.
Polite rate: a short pause between requests; one session per run.
"""

import argparse
import os
import datetime as dt
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

BASE = "https://dart.fss.or.kr"
UA = "Mozilla/5.0 (X11; Linux x86_64) MarketAnalysisTeam dart_web_fetch"
PAUSE = 0.4  # seconds between requests — be polite to a public service

REPORT_CODES = {
    "사업보고서": "11011", "반기": "11012", "반기보고서": "11012",
    "1분기": "11013", "1분기보고서": "11013",
    "3분기": "11014", "3분기보고서": "11014",
    "11011": "11011", "11012": "11012", "11013": "11013", "11014": "11014",
}
# report code -> (title prefix candidates, fiscal period label suffix)
REPORT_MATCH = {
    "11011": (["사업보고서"], ".12"),
    "11012": (["반기보고서"], ".06"),
    "11013": (["분기보고서"], ".03"),
    "11014": (["분기보고서"], ".09"),
}

# Same stable keys as dart_fetch.py (first match wins).
ACCOUNT_MAP = {
    "revenue": ["매출액", "수익(매출액)", "영업수익"],
    "operating_income": ["영업이익", "영업이익(손실)"],
    "net_income": ["당기순이익", "당기순이익(손실)", "분기순이익", "분기순이익(손실)",
                   "반기순이익", "반기순이익(손실)"],
    "net_income_parent": ["지배기업 소유주지분 순이익", "지배기업의 소유주에게 귀속되는 당기순이익",
                          "지배기업 소유주지분 당기순이익"],
    "total_assets": ["자산총계"],
    "total_liabilities": ["부채총계"],
    "total_equity": ["자본총계"],
    "cash_and_equivalents": ["현금및현금성자산"],
    "short_term_investments": ["단기금융상품"],
    "short_term_borrowings": ["단기차입금"],
    "current_portion_long_term_debt": ["유동성장기부채", "유동성장기차입금", "유동성사채"],
    "long_term_borrowings": ["장기차입금"],
    "bonds": ["사채"],
    "lease_liabilities_noncurrent": ["비유동리스부채", "장기리스부채"],
    "lease_liabilities_current": ["유동리스부채", "단기리스부채"],
    "operating_cash_flow": ["영업활동현금흐름", "영업활동으로 인한 현금흐름"],
    "capex_tangible": ["유형자산의 취득"],
}

UNIT_MULT = {"백만원": 1_000_000, "천원": 1_000, "원": 1, "억원": 100_000_000}


class Session:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor())
        self.last = 0.0

    def fetch(self, url, data=None, referer=None):
        wait = PAUSE - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        headers = {"User-Agent": UA}
        if referer:
            headers["Referer"] = referer
        req = urllib.request.Request(url, data=data, headers=headers)
        with self.opener.open(req, timeout=60) as resp:
            raw = resp.read()
        self.last = time.time()
        return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- corp ----
def resolve_corp(sess, identifier):
    """Return (corp_code, corp_name, how). Raises RuntimeError on failure."""
    if re.fullmatch(r"\d{8}", identifier):
        return identifier, None, "corp_code direct"
    name = identifier
    how = "dart searchExistAll (exact name)"
    candidates = [name]
    if re.fullmatch(r"\d{6}", identifier):
        krx_name = krx_name_for_code(identifier)
        how = "krx isu_base_info -> dart searchExistAll"
        # KRX ISU_NM carries a share-class suffix (삼성전자보통주);
        # DART registers the bare company name (삼성전자).
        stripped = re.sub(r"(보통주|우선주|\(.*?우[B]?\))$", "", krx_name).strip()
        candidates = [krx_name, stripped] if stripped != krx_name else [krx_name]
    for cand in candidates:
        cik = sess.fetch(
            f"{BASE}/corp/searchExistAll.ax?"
            + urllib.parse.urlencode({"textCrpNm": cand})).strip()
        if cik and cik != "null":
            return cik.split()[0], cand, how
    raise RuntimeError(
        f"company not resolved on DART main site: {identifier} "
        "(정확한 등록 회사명이 필요합니다 — 예: 현대차 → 현대자동차)")


def krx_name_for_code(code):
    """Resolve a 6-digit stock code to the listed company name via the
    existing KRX connector helper (isu_base_info). Tries recent days."""
    helper = os.environ.get("KRX_FETCH_HELPER", "krx_fetch.py")
    today = dt.date.today()
    for back in range(0, 10):
        day = today - dt.timedelta(days=back)
        bas = day.strftime("%Y%m%d")
        for svc in ("stk_isu_base_info", "ksq_isu_base_info", "knx_isu_base_info"):
            try:
                out = subprocess.run(
                    [sys.executable, helper, svc, bas],
                    capture_output=True, text=True, timeout=60)
            except Exception:  # noqa: BLE001
                continue
            if out.returncode != 0:
                continue
            try:
                rows = json.loads(out.stdout[out.stdout.index("["):])
            except Exception:  # noqa: BLE001
                continue
            for row in rows:
                if row.get("ISU_SRT_CD") == code:
                    return row.get("ISU_NM")
    raise RuntimeError(
        f"stock code {code} not resolved via KRX isu_base_info "
        "(회사명으로 다시 시도하십시오)")


# ------------------------------------------------------------- filings ----
def search_filings(sess, corp_code, corp_name, start, end):
    """POST the integrated search the main site itself uses; parse rows."""
    page = sess.fetch(f"{BASE}/dsab001/main.do")
    form = extract_form_fields(page, "searchForm")
    form["textCrpNm"] = corp_name or ""
    form["textCrpNm2"] = corp_name or ""
    form["textCrpCik"] = corp_code
    form["startDate"] = start
    form["endDate"] = end
    form["maxResults"] = "100"
    form["currentPage"] = "1"
    pairs = [(k, v) for k, v in form.items() if k != "publicType"]
    pairs += [("publicType", t)
              for t in ("A001", "A002", "A003", "A004", "A005")]
    data = urllib.parse.urlencode(pairs).encode()
    frag = sess.fetch(f"{BASE}/dsab001/search.ax", data=data,
                      referer=f"{BASE}/dsab001/main.do")
    rows = []
    for m in re.finditer(
            r"openCorpInfoNew\('(\d{8})'.*?rcpNo=(\d{14})\"[^>]*>\s*"
            r"([^<]+?)\s*</a>.*?(\d{4})\.(\d{2})\.(\d{2})",
            frag, re.S):
        title = re.sub(r"\s+", " ", m.group(3)).strip()
        rows.append({
            "corp_code": m.group(1), "rcept_no": m.group(2),
            "report_nm": title,
            "rcept_dt": f"{m.group(4)}{m.group(5)}{m.group(6)}",
        })
    return rows


def extract_form_fields(html, form_id):
    m = re.search(r'<form[^>]*id="%s".*?</form>' % form_id, html, re.S)
    fields = {}
    if not m:
        return fields
    for name, value in re.findall(r'name="([^"]+)"[^>]*value="([^"]*)"',
                                  m.group(0)):
        value = value.strip()
        if name not in fields:
            fields[name] = value
    return fields


def pick_filing(rows, year, reprt_code):
    prefixes, suffix = REPORT_MATCH[reprt_code]
    want_label = f"({year}{suffix})"
    cands = []
    for row in rows:
        title = re.sub(r"^\[[^\]]*\]", "", row["report_nm"]).strip()
        if any(title.startswith(p) for p in prefixes) and want_label in title:
            cands.append(row)
    if not cands:
        return None
    cands.sort(key=lambda r: r["rcept_dt"])
    return cands[-1]  # latest receipt (incl. corrections) wins


# ------------------------------------------------------------ document ----
TOC_RE = re.compile(
    r"node\d+\['text'\] = \"([^\"]*)\";.*?node\d+\['dcmNo'\] = \"(\d+)\";"
    r".*?node\d+\['eleId'\] = \"(\d+)\";.*?node\d+\['offset'\] = \"(\d+)\";"
    r".*?node\d+\['length'\] = \"(\d+)\";.*?node\d+\['dtd'\] = \"([^\"]*)\";",
    re.S)


def fetch_toc(sess, rcept_no):
    page = sess.fetch(f"{BASE}/dsaf001/main.do?rcpNo={rcept_no}")
    toc = []
    for m in TOC_RE.finditer(page):
        toc.append({"text": m.group(1), "dcm_no": m.group(2),
                    "ele_id": m.group(3), "offset": m.group(4),
                    "length": m.group(5), "dtd": m.group(6)})
    title_m = re.search(r"<title>([^<]+)</title>", page)
    return toc, (title_m.group(1) if title_m else "")


def fetch_section(sess, rcept_no, node):
    url = (f"{BASE}/report/viewer.do?rcpNo={rcept_no}&dcmNo={node['dcm_no']}"
           f"&eleId={node['ele_id']}&offset={node['offset']}"
           f"&length={node['length']}&dtd={node['dtd']}")
    return sess.fetch(url, referer=f"{BASE}/dsaf001/main.do?rcpNo={rcept_no}")


def pick_section(toc, keywords, consolidated=True, exclude=()):
    for node in toc:
        text = node["text"]
        if any(x in text for x in exclude):
            continue
        if consolidated and "연결" not in text:
            continue
        if not consolidated and "연결" in text:
            continue
        if all(k in text for k in keywords):
            return node
    return None


def pick_income_sections(toc, consolidated=True):
    """Income-statement section candidates, best first.

    Title family in the wild: "연결 손익계산서" (two-statement
    presentation) and "연결 포괄손익계산서" (single combined
    statement, whose first part IS the income statement — 지니언스
    uses only this). Plain 손익계산서 sections rank first; the
    포괄손익계산서 is the fallback, never a mixture across the
    연결/별도 boundary (the consolidated filter is applied to both).
    """
    def _ok(text):
        if consolidated and "연결" not in text:
            return False
        if not consolidated and "연결" in text:
            return False
        return "손익계산서" in text

    cands = [n for n in toc if _ok(n["text"])]
    plain = [n for n in cands if "포괄" not in n["text"]]
    comp = [n for n in cands if "포괄" in n["text"]]
    return plain + comp


# -------------------------------------------------------------- tables ----
class TableParser(HTMLParser):
    """Collect <table> contents as rows of cleaned cell strings."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack = [], []
        self._row = self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "table" and self._stack:
            self.tables.append(self._stack.pop())
        elif tag == "tr" and self._row is not None and self._stack:
            self._stack[-1].append(self._row)
            self._row = None
        elif tag in ("td", "th") and self._cell is not None:
            self._row.append(clean_text("".join(self._cell)))
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def clean_text(s):
    return re.sub(r"\s+", " ", s.replace("　", " ")).strip()


def parse_tables(html):
    p = TableParser()
    p.feed(html)
    return p.tables


def parse_amount(s):
    if s is None:
        return None
    s = s.replace(",", "").replace(" ", "").strip()
    if s in ("", "-", "–"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.startswith("△"):
        neg, s = True, s[1:]
    if s.startswith("-"):
        neg, s = True, s[1:]
    if not re.fullmatch(r"\d+", s or ""):
        return None
    v = int(s)
    return -v if neg else v


def norm_name(s):
    s = s.replace("　", " ").strip()
    s = re.sub(r"\s*\(주[^)]*\)\s*$", "", s)
    s = re.sub(r"\s*\(주[^)]*\)\s*$", "", s)
    return s.strip()


def unit_multiplier(html):
    m = re.search(r"단위\s*:\s*(백만원|천원|억원|원)", html)
    return UNIT_MULT[m.group(1)] if m else 1_000_000


def column_plan(table):
    """Decide which data columns are (primary, three_month) for a
    statement table. Returns (primary_idx, three_idx) as indexes into
    the value cells of a data row (0-based after the name cell)."""
    flat = [c for row in table[:6] for c in row]
    has_3m = any("3개월" in c for c in flat)
    has_cum = any("누적" in c for c in flat)
    if has_3m and has_cum:
        return 1, 0  # [당기 3개월, 당기 누적, 전기 3개월, 전기 누적]
    return 0, None


def extract_statement(html, sj_div, reprt_code, want_income):
    """Extract ACCOUNT_MAP items from one statement section's HTML."""
    mult = unit_multiplier(html)
    items = {}
    for table in parse_tables(html):
        primary_idx, three_idx = column_plan(table)
        for row in table:
            if len(row) < 2:
                continue
            name = norm_name(row[0])
            if not name:
                continue
            for key, names in ACCOUNT_MAP.items():
                if key in items or name not in names:
                    continue
                vals = row[1:]
                if primary_idx >= len(vals):
                    continue
                v = parse_amount(vals[primary_idx])
                if v is None:
                    continue
                basis = "full period (viewer table, first current column)"
                entry = {"value": v * mult, "unit": "KRW",
                         "account_nm": row[0].strip(), "sj_div": sj_div,
                         "amount_basis": basis}
                if want_income and reprt_code in ("11012", "11013", "11014"):
                    entry["amount_basis"] = (
                        "누적 (cumulative, viewer table) — mirrors "
                        "thstrm_add_amount")
                    if three_idx is not None and three_idx < len(vals):
                        v3 = parse_amount(vals[three_idx])
                        if v3 is not None:
                            entry["value_3m"] = v3 * mult
                items[key] = entry
    return items


def extract_lease_from_note(html):
    """Lease split from the borrowings note. The note prints one summary
    table per maturity bucket with merged multi-row headers
    (구분 | 은행차입금 | 리스부채 | 합계), so column indexes are unreliable;
    instead, a data row's numeric cells are [은행, 리스, 합계] and the
    lease component is identified by the check 은행 + 리스 == 합계.
    Tables repeat for 전기 after 당기 — first occurrence wins."""
    mult = unit_multiplier(html)
    out = {}
    for table in parse_tables(html):
        flat = [c.replace(" ", "") for row in table for c in row]
        if not (any("리스" in c for c in flat)
                and any("은행차입금" in c for c in flat)):
            continue
        for row in table:
            if not row:
                continue
            name = norm_name(row[0]).replace(" ", "")
            nums = [v for v in (parse_amount(c) for c in row[1:])
                    if v is not None]
            if len(nums) < 3 or nums[0] + nums[1] != nums[-1]:
                continue
            lease = nums[1]
            if "유동성장기차입금" in name or "유동성사채" in name:
                out.setdefault("lease_liabilities_current", {
                    "value": lease * mult, "unit": "KRW",
                    "account_nm": "유동 리스부채 (차입금 주석)",
                    "sj_div": "NOTE",
                    "amount_basis": "borrowings note table: 리스부채 "
                                    "component of 유동성장기차입금 row "
                                    "(은행+리스=합계 검증)"})
            elif name == "장기차입금":
                out.setdefault("lease_liabilities_noncurrent", {
                    "value": lease * mult, "unit": "KRW",
                    "account_nm": "비유동 리스부채 (차입금 주석)",
                    "sj_div": "NOTE",
                    "amount_basis": "borrowings note table: 리스부채 "
                                    "component of 장기차입금 row "
                                    "(은행+리스=합계 검증)"})
    return out


# ---------------------------------------------------------------- main ----
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identifier",
                        help="종목코드 6자리 (005930), 회사명 (삼성전자), "
                             "또는 corp_code 8자리")
    parser.add_argument("--year", type=int,
                        help="사업연도 YYYY (분기보고서는 해당 연도)")
    parser.add_argument("--report", default="사업보고서",
                        help="사업보고서/반기/1분기/3분기 또는 코드 (기본: 사업보고서)")
    parser.add_argument("--separate", action="store_true",
                        help="개별재무제표(OFS) — 기본은 연결(CFS)")
    parser.add_argument("--list", action="store_true",
                        help="재무제표 대신 최근 정기공시 목록 출력")
    args = parser.parse_args()

    if args.report not in REPORT_CODES:
        print(f"ARG ERROR: unknown report type: {args.report}", file=sys.stderr)
        return 2
    reprt_code = REPORT_CODES[args.report]
    consolidated = not args.separate
    sess = Session()
    today = dt.date.today()

    try:
        corp_code, corp_name, how = resolve_corp(sess, args.identifier)

        if args.list:
            year = args.year or today.year
            rows = search_filings(sess, corp_code, corp_name,
                                  f"{year - 2}0101", today.strftime("%Y%m%d"))
            print(json.dumps({
                "company": corp_name, "corp_code": corp_code,
                "corp_resolution": how,
                "filings": rows,
                "source": "dart.fss.or.kr (main site) via dart_web_fetch.py",
            }, indent=1, ensure_ascii=False))
            return 0

        if not args.year:
            print("ARG ERROR: --year is required unless --list",
                  file=sys.stderr)
            return 2
        rows = search_filings(sess, corp_code, corp_name,
                              f"{args.year - 1}0101",
                              min(f"{args.year + 1}1231",
                                  today.strftime("%Y%m%d")))
        filing = pick_filing(rows, args.year, reprt_code)
        if not filing:
            print(f"FETCH FAILED: no filing matched year={args.year} "
                  f"report={args.report} for corp {corp_code} "
                  f"(searched {len(rows)} periodic filings)",
                  file=sys.stderr)
            return 1
        rcept_no = filing["rcept_no"]
        toc, doc_title = fetch_toc(sess, rcept_no)

        items = {}
        sections_used = []
        specs = [
            (["재무상태표"], "BS", False),
            (["손익계산서"], "IS", True),
            (["현금흐름표"], "CF", False),
        ]
        for keywords, sj, is_income in specs:
            if sj == "IS":
                # Label family: plain 손익계산서 first, 포괄손익계산서
                # (single combined statement) as fallback. If the best
                # candidate yields neither revenue nor operating income
                # (e.g. it is only the OCI second statement), merge in
                # the next candidate rather than reporting an empty IS.
                nodes = pick_income_sections(toc, consolidated)
            else:
                node = pick_section(toc, keywords, consolidated)
                nodes = [node] if node else []
            for node in nodes:
                html = fetch_section(sess, rcept_no, node)
                got = extract_statement(html, sj, reprt_code, is_income)
                for k, v in got.items():
                    items.setdefault(k, v)
                sections_used.append(node["text"])
                if sj != "IS":
                    break
                if "revenue" in items and "operating_income" in items:
                    break

        note_node = None
        for node in toc:
            if "차입금" in node["text"] and (
                    not consolidated or "연결" in node["text"]):
                note_node = node
                break
        if note_node:
            html = fetch_section(sess, rcept_no, note_node)
            for k, v in extract_lease_from_note(html).items():
                items[k] = v  # note split is more precise than any BS line
            sections_used.append(note_node["text"])

        print(json.dumps({
            "company": corp_name, "corp_code": corp_code,
            "corp_resolution": how,
            "stock_code": args.identifier if re.fullmatch(
                r"\d{6}", args.identifier) else None,
            "year": args.year, "report_code": reprt_code,
            "fs_div": "CFS" if consolidated else "OFS",
            "rcept_no": rcept_no, "rcept_dt": filing["rcept_dt"],
            "report_nm": filing["report_nm"], "doc_title": doc_title,
            "sections": sections_used,
            "items": items,
            "source": "dart.fss.or.kr (main site) via dart_web_fetch.py",
        }, indent=1, ensure_ascii=False))
        return 0
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
