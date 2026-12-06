#!/usr/bin/env python3
"""Fetch line-level consolidated financial statements from OpenDART (Korea).

This is the primary-source route for Korean base figures in the Market
Analysis Team modeling layer (Phase 2). It calls the official OpenDART API
(opendart.fss.or.kr) directly: corpCode.xml for the company lookup, then
fnlttSinglAcntAll.json for the full XBRL financial statements.

The API key is NEVER hardcoded, stored in a file, or passed as an argument.
It lives in the registered connection `opendart` (Secure Vault).
Every request URL is built WITHOUT the key, then passed through
`url_with_surrogate_query_param` from the custom-connector-setup skill's
dynamic_credentials.py, which attaches an `hsurr:` surrogate as the
`crtfc_key` query parameter. Muse swaps in the real key only on approved
egress to opendart.fss.or.kr. Redirects are disabled on all requests.
If the surrogate lookup fails (connector not connected), the script exits
with code 2 and a setup message (no traceback).
See OPENDART_SETUP.md next to this script and
the OpenDART connector documentation (not included in this repository).

Usage:
    python3 dart_fetch.py 005930 --year 2025 [--report 사업보고서]
    python3 dart_fetch.py 삼성전자 --year 2026 --report 3분기
    python3 dart_fetch.py 005930 --year 2025 --shares   # 주식의 총수 현황

Report codes: 사업보고서 11011, 반기 11012, 1분기 11013, 3분기 11014
(also accepted directly). Statements are consolidated (fs_div=CFS) by
default; --separate switches to OFS.

Output: one JSON object on stdout with the filing identity (rcept_no,
rcept_dt when resolvable via list.json) and line items keyed by a stable
English key plus the original Korean account name (account_nm), amount in
KRW, statement division, and the amount basis (thstrm_amount for balance
items; thstrm_add_amount cumulative for income items in quarter reports).

Daily API limit: 20,000 calls per key (OpenDART official guide).
"""

import argparse
import io
import os
import json
import sys
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0, os.environ.get("MUSE_CONNECTOR_SETUP_BIN", "/opt/muse/skills/custom-connector-setup/bin"))
from dynamic_credentials import (  # noqa: E402
    DynamicCredentialError,
    url_with_surrogate_query_param,
)

BASE = "https://opendart.fss.or.kr/api"
CONNECTOR = "opendart"
ALLOWED_HOSTS = ["opendart.fss.or.kr"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


class NoCredentialError(RuntimeError):
    """Raised when the opendart surrogate cannot be resolved."""

REPORT_CODES = {
    "사업보고서": "11011", "반기": "11012", "반기보고서": "11012",
    "1분기": "11013", "1분기보고서": "11013",
    "3분기": "11014", "3분기보고서": "11014",
    "11011": "11011", "11012": "11012", "11013": "11013", "11014": "11014",
}

# stable key -> Korean account names as they appear in DART XBRL statements
# (first match wins; DART account_nm variants are listed per item)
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
    "current_portion_long_term_debt": ["유동성장기차입금", "유동성사채"],
    "long_term_borrowings": ["장기차입금"],
    "bonds": ["사채"],
    "lease_liabilities_noncurrent": ["비유동리스부채", "장기리스부채"],
    "lease_liabilities_current": ["유동리스부채", "단기리스부채"],
    "operating_cash_flow": ["영업활동현금흐름", "영업활동으로 인한 현금흐름"],
    "capex_tangible": ["유형자산의 취득"],
}

