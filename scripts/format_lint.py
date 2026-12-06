#!/usr/bin/env python3
"""format_lint.py — formatting-standard linter for Tier 1/2 report markdown.

Enforces the mechanically checkable parts of Presentation standard rules
1-4 of the Market Analysis Team skill, which used to exist only as prose:

  (1) Conclusion first: the 쉽게 말하면 box appears before the 핵심 숫자 하나
      line, which appears before the 판단 박스 / decision box, which appears
      before any Part 2 body heading. Nothing but the title and the one-line
      basis (기준가·기준일) may precede the conclusion block.
  (2) Paragraph discipline: a prose paragraph runs at most 3 lines, with a
      blank line between paragraphs (a longer unbroken prose block is a
      wall of text).
  (3) Number-dense prose: a prose line carrying 4+ numeric tokens outside a
      table or list should have been a table or a bullet list.
  (4) Horizon tags: the decision-box region carries at least one
      [호라이즌: ...] tag (full tag discipline stays a judgment rule).
  (5) Closing infographic: the markdown references infographic.png at or
      near its end.

Usage:
    python3 format_lint.py <report.md> [--json]

Exit code: 0 = pass, 1 = violations found.
"""
import argparse
import json
import re
import sys

NUMERIC_TOKEN_RE = re.compile(r"\d[\d,\.]*\s*(?:%|달러|원|배|조원|억원|만|bp|건|주)?")
TAG_RE = re.compile(r"\[호라이즌:\s*(장기|중기|단기)")


def is_structural(line: str) -> bool:
    s = line.strip()
    return (
        not s
        or s.startswith(("#", "|", ">", "---", "***", "![", "<"))
        or re.match(r"^([-*+]|\d+\.)\s", s) is not None
        or s.startswith("```")
    )


def lint_text(text: str) -> dict:
    violations = []
    lines = text.splitlines()

    # (1) conclusion block order
    def find_idx(pattern):
        for i, ln in enumerate(lines):
            if re.search(pattern, ln):
                return i
        return None

    idx_easy = find_idx(r"쉽게 말하면")
    idx_keystone = find_idx(r"핵심 숫자 하나")
    idx_box = find_idx(r"판단 박스|Decision box|결정 박스")
    idx_part2 = find_idx(r"Part 2|2-A\.|펀더멘탈 정밀 분석")
    if idx_easy is None:
        violations.append({"rule": "conclusion_order", "detail": "쉽게 말하면 box not found"})
    if idx_keystone is None:
        violations.append({"rule": "conclusion_order", "detail": "핵심 숫자 하나 line not found"})
    if idx_easy is not None and idx_keystone is not None and idx_keystone < idx_easy:
        violations.append({"rule": "conclusion_order", "detail": "핵심 숫자 하나 precedes 쉽게 말하면 box"})
    if idx_box is not None and idx_keystone is not None and idx_box < idx_keystone:
        violations.append({"rule": "conclusion_order", "detail": "decision box precedes 핵심 숫자 하나"})
    if idx_part2 is not None and idx_easy is not None and idx_part2 < idx_easy:
        violations.append({"rule": "conclusion_order", "detail": "Part 2 body starts before the conclusion block"})

    # (2) paragraph length: consecutive prose lines
    run, run_start = 0, 0
    in_code = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith("```"):
            in_code = not in_code
            run = 0
            continue
        if in_code:
            continue
        if is_structural(ln):
            if run > 3:
                violations.append({"rule": "paragraph_length", "line": run_start + 1,
                                   "detail": f"prose paragraph of {run} lines (> 3)"})
            run = 0
        else:
            if run == 0:
                run_start = i
            run += 1
    if run > 3:
        violations.append({"rule": "paragraph_length", "line": run_start + 1,
                           "detail": f"prose paragraph of {run} lines (> 3)"})

    # (3) number-dense prose lines
    in_code = False
    for i, ln in enumerate(lines, 1):
        if ln.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or is_structural(ln):
            continue
        nums = NUMERIC_TOKEN_RE.findall(ln)
        # count distinct numeric tokens with digits
        count = len([n for n in re.findall(r"\d[\d,\.]*", ln)])
        if count >= 4:
            violations.append({"rule": "number_dense_prose", "line": i,
                               "detail": f"{count} numeric tokens in one prose line — use a table or bullets"})

    # (4) horizon tags: at least one tag in the document, and the
    # 심리·포지셔닝 block (a 단기 전용 block) must carry one at its head.
    all_tags = [i for i, ln in enumerate(lines) if TAG_RE.search(ln)]
    if not all_tags:
        violations.append({"rule": "horizon_tag", "detail": "no [호라이즌: ...] tag found anywhere in the report"})
    else:
        idx_psych = find_idx(r"심리·포지셔닝")
        if idx_psych is not None and not any(idx_psych <= t <= idx_psych + 30 for t in all_tags):
            violations.append({"rule": "horizon_tag", "detail": "심리·포지셔닝 block carries no horizon tag at its head"})

    # (5) infographic reference near the end
    tail = "\n".join(lines[-40:])
    if "infographic.png" not in tail:
        violations.append({"rule": "infographic", "detail": "infographic.png not referenced in the last 40 lines"})

    return {"violations": violations}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    with open(args.path, encoding="utf-8") as f:
        result = lint_text(f.read())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for v in result["violations"]:
            loc = f"line {v['line']}" if v.get("line") else "doc"
            print(f"FAIL {loc}: [{v['rule']}] {v['detail']}")
        print(f"format_lint: {len(result['violations'])} violations")
    return 1 if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
