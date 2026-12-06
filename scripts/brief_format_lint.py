#!/usr/bin/env python3
"""brief_format_lint.py — output-format lint for market briefings and digests.

Mechanically checkable parts of two prose rule sets that previously existed
only as text:

  Briefing outputs (the 구조·서식 규칙 block of the market-brief cron bodies):
    (B1) the 12-section skeleton is present (headers 0..12 in order, allowing
         sub-sections like 5-1 / 8-1),
    (B2) prose paragraph discipline: no unbroken prose block longer than
         3 lines (headers, tables, lists, quotes excluded),
    (B3) number density: a prose sentence carrying more than 2 numeric tokens
         is flagged (the rule caps figures per sentence at 2),
    (B4) verdict-phrase consistency (the drift item): the 카나리아 종합 판정
         wording fixed in section 1 must reappear verbatim where section 5
         restates it — approximated by checking that the section-1 canary
         verdict token (정상/주의/경고 counts line) matches section 5's.

  Digest outputs (the 다이제스트 표시 형식 section of DIGEST_SPEC.md):
    (D1) a '한눈 요약' block exists at the top with exactly 3 content lines,
    (D2) the 언급 급증 part is rendered as a markdown table with the columns
         종목 | 언급 채널 수 | 전일 채널 수 | 7일 평균,
    (D3) a 심층 분석, when present, uses the sub-headings
         사실 체인 / 전파 경로 / 반대 논거 / 확인·무효 조건.

Usage:
    python3 brief_format_lint.py <file.md> [--kind brief|digest] [--json]

Exit code: 0 = pass, 1 = violations found.
This lint checks produced outputs after the fact; it does not replace the
production instructions in the cron bodies / spec, which stay as prose.
"""
import argparse
import json
import re
import sys

NUM_RE = re.compile(r"\d[\d,]*\.?\d*\s*(?:%|원|달러|bp|조원|억원|만|배|건|곳|개|pt)?")


def prose_blocks(lines):
    """Yield (start_line, [lines]) for unbroken non-structural blocks."""
    block, start = [], None
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        structural = (
            not s
            or s.startswith(("#", "|", ">", "---", "***", "![", "<", "```"))
            or re.match(r"^([-*+]|\d+\.)\s", s)
        )
        if structural:
            if block:
                yield start, block
            block, start = [], None
        else:
            if not block:
                start = i
            block.append(ln)
    if block:
        yield start, block


def lint_brief(text: str):
    v = []
    lines = text.splitlines()
    # B1: section headers 0..12
    heads = []
    for ln in lines:
        m = re.match(r"^##\s+(\d+)(?:-\d+)?\.", ln)
        if m:
            heads.append(int(m.group(1)))
    missing = [n for n in range(0, 13) if n not in heads]
    if missing:
        v.append(f"B1: missing skeleton sections {missing} (found {sorted(set(heads))})")
    # B2: paragraph length
    for start, block in prose_blocks(lines):
        if len(block) > 3:
            v.append(f"B2: prose block at line {start} runs {len(block)} lines (>3)")
    # B3: numbers per sentence
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith(("#", "|", ">")) or re.match(r"^([-*+]|\d+\.)\s", s):
            continue
        for sent in re.split(r"(?<=[.!?。])\s+|(?<=다)\s+", s):
            nums = NUM_RE.findall(sent)
            if len(nums) > 2:
                v.append(f"B3: line {i}: sentence carries {len(nums)} numeric tokens (>2): {sent[:60]}…")
                break
    # B4: canary verdict consistency between section 1 and section 5 area
    def section_text(start_pat, end_pat):
        out, on = [], False
        for ln in lines:
            if re.match(start_pat, ln):
                on = True
            elif on and re.match(end_pat, ln):
                break
            if on:
                out.append(ln)
        return "\n".join(out)
    sec1 = section_text(r"^##\s+1\.", r"^##\s+2\.")
    sec5 = section_text(r"^##\s+5\.", r"^##\s+6\.")
    def canary_counts(t):
        m = re.search(r"경고\s*(\d+)\s*·\s*주의\s*(\d+)|주의\s*(\d+)[^\n]*경고\s*(\d+)", t)
        return m.group(0) if m else None
    c1, c5 = canary_counts(sec1), canary_counts(sec5)
    if c1 and c5 and c1 != c5:
        v.append(f"B4: canary verdict counts differ between §1 ({c1}) and §5 ({c5})")
    return v


def lint_digest(text: str):
    v = []
    lines = text.splitlines()
    # D1: 한눈 요약 block near the top, 3 content lines
    idx = None
    for i, ln in enumerate(lines[:15]):
        if "한눈 요약" in ln:
            idx = i
            break
    if idx is None:
        v.append("D1: no '한눈 요약' block in the first 15 lines")
    else:
        content = []
        for ln in lines[idx + 1:]:
            s = ln.strip()
            if not s:
                if content:
                    break
                continue
            if s.startswith("#"):
                break
            content.append(s)
        if len(content) != 3:
            v.append(f"D1: 한눈 요약 carries {len(content)} content lines (expected 3)")
    # D2: surge table with the required columns
    if "언급 급증" in text:
        tbl = [ln for ln in lines if ln.strip().startswith("|")]
        joined = "\n".join(tbl)
        for col in ["종목", "언급 채널 수", "전일 채널 수", "7일 평균"]:
            if tbl and col not in joined:
                v.append(f"D2: surge table missing column '{col}'")
        if not tbl:
            v.append("D2: 언급 급증 present but no markdown table found")
    # D3: deep-dive sub-headings
    if "심층" in text:
        for sub in ["사실 체인", "전파 경로", "반대 논거", "확인"]:
            if sub not in text:
                v.append(f"D3: 심층 분석 missing sub-heading '{sub}'")
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--kind", choices=["brief", "digest"], default="brief")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    text = open(args.file, encoding="utf-8").read()
    violations = lint_brief(text) if args.kind == "brief" else lint_digest(text)
    if args.json:
        print(json.dumps({"file": args.file, "kind": args.kind, "violations": violations},
                         ensure_ascii=False, indent=2))
    else:
        if violations:
            print(f"{len(violations)} violation(s) in {args.file}:")
            for x in violations:
                print(" -", x)
        else:
            print(f"PASS: {args.file}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