NO_KEY_MESSAGE = """OpenDART 커넥터(opendart) 연결을 확인할 수 없습니다 — dart_fetch.py를 실행할 수 없습니다.

이 스크립트는 인증키를 직접 읽지 않습니다. 키는 Secure Vault에 보관되고
등록된 OpenDART 커넥터를 통해 쿼리 파라미터 crtfc_key 자리에
서로게이트(hsurr:)로 주입됩니다. 서로게이트 조회가 실패하면 이 메시지가
출력됩니다 (종료 코드 2).

필요한 것: OpenDART(금융감독원) 인증키 (무료, 신청 즉시 발급, 일 20,000건)
발급 절차:
  1. https://opendart.fss.or.kr 접속 → 회원가입/로그인
  2. 상단 메뉴 [인증키 신청] → 활용 목적 입력 후 신청 (즉시 발급)
  3. [마이페이지 > 오픈API 이용현황]에서 40자리 인증키 확인
연결 방법 (발급 후 한 번만):
  - 채팅으로 안내되는 Secure Vault 캡처 페이지에 키를 입력하면
    opendart 커넥터로 등록됩니다. 키를 채팅, 스크립트, 문서,
    환경변수, 파일 어디에도 직접 적지 마십시오.
자세한 절차: 같은 폴더의 OPENDART_SETUP.md와
OpenDART 커넥터 문서(본 저장소에 포함되지 않음) 참조."""


def get(url, params):
    qs = urllib.parse.urlencode(params)
    bare_url = f"{url}?{qs}" if qs else url
    try:
        full_url = url_with_surrogate_query_param(
            bare_url, CONNECTOR, allowed_hosts=ALLOWED_HOSTS)
    except DynamicCredentialError as exc:
        raise NoCredentialError(str(exc)) from exc
    req = urllib.request.Request(
        full_url, headers={"User-Agent": "MarketAnalysisTeam dart_fetch"})
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(req, timeout=60) as resp:
        return resp.read()


def get_json(url, params):
    return json.loads(get(url, params).decode("utf-8"))


