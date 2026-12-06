#!/usr/bin/env python3
"""Fetch Korean ETF (or stock) quotes from Naver Finance's unofficial mobile API.

Why this exists: KRX OPEN API daily data only appears the next business day
(~08:00 KST), so same-day ETF closes for the 16:00 close briefing cannot be
confirmed officially. Naver's m.stock endpoints return the confirmed close
right after the market closes (marketStatus=CLOSE). Figures from here must be
labeled "네이버 기준" (unofficial) in briefings and cross-checked against KRX
official data the next morning. Do NOT use intraday snapshots from other
providers (e.g. Finnhub) as closes.

Two endpoints are merged per code:
- /api/stock/{code}/basic       -> close, change %, market status, timestamp
- /api/stock/{code}/integration -> totalInfos: OHLC, volume, trading value, NAV

Usage:
    python3 naver_etf_fetch.py                # default sector ETF set
    python3 naver_etf_fetch.py 069500 091160  # explicit codes

Output: one line per code. Failures are printed as ERROR lines, never
silently dropped.
"""
import json
import sys
import urllib.request

# Default KR sector/index ETF set (codes verified against the API's own
# stockName on 2026-12-02).
DEFAULT_CODES = [
    "069500",  # KODEX 200 (지수 대용)
    "102110",  # TIGER 200
    "091160",  # KODEX 반도체
    "396500",  # TIGER 반도체TOP10
    "091170",  # KODEX 은행
    "139270",  # TIGER 200 금융
    "102970",  # KODEX 증권
    "091180",  # KODEX 자동차
    "305720",  # KODEX 2차전지산업
    "305540",  # TIGER 2차전지테마
    "139260",  # TIGER 200 IT
    "139220",  # TIGER 200 건설
    "228790",  # TIGER 화장품
    "390390",  # KODEX 미국반도체
    "360750",  # TIGER 미국S&P500
    "379800",  # KODEX 미국S&P500
    "381170",  # TIGER 미국테크TOP10 INDXX
]

BASE = "https://m.stock.naver.com/api/stock/{code}/{ep}"


def fetch(code, ep):
    req = urllib.request.Request(BASE.format(code=code, ep=ep),
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def main():
    codes = sys.argv[1:] or DEFAULT_CODES
    for code in codes:
        try:
            d = fetch(code, "basic")
            infos = {}
            try:
                integ = fetch(code, "integration")
                infos = {i.get("code"): i.get("value")
                         for i in integ.get("totalInfos", [])}
            except Exception:
                pass  # volume/value stay blank; close data still prints
            print(
                f"{code} {d.get('stockName')} | 종가 {d.get('closePrice')}원 "
                f"| 등락 {d.get('fluctuationsRatio')}% "
                f"(전일대비 {d.get('compareToPreviousClosePrice')}) "
                f"| 시 {infos.get('openPrice', '-')} 고 {infos.get('highPrice', '-')} "
                f"저 {infos.get('lowPrice', '-')} "
                f"| 거래량 {infos.get('accumulatedTradingVolume', '-')}주 "
                f"| 거래대금 {infos.get('accumulatedTradingValue', '-')} "
                f"| 상태 {d.get('marketStatus')} "
                f"| 기준시각 {d.get('localTradedAt')}"
            )
        except Exception as e:  # keep going; a missing lane is reported, not hidden
            print(f"{code} ERROR {e}")


if __name__ == "__main__":
    main()
