#!/usr/bin/env python3
"""brief_drift_check.py — drift check for the three market-brief cron bodies.

The three briefing bodies (market-brief-kr-preopen / -kr-close / -us-preopen)
are near-copies of one template. Their structural risk is drift: a rule edited
in one body but not the others. This script reads the read-only projection
files under the briefing projection directory (operator-local) and checks:

  (1) MUST-BE-IDENTICAL blocks: blocks the 2026-12-06 prune audit measured as
      byte-identical across all three bodies must stay identical. Any
      divergence is reported as DRIFT with the first differing offset.
  (2) Content-policy consistency: a body's 콘텐츠 정책 title must not claim a
      policy count different from the number of items actually in that body,
      and any policy item beyond the common set must carry an edition-only
      marker (전용/한정). This is the check that catches the known drift found
      by the audit (title said "3개" while KR-preopen and US bodies carried
      only 2 items).
  (3) Separation-block parity (info): the 텔레그램 다이제스트 분리 block must be
      present in all three bodies and mention the Lutnick 12/17 item while it
      is still in force.

Usage:
    python3 brief_drift_check.py [--json]

Exit code: 0 = no drift, 1 = drift found.
"""
import glob
import os
import json
import re
import sys

PROJ_DIR = os.environ.get("BRIEF_PROJ_DIR", "brief-projections")
PROJ_GLOB = os.path.join(PROJ_DIR, "market-brief-*__*.md")
EDITIONS = ["market-brief-kr-preopen", "market-brief-kr-close", "market-brief-us-preopen"]

IDENTICAL_BLOCK_HEADERS = [
    "전달 형식 (고정",
    "구조·서식 규칙 (고정",
    "기본 전제",
    "전파 통로 (고정",
    "정책·입법 트래커 (고정",
    "텔레그램 다이제스트 분리 (고정",
    "이면·니치·가설 렌즈 (고정",
]


def load_body(path: str) -> str:
    t = open(path, encoding="utf-8").read()
    m = re.match(r"^---\n.*?\n---\n", t, re.S)
    if m:
        t = t[m.end():]
    return t.strip()


def blocks(body: str):
    """Split a body into blank-line-separated chunks."""
    return [c for c in re.split(r"\n\s*\n", body) if c.strip()]


def find_block(body: str, header_prefix: str):
    for c in blocks(body):
        if c.lstrip().startswith(header_prefix):
            return c
    return None


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def first_diff(a: str, b: str) -> int:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b))


def main() -> int:
    bodies = {}
    for ed in EDITIONS:
        paths = glob.glob(os.path.join(PROJ_DIR, f"{ed}__*.md"))
        if not paths:
            print(f"ERROR: projection file for {ed} not found")
            return 1
        bodies[ed] = load_body(paths[0])

    drift = []
    info = []

    # (1) must-be-identical blocks
    for header in IDENTICAL_BLOCK_HEADERS:
        found = {}
        for ed, body in bodies.items():
            blk = find_block(body, header)
            if blk is None:
                drift.append(f"[{header}] block MISSING in {ed}")
            else:
                found[ed] = norm(blk)
        vals = list(found.values())
        if len(set(vals)) > 1:
            base_ed = EDITIONS[0]
            for ed in EDITIONS[1:]:
                if ed in found and found[ed] != found[base_ed]:
                    i = first_diff(found[base_ed], found[ed])
                    drift.append(
                        f"[{header}] DRIFT between {base_ed} and {ed} at char {i}: "
                        f"…{found[base_ed][max(0,i-30):i+30]!r} vs …{found[ed][max(0,i-30):i+30]!r}"
                    )

    # (2) content-policy consistency
    policy = {}
    for ed, body in bodies.items():
        blk = find_block(body, "콘텐츠 정책")
        if blk is None:
            drift.append(f"[콘텐츠 정책] block MISSING in {ed}")
            continue
        policy[ed] = blk
    if len(policy) == len(EDITIONS):
        counts = {}
        for ed, blk in policy.items():
            items = re.findall(r"(?m)^\d+\.\s", blk)
            counts[ed] = len(items)
            m = re.search(r"콘텐츠 정책 (\d+)개", blk)
            if m and int(m.group(1)) != len(items):
                drift.append(
                    f"[콘텐츠 정책] {ed}: title claims {m.group(1)} policies but body carries {len(items)} items"
                )
        common = min(counts.values())
        for ed, blk in policy.items():
            item_lines = [ln for ln in blk.splitlines() if re.match(r"^\d+\.\s", ln)]
            for idx, ln in enumerate(item_lines, start=1):
                if idx > common and ("전용" not in ln and "한정" not in ln):
                    drift.append(
                        f"[콘텐츠 정책] {ed}: item {idx} exceeds the common set ({common}) "
                        "but carries no edition-only marker (전용/한정)"
                    )

    # (3) separation block parity (info)
    for ed, body in bodies.items():
        blk = find_block(body, "텔레그램 다이제스트 분리 (고정")
        if blk and "12/17" in blk:
            info.append(f"{ed}: separation block present, Lutnick 12/17 item in force")
        elif blk:
            info.append(f"{ed}: separation block present, Lutnick 12/17 item ABSENT (check expiry)")

    if "--json" in sys.argv:
        print(json.dumps({"drift": drift, "info": info}, ensure_ascii=False, indent=2))
    else:
        for line in info:
            print("INFO:", line)
        if drift:
            print(f"\nDRIFT FOUND ({len(drift)}):")
            for d in drift:
                print(" -", d)
        else:
            print("\nNO DRIFT: all registered identical blocks match; content-policy counts consistent.")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
