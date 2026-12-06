# Estimates log schema (추정치 로그 스키마)

Owner of the data contract for the operator-local `estimates_log.jsonl` (the data file itself is not included in this repository).
Moved out of SKILL.md on 2026-12-05 (prune): SKILL.md keeps the recording
obligation and the verification priorities; this file owns the field
definitions. The weekly verification cron and the quarterly calibration
retrospective read this file together with the log.

## Entry record (written when a model completes)

Base fields: `date`, `ticker`, `target_fy` (target fiscal year), my revenue
estimate, scenario probabilities, probability-weighted target, reference
price, the top two assumptions, the invalidation condition, and `status`;
after earnings, the actual and the error rate against the estimate are
recorded through a closure record (below), never by editing the entry.

Schema v2 additions (Phase 3, 2026-12-03):

- `estimate_period_type` — "annual" or "quarterly".
- `my_op_estimate_base`, `my_eps_estimate_base` — the base-case operating
  income and EPS estimates, so all three error metrics (revenue, OP, EPS)
  can be computed later.
- `horizon_months`.
- `consensus_snapshot` — {source, as_of, institutions, target_mean,
  target_median, fy_revenue, fy_op, fy_eps} captured from the standard
  consensus source at analysis time, never refreshed afterwards, so
  verification can measure both our error and the consensus's own error
  from the same frozen point.
- `check_events` — [{date, label}] dated checks such as the next earnings
  release.

Since 2026-12-05:

- `keystone` — {figure, source, period, check_date, death_condition} naming
  the single filing-verified figure the judgment stands on (the 핵심 숫자
  하나 of the report's Part 1).
- `expected_return` records — appended by the 실전 매매 플랜 expected-return
  computation (see `scripts/expected_return_calc.py`), referencing the plan,
  so the quarterly retrospective can score them like estimates.
- `trade_plan` note on the stock's entry — {strategy type, entry zones,
  structural exit level, checkpoints, plan date}.

## Closure record (appended by verification; originals are never edited)

- `closes` — points at the entry's date+ticker+target_fy.
- `actuals` — {revenue, op, eps, source, source_date, route}.
- `errors_pct` — signed {revenue, op, eps}.
- `scenario_hit`, `invalidation_triggered`.
- `price_outcome` — {status "pending" until the horizon ends, then "final"
  from a confirmed close only}.
- `closure_reason` — "earnings_verified", "superseded", "horizon_reached",
  or "invalidated".

Rules: an entry superseded by a revision is closed with closure_reason
"superseded" and leaves the verification queue. An actual that cannot be
confirmed from a filing is never estimated — the entry stays open.

## Verification priority

A verification closure reports the keystone figure's outcome FIRST, before
the revenue/OP/EPS error lines: whether its latest print held, crossed its
death condition, or has not printed yet.
