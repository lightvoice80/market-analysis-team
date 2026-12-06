# Market Analysis Team

**An agent skill for structured stock, market, economy, and policy analysis — a five-specialist research team, a formula-live valuation modeling layer, and a verification loop that scores its own past estimates against filed actuals.**

This repository contains the analysis skill at the core of a personal AI-agent market-research operation run by one operator. The skill is written for the Meta Muse agent platform (`skill.yaml` + `SKILL.md` + Python helpers) and has been in daily use since 2026-12-01.

- **Designed and operated by** [lightvoice80](https://github.com/lightvoice80) — research design, rule-making, taxonomies, and all acceptance decisions are the operator's.
- **Implemented with an AI agent (Meta Muse)** under the operator's direction. The operator did not hand-write this code line by line; the implementation is agentic, and every load-bearing figure the system produces is required to trace to a primary source (a filing, an exchange print, an official release).

> Research only. Nothing produced with this skill is investment advice, and the daily briefings built on it carry no target prices or buy/sell recommendations by rule.

---

## What is in this repository

| Path | Contents |
|---|---|
| `SKILL.md` | The operating spec (≈55,000 characters): team briefs, evidence rules, the modeling standard, report format, and quality gates. |
| `skill.yaml` | Skill registration metadata. |
| `scripts/` | 15 Python helpers: data fetchers, the model builder, calculators, and lint/drift checks. |
| `references/estimates_log_schema.md` | The data contract for the estimates log (schema v2) — the record every model run is scored against later. |

The surrounding production system (briefing schedules, Telegram collection pipelines, report ledger data, estimates-log data) is **described below but not included** — only the skill's code, spec, and methodology are published here.

## The team

A TradingAgents-style panel of five specialists, briefed in parallel and weighed into one sourced view:

- **Equity** — business, filings, driver decomposition, the revenue build, valuation vs peers.
- **Macro** — growth, inflation, rates and the curve, credit, cross-asset transmission.
- **Policy / geopolitics** — decisions and dates ahead, which assets each outcome helps or hurts; prediction-market prices included as a labeled lane.
- **Quant** — returns, volatility, drawdowns, computed beta, a standard indicator set; a guardrail bans windowed indicators on under-~20-session histories.
- **Risk** — argues against the emerging view; for full analyses it runs as three challengers (aggressive / neutral / conservative) in parallel.

A sentiment lane joins single-stock and market questions when its sources are reachable. Standing rules: every figure carries a source and an as-of date; an empty lane softens the conclusion by one notch instead of passing silently; forward questions are answered with bull / base / bear scenarios and a stated condition that would change the judgment.

The spec also contains a **move-cause analysis protocol** (급등락 원인 분석): for any "why did it move" question, six-plus layers — prior-move premise, primary-source catalyst tracing, event–price timestamp matching on intraday bars, volume signature, same-day analyst actions, rotation, and the social/rumor layer — must each be checked or explicitly named as unchecked before a conclusion is stated. A macro-only answer is defined as an incomplete answer.

## Data layer

Primary sources first; aggregators are cross-checks, never the base.

| Route | Helper | Notes |
|---|---|---|
| OpenBB (yfinance provider) | `scripts/obb_fetch.py` | First stop for price series; US tickers and Korean `.KS`/`.KQ` suffixes; no API key. |
| KRX OPEN API | connector helper `krx_fetch.py` (not in this repo) | Official Korean exchange daily data. Approval is two-stage: an auth key alone returns 401 until each service is applied for separately. The API does not carry investor flows, short-sale balances, or foreign holdings. |
| SEC EDGAR | `scripts/edgar_fetch.py` | Filing-level line items from `data.sec.gov`, no key. Preferred over statement aggregates — e.g. it separates operating-lease liabilities that yfinance folds into "total debt". |
| DART (Korean filings) | `scripts/dart_web_fetch.py`, `scripts/dart_fetch.py` | Primary route scrapes the public DART viewer (no login) and was reconciled won-for-won against browser-verified filings. The OpenDART API route exists but is transport-blocked from the reference server environment; key handling is via a secure-vault surrogate — no key value appears in any file (see `scripts/OPENDART_SETUP.md`). |
| Consensus — Korea | `scripts/consensus_fetch.py` | FnGuide Company Guide (targets with institution count, median and range — never a bare mean) cross-checked with the Naver Finance API. |
| Consensus — US | `scripts/consensus_fetch_us.py` | yfinance analyst data cross-checked with the Nasdaq ratings API. |
| Sector ETF closes (KR) | `scripts/naver_etf_fetch.py` | Same-day sector-ETF closes from the Naver mobile API, labeled as such and cross-checked against KRX official data the next morning. |
| Statement diagnostics | `scripts/fundamental_calc.py` | Margins, DuPont ROE, ROIC, accruals, FCF conversion, CCC, Altman Z″, Piotroski F — missing inputs return `null` with a reason, never an estimate. |
| Beta | `scripts/beta_calc.py` | Beta is computed by regression (3-year monthly), never picked from a vendor range; vendor betas are kept as a cross-check. |

**Close-confirmation discipline** (a standing rule, adopted after a real error): a Korean close counts only if it comes from press close reports cross-checked in 2+ outlets, an OpenBB/yfinance regular-session close, or a Naver `marketStatus=CLOSE` value for ETFs only. Intraday snapshots and estimated closes are banned as closes, and close-dependent judgments stay labeled provisional (잠정) until every input is a confirmed close.

## Modeling layer

`scripts/model_build.py` takes an assumptions JSON and emits a **live-formula Excel workbook** (edit an input and every derived value moves) plus a summary JSON. Target prices may only come from its output.

- **Tier 0** — narrow question or missing data: no model; the decision header states why.
- **Tier 1** (default) — driver-based revenue build, forward-multiple valuation, implied expectations; 4 sheets.
- **Tier 2** (new/deep coverage) — Tier 1 plus linked income/FCF build, DCF cross-check, sensitivity table; 7 sheets, plus an optional 8th Monte Carlo sheet.

Conventions enforced by the builder or the spec:

- Revenue is built from drivers (price × volume for commodity businesses such as memory) — building from a single total growth rate is prohibited.
- Scenario probabilities must sum to 100% (the builder rejects otherwise); terminal value above 80% of DCF value raises a mandatory warning.
- For cyclicals, the primary DCF is a **cycle-normalization fade DCF** (growth and FCF margin fade to mid-cycle over five extra years); the peak-cycle DCF is demoted to an upper-bound reference.
- EV/EBITDA uses **opening (valuation-date) net cash**, never undiscounted exit-year rolled cash (the retired figure is still printed for transparency).
- Issuers with preferred shares (the Korean large-cap norm) deduct the preferred claim at market value before dividing by common shares.
- SBC-heavy issuers: the SBC add-back pairs with share-count dilution in the roll-forward — never both ignored, never double-counted.
- **Monte Carlo supplement** (optional): Bear/Base/Bull sampled as triangular distributions, 10,000 draws, reporting P10–P90 and a below-reference-price probability — an auxiliary indicator only, always shown next to the discrete-scenario probability; it never moves the headline target or rating.
- Consensus figures are cited with source, as-of date, and institution count, with median and range beside the mean.

**Worked example (Samsung Electronics, model v4, 2026-12-03).** Base figures verified line-by-line against DART filings (the verification caught one real error: a preferred-share count that matched no filing date). Probability-weighted targets: P/S 226,164 KRW · EV/EBITDA 288,566 KRW · faded DCF 429,802 KRW; practical anchor 226,164–288,566 KRW. FnGuide consensus at the time: 22 institutions, mean target 458,182 KRW.

## Verification loop

Every completed model is written to an **estimates log** (schema in `references/`, data not published): base figures, scenario probabilities, the weighted target, a frozen consensus snapshot, dated check events, and a **keystone** — the single filing-verified figure the judgment stands on, with its next check date and kill condition.

- A weekly verification job appends **closure records** after earnings: filed actuals vs the frozen estimates, signed error percentages for revenue / operating income / EPS — keystone outcome reported first. Original entries are never edited; closures are appended.
- Plan-level expected returns are computed mechanically by `scripts/expected_return_calc.py` (it rejects inputs whose scenario probabilities do not sum to 1.0). As a regression check, it reproduces the Anthropic (ANT) model's probability-weighted target of **$149.82** exactly from the published inputs.
- Practical trade plans attached to Tier 2 reports are logged the same way and scored like estimates.

## Quality governance

The spec is maintained like code, because rules a machine can check should not live as prose:

- **Checks before prose.** Three mechanical checks were built and tested first — `scripts/register_lint.py` (report register/tone), `scripts/format_lint.py` (report format, horizon tags, infographic presence), `scripts/expected_return_calc.py` (above) — and only then was the prose they enforce removed.
- **Prune audit #1 (2026-12-05), this skill:** 91 rules classified; `SKILL.md` went from 62,941 to 54,736 characters (**−13.0%, measured** — an earlier 26–31% projection was not met because the audit's per-rule counts were inflated, which was reported openly). A blinded evaluation (2 replay tasks + 1 holdout × 3 document conditions × 3 runs, 18-item PASS/FAIL checklist, independent graders) found the pruned spec equal to the full one; one section whose score dropped was restored byte-identical under a pre-registered revert rule.
- **Prune audit #2 (2026-12-06), the briefing bodies + digest spec:** the three briefing bodies proved to be 95.3–98.2% one shared template, so the real risk was drift, not length. A drift check (`scripts/brief_drift_check.py`) now guards the shared blocks; measured result 61,522 → 59,184 characters (−3.8%), with the templating scenario deliberately **not** applied (self-contained cron bodies would gain a single point of failure). Blinded eval again showed the revised documents at or above the originals, with one partial revert where a deleted bullet had also carried a still-live duty.
- **Recursive self-improvement (RSI) loop:** measurement and proposals are automatic (weekly verification; a quarterly retrospective that drafts calibration proposals with their evidence); **rule changes apply only after the operator approves them in chat**. With fewer than 3 closures the retrospective reports "insufficient data" and proposes nothing.

## The operating system around the skill (described, not included)

The skill is the analysis core of a larger daily operation. Its schedules, pipelines, and data stay private; the shape is public because it is the methodology's context:

- **Market briefings** — three per weekday (Korea pre-open 07:00, Korea close 16:00, US pre-open) run as a 24-hour relay: each edition verifies the previous edition's handoff questions, traces the top transmission chains across five fixed channels (rates/USD, risk sentiment, real assets, fund flows, policy), and applies an attention/smart-money lens set. Research-level only — no target prices, no recommendations; the operator's own holdings are excluded.
- **Telegram digest system** — 256 finance channels (of 396 chats) collected daily; six digest editions per weekday plus intraday surge alerts, ranked by distinct-channel spread rather than raw post counts, with a signal lifecycle (open → closed on mention decay, price reversal, or a passed check event) and a Friday quantified scorecard on confirmed closes only.
- **Report ledger** — 1,105 broker-report entries (2026-11-20 – 12-04 backfill) collected primarily from Naver Research, classified under an operator-designed 8-category taxonomy with importance grades (S/A/B/C) reserved for stock reports carrying an opinion and a target price; a target price is never listed without its rationale chain.
- **Radars** — a weekly next-year leaders radar (six themes) and a tenbagger radar screening for neglected names with quietly improving filings, a structural tailwind, and a dated catalyst; "no pass this week" is a valid result.

## Layout & use

This is a Meta Muse skill package. In that environment the folder is registered as a custom skill: `skill.yaml` declares it, the agent loads `SKILL.md` when a stock/market/economy/policy question arrives, and the helpers run under Python 3.12 (the OpenBB helpers inside an OpenBB venv).

```text
market-analysis-team/
├── SKILL.md            # the operating spec
├── skill.yaml          # registration
├── scripts/            # fetchers, model builder, calculators, lints
└── references/         # estimates-log schema (data contract)
```

Most fetchers need no credentials (OpenBB/yfinance, EDGAR, DART viewer, FnGuide/Naver pages). The KRX OPEN API and OpenDART routes need the operator's own free API keys, held in a secure vault and never in files — see `scripts/OPENDART_SETUP.md` for the key-handling design. Paths in the spec that refer to operator-local connectors and data files are marked as not included in this repository.

## License

MIT — see `LICENSE`.

---

## 한국어 소개

개인 AI 에이전트 기반 시장 분석 시스템의 핵심 분석 스킬입니다. 5인 전문가 팀(주식·거시·정책/지정학·퀀트·리스크)이 출처와 기준일이 붙은 수치로 분석하고, `model_build.py`가 살아 있는 수식의 엑셀 워크북으로 밸류에이션 모델(Tier 0/1/2, 시나리오·DCF·Monte Carlo)을 만들며, 완성된 모델은 추정치 로그에 기록되어 실적 발표 뒤 실제 공시 수치와 대조·채점됩니다. 스킬 문서 자체도 코드처럼 관리합니다 — 기계가 검사할 수 있는 규칙은 린트 스크립트로 옮기고, 두 차례의 prune 감사와 블라인드 평가로 품질을 검증했으며, 규칙 변경은 운영자 승인 없이는 적용되지 않습니다. 브리핑·텔레그램 다이제스트·리포트 대장 등 주변 운용 시스템은 README에 설명만 있고 코드와 데이터는 공개하지 않습니다. 설계와 운영은 lightvoice80, 구현은 AI 에이전트(Meta Muse)와의 협업입니다. 투자 권유가 아닌 리서치 도구입니다.
