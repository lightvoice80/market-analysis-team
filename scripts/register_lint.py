#!/usr/bin/env python3
"""register_lint.py — 신뢰형 말투 (trust-conveying register) linter for Tier 1/2 reports.

Enforces Presentation standard rule 6 of the Market Analysis Team skill, which
used to exist only as prose:

  (1) No 해요체·구어체 sentence endings in reports (예요/거예요/죠/해요 ...).
      "~입니다" overuse is reported as a density warning, not a hard fail,
      because labels and tables legitimately contain it.
  (2) No hype adjectives or feeling-words (놀라운, 압도적, 대단한, ...).
      A claim carries a number or a condition, or it is not made.
  (3) No unconditional hedging ("~것 같다", "~수도 있다" with no number or
      named condition in the same sentence). A conditional attached to a
      number or a dated/named condition passes.
  (4) First person, where needed, is "본 분석은 / 본 분석의" — never
      "제 생각은 / 내 판단은".

Usage:
    python3 register_lint.py <report.md> [--json]

Exit code: 0 = no hard violations, 1 = hard violations found.
Warnings (hedging without an obvious number, 입니다 density) are reported
but do not fail the run unless --strict is given.
"""
import argparse
import json
import re
import sys

# --- (1) casual endings -----------------------------------------------------
# Sentence-final casual endings. Matched at the end of a sentence (before
# terminal punctuation / quote / end of line).
CASUAL_ENDINGS = [
    r"(?:예요|이에요|에요|거예요|게예요|이죠|그렇죠|하죠|맞죠|죠)",
    r"(?:해요|돼요|있어요|없어요|돼요|와요|가요|봐요|줘요|해봐요)",
    r"(?:합니다요|입니다요)",
    r"(?:~예요|~거예요)",
]
CASUAL_RE = re.compile(
    r"(?:^|[\s\"'“”\(\[])(?:[가-힣A-Za-z0-9]+?)(?:예요|이에요|에요|거예요|이죠|그렇죠|하죠|맞죠|해요|돼요|있어요|없어요|와요|가요|봐요|줘요)(?=[\s\.\!\?\"'”\)\]]|$)"
)

# --- (2) hype adjectives ----------------------------------------------------
HYPE_WORDS = [
    "놀라운", "놀랍게", "압도적", "대단한", "대단히", "엄청난", "엄청나게",
    "경이로운", "무려", "폭발적인 성장", "폭발적 성장", "어마어마한",
    # note: "미친" is deliberately excluded — it false-positives on the
    # ordinary verb form "못 미친다" (falls short of).
]
HYPE_RE = re.compile("|".join(re.escape(w) for w in HYPE_WORDS))

# --- (3) unconditional hedging ----------------------------------------------
HEDGE_RE = re.compile(r"(것\s*같|것입니다만|수도\s*있|일\s*수도|할\s*수도|일지도|할지도|아닐까)")
NUMBER_OR_CONDITION_RE = re.compile(
    r"(\d|%|달러|원|배|조원|억원|만주|분기|20\d{2}[-./년]\s*\d{1,2}|이하|이상|미만|초과|하회|상회|돌파|이탈)"
)

# --- (4) first person --------------------------------------------------------
FIRST_PERSON_RE = re.compile(r"(제\s*생각|내\s*판단|제가\s*보기에|저는\s)")

# --- 입니다 density ----------------------------------------------------------
IMNIDA_RE = re.compile(r"입니다(?=[\.\s\"'”\)\]]|$)")


def strip_code(text: str) -> str:
    """Remove fenced code blocks and inline code so code is not linted."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    return text


def lint_text(text: str) -> dict:
    clean = strip_code(text)
    hard, warn = [], []
    lines = clean.splitlines()
    imnida_count = 0
    sentence_count = 0
    for i, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "|", ">", "---")):
            continue
        sentence_count += len(re.findall(r"[\.\!\?]", line)) or (1 if stripped else 0)
        imnida_count += len(IMNIDA_RE.findall(line))
        for m in CASUAL_RE.finditer(line):
            hard.append({"line": i, "rule": "casual_ending", "match": m.group(0).strip(), "text": stripped[:120]})
        for m in HYPE_RE.finditer(line):
            hard.append({"line": i, "rule": "hype_adjective", "match": m.group(0), "text": stripped[:120]})
        for m in FIRST_PERSON_RE.finditer(line):
            hard.append({"line": i, "rule": "first_person", "match": m.group(0), "text": stripped[:120]})
        for m in HEDGE_RE.finditer(line):
            if not NUMBER_OR_CONDITION_RE.search(line):
                warn.append({"line": i, "rule": "unconditional_hedging", "match": m.group(0), "text": stripped[:120]})
    if sentence_count >= 10 and imnida_count / max(sentence_count, 1) > 0.5:
        warn.append({"line": None, "rule": "imnida_density",
                     "match": f"{imnida_count}/{sentence_count} sentences",
                     "text": "입니다 endings in over half of sentences — check for 합니다체 drift."})
    return {"hard": hard, "warnings": warn}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="warnings also fail the run")
    args = ap.parse_args()
    with open(args.path, encoding="utf-8") as f:
        result = lint_text(f.read())
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for v in result["hard"]:
            print(f"HARD line {v['line']}: [{v['rule']}] '{v['match']}' — {v['text']}")
        for v in result["warnings"]:
            print(f"WARN line {v['line']}: [{v['rule']}] '{v['match']}' — {v['text']}")
        print(f"register_lint: {len(result['hard'])} hard, {len(result['warnings'])} warnings")
    if result["hard"] or (args.strict and result["warnings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