def parse_corp_list(zip_bytes):
    """Parse corpCode.xml (inside the ZIP) into a list of dicts.

    Pure function — unit-testable without a key.
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        xml_name = next(n for n in zf.namelist() if n.upper().endswith(".XML"))
        xml_bytes = zf.read(xml_name)
    root = ET.fromstring(xml_bytes)
    rows = []
    for el in root.iter("list"):
        rows.append({
            "corp_code": (el.findtext("corp_code") or "").strip(),
            "corp_name": (el.findtext("corp_name") or "").strip(),
            "stock_code": (el.findtext("stock_code") or "").strip(),
        })
    return rows


def find_corp(rows, identifier):
    """Resolve a stock code (6 digits) or company name to a corp row."""
    if identifier.isdigit() and len(identifier) == 6:
        for r in rows:
            if r["stock_code"] == identifier:
                return r
        return None
    for r in rows:
        if r["corp_name"] == identifier:
            return r
    for r in rows:  # fall back to a unique prefix match
        if r["corp_name"].startswith(identifier):
            return r
    return None


def amount_of(row, income_item, reprt_code):
    """Pick the right amount field: IS items in quarter/half reports are
    3-month figures in thstrm_amount; the cumulative figure lives in
    thstrm_add_amount. Balance-sheet items always use thstrm_amount."""
    raw = None
    if income_item and reprt_code in ("11012", "11013", "11014"):
        raw = row.get("thstrm_add_amount") or row.get("thstrm_amount")
        basis = "thstrm_add_amount (누적)"
    else:
        raw = row.get("thstrm_amount")
        basis = "thstrm_amount"
    if raw in (None, "", "-"):
        return None, basis
    try:
        return int(str(raw).replace(",", "")), basis
    except ValueError:
        return None, basis


def extract_items(list_rows, reprt_code):
    """Map fnlttSinglAcntAll rows to stable keys. Pure — unit-testable."""
    items = {}
    rcept_no = None
    for row in list_rows:
        rcept_no = rcept_no or row.get("rcept_no")
        nm = (row.get("account_nm") or "").strip()
        sj = row.get("sj_div", "")
        for key, names in ACCOUNT_MAP.items():
            if key in items:
                continue
            if nm in names:
                income = sj in ("IS", "CIS")
                value, basis = amount_of(row, income, reprt_code)
                if value is not None:
                    items[key] = {
                        "value": value, "unit": "KRW",
                        "account_nm": nm, "sj_div": sj,
                        "amount_basis": basis,
                        "account_id": row.get("account_id"),
                    }
    return items, rcept_no


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identifier", help="종목코드 6자리 (005930) 또는 회사명 (삼성전자)")
    parser.add_argument("--year", required=True, help="사업연도 YYYY (2015~)")
    parser.add_argument("--report", default="사업보고서",
                        help="사업보고서/반기/1분기/3분기 또는 코드 11011 등 (기본: 사업보고서)")
    parser.add_argument("--separate", action="store_true", help="개별재무제표(OFS) — 기본은 연결(CFS)")
    parser.add_argument("--shares", action="store_true", help="재무제표 대신 주식의 총수 현황 조회")
    args = parser.parse_args()

    if args.report not in REPORT_CODES:
        print(f"ARG ERROR: unknown report type: {args.report}", file=sys.stderr)
        return 2
    reprt_code = REPORT_CODES[args.report]

    try:
        rows = parse_corp_list(get(f"{BASE}/corpCode.xml", {}))
        corp = find_corp(rows, args.identifier)
        if not corp:
            print(f"FETCH FAILED: company not found in DART corp list: {args.identifier}",
                  file=sys.stderr)
            return 1

        if args.shares:
            data = get_json(f"{BASE}/stockTotqySttus.json", {
                "corp_code": corp["corp_code"],
                "bsns_year": args.year, "reprt_code": reprt_code})
            if data.get("status") != "000":
                print(f"FETCH FAILED: OpenDART {data.get('status')} {data.get('message')}",
                      file=sys.stderr)
                return 1
            print(json.dumps({
                "company": corp["corp_name"], "corp_code": corp["corp_code"],
                "stock_code": corp["stock_code"], "year": args.year,
                "report_code": reprt_code, "shares_status": data.get("list", []),
                "source": "OpenDART stockTotqySttus.json via dart_fetch.py",
            }, indent=1, ensure_ascii=False))
            return 0

        data = get_json(f"{BASE}/fnlttSinglAcntAll.json", {
            "corp_code": corp["corp_code"],
            "bsns_year": args.year, "reprt_code": reprt_code,
            "fs_div": "OFS" if args.separate else "CFS"})
        if data.get("status") != "000":
            print(f"FETCH FAILED: OpenDART {data.get('status')} {data.get('message')} "
                  f"(013 = 해당 재무제표 없음 — 연결이 없는 회사는 --separate 시도)",
                  file=sys.stderr)
            return 1
        items, rcept_no = extract_items(data.get("list", []), reprt_code)

        # Best-effort receipt date from the disclosure list for the same filing.
        rcept_dt = None
        try:
            lst = get_json(f"{BASE}/list.json", {
                "corp_code": corp["corp_code"],
                "bgn_de": f"{args.year}0101", "end_de": f"{int(args.year) + 1}1231",
                "last_reprt_at": "Y", "page_count": 100})
            for entry in lst.get("list", []):
                if entry.get("rcept_no") == rcept_no:
                    rcept_dt = entry.get("rcept_dt")
                    break
        except Exception:  # noqa: BLE001 - receipt date is best-effort only
            pass

        print(json.dumps({
            "company": corp["corp_name"], "corp_code": corp["corp_code"],
            "stock_code": corp["stock_code"], "year": args.year,
            "report_code": reprt_code,
            "fs_div": "OFS" if args.separate else "CFS",
            "rcept_no": rcept_no, "rcept_dt": rcept_dt,
            "items": items,
            "source": "OpenDART fnlttSinglAcntAll.json via dart_fetch.py",
        }, indent=1, ensure_ascii=False))
        return 0
    except NoCredentialError:
        print(NO_KEY_MESSAGE, file=sys.stderr)
        return 2
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED: {type(exc).__name__} {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
