# Strategies extracted from abhij1306/algotrading ("HAT")

Source: https://github.com/abhij1306/algotrading (main, read 2026-12-01).
Primary source files: `backend/app/hat/engine/strategy/seeds/*.yaml`, `docs/decisions.md`,
`docs/plans/*.md`, `docs/invariants.md`.

## Read this first: what "tested" means here

The repo contains **no backtest results**. There is no equity curve, CAGR, drawdown, win rate or
expectancy for any strategy (run outputs live under `HAT_DATA_ROOT`, which is gitignored; only an
`example_run.json` schema sample is committed). So every strategy below is "tested" only in the
sense that the repo has a backtest engine and a spec for it. What the repo does record:

| Strategy | Evidence in repo |
| --- | --- |
| S6 Momentum rotation | Only one with a stated study: parameters are "the pick of the in-sample pandas study, 2016-2024". The study itself is `momentum/REPORT.md` in a different repo and is not included. Live on paper. |
| S1 Minervini | Backtest plan with in-sample 2016-2021 and hold-out after. One remark that S1 has a "~35% win rate" at a fixed size (`decisions.md`, Research variants). No numbers. |
| S2 Qullamaggie | Refinement plan: in-sample 2022-2024, hold-out 2025+. No numbers. |
| S3, S4, S5 | Seeds marked Research. No evidence of results. |
| ETF overlay | Plan and engine only (`backtest/overlay.py`, `tax.py`). No results. |

Treat all parameters as unvalidated. Any numbers you want, you would have to produce yourself.

Common to all (the universe stage): NSE series EQ/BE, 20-day average turnover >= Rs 10 cr,
close >= Rs 50 (S2 uses ADR >= 4% instead of the price floor), ordinary equity only, point-in-time
NIFTY 500 membership, delisted names kept.

---

## S6 `momentum-rotation` (cross-sectional momentum, monthly)

Closest to your existing Sharpe/ETF work.

- **Rebalance:** month end, trade at the next 09:20 price (the backtest uses the open).
- **Score `riskadj`:** mean of the cross-sectional z-scores of the 6-month (126 sessions) and
  12-month (252 sessions) returns, each divided by annualised volatility (252 sessions). Returns
  skip the most recent 21 sessions. Dividend-adjusted closes. Needs >= 240 bars.
  Alternatives in code: `r12_1`, `r6`, `hi52`.
- **Selection:** top 20, with a hold buffer: keep a holding while it ranks within 40, then fill
  to 20 best first.
- **Weighting:** equal weight, reset each month (`reweight: true`); skip any order smaller than
  2% of the target (`min_change_pct`).
- **Exits:** by rank only. No stop, no per-trade risk cap. Also demerger, delisting, suspension.
- **Market filter:** off by default (`market_filter: false`; if on, NIFTY 500 close above a
  rising 200-day SMA, else all cash).
- **Optional levers added later (all off by default):**
  - `max_per_industry: N`, with `unknown_industry: free | bucket`. Both choices are biased.
    `bucket` tilts toward survivors, which is a look-ahead in effect.
  - `scale_down: {checks, when, keep_fraction}`: trim holdings on a regime-rule fire between
    rebalances.
  - Liquidity floor, `score_skip` (was riskadj_skip), inverse-beta weights, tranches, band
    refusal, impact cost (`--impact-bps`), and a point-in-time fundamentals screen (quality and
    value).
- **Costs/fills:** rotation orders at 09:20, measured median open-to-09:20 move used for slippage.

## S1 `stage2-contraction-breakout` (Minervini VCP)

- **Regime:** NIFTY 500 close above a rising 50-day SMA (rising over 10 sessions).
- **Trend template (all hard):** close > SMA150 and SMA200; SMA150 > SMA200; SMA200 rising over
  21 sessions; SMA50 > SMA150 and SMA200; close > SMA50; close >= 30% above 52-week low; within
  25% of the 52-week high; RS rank >= 70.
- **Score (threshold 0.6):** RS rank scaled 70 to 95 (weight 1); VCP (weight 2): 2 to 6
  contractions, each <= 0.75 of the prior, final depth <= 10%, 120-day lookback, volume dry-up
  < 0.7 of the 50-day average. Close must still be at or below the pivot.
- **Trigger:** 5-minute break of the pivot with volume pace >= 1.5x the 50-day average.
  Max chase 5%.
- **Stop:** below the final contraction low minus 0.5%. Skip the trade if the stop is more than
  8% away.
- **Exits, in order:** hard stop; stop to breakeven at +2R; sell 33% at +3R; sell all on a close
  below SMA50; time stop (15 days, min 1R) disabled.
- **Sizing (risk policy):** 0.25% risk per trade, 20% max position, 6 positions.
- **RS rank (plan doc):** 0.4 x ret63 + 0.2 x ret126 + 0.2 x ret189 + 0.2 x ret252, percentile
  across the eligible universe, point in time.
- **Planned extra setups** (`docs/plans/s1-minervini-setups.md`, specified, results not
  present): cup completion cheat and low cheat, cup with handle, power play (high tight flag,
  >= 100% thrust in under 8 weeks), primary base for recent listings. Plan-doc exits differ
  (breakeven +2.5R, 50% at +3R, then close below SMA20, 1% risk, 25% max position); several
  thresholds are marked "[mine]", meaning the author's own choice, not from the source.

## S2 `momentum-breakout-ep` (Qullamaggie breakout plus episodic pivot)

- **Universe:** ADR(20) >= 4%.
- **Regime:** NIFTY 500 SMA10 and SMA20 both above their values 3 sessions ago, SMA10 > SMA20.
- **Playbook A, breakout:**
  - Hard: momentum rank in the top 2% over any of the 21, 63 or 126 session windows; a prior
    move of >= 30% within 21 to 63 days.
  - Score (threshold 0.6): consolidation of 5 to 15 days within a 15% range with higher lows
    (weight 2); price surfing the 10/20 MAs within 5% (weight 1).
  - Trigger: 5-minute break of max(consolidation high, opening-range high) with volume pace
    >= 1.5x. Filters: ADTR multiple <= 1.0, max chase 2%. Stop: low of day.
- **Playbook B, episodic pivot (built from the pre-open scan):**
  - Neglect: 63-day return <= 30%.
  - Trigger: gap up >= 10%, early volume >= 0.5x ADV20, a catalyst (NSE announcement) within 24
    hours, then a break of the opening-range high. Filters: ADTR multiple <= 1.5, max chase 2%.
    Stop: low of day.
- **Exits:** hard stop; sell 33% after 3 days if in profit; stop to breakeven after the partial;
  sell all on a close below SMA10 (SMA20 for slower stocks).
- **Sizing:** 0.25% risk, 25% max position, 6 positions.

## S3 `darvas-box-breakout` (Research)

- Regime: NIFTY 500 above a rising 50-day SMA.
- Setup: box top = 252-session high, unexceeded for 3 sessions; box bottom = the low after it,
  unbroken for 3 sessions; box at most 60 sessions old and at most 8% deep.
- Trigger: 5-minute break of the box top, volume pace >= 1.5x. Max chase 2%.
- Stop: under the box bottom minus 0.5%, capped at 10%.
- Exits: hard stop; trailing stop under the 10-day swing low (sells all).

## S4 `trend-pullback-ema` (Research)

- Regime: NIFTY 500 above a rising 50-day SMA.
- Setup: RS rank >= 80; close > SMA50; SMA50 > SMA200; SMA50 rising 10 days and SMA200 rising
  21 days; pullback of 2 to 10 sessions after the 11-session high, on volume below the 50-day
  average, with the low within 1% of a rising 10 or 20 EMA and the close no more than 2% under it.
- Trigger: break of the pullback day's high. Max chase 2%.
- Stop: under the pullback low minus 0.5%, capped at 8%.
- Exits: hard stop; breakeven at +2R; trailing 10-day swing low; sell all on a close below SMA50.

## S5 `rsi2-uptrend-reversion` (Research, Connors-style)

- Regime: NIFTY 500 above a 200-day SMA that has risen over 21 sessions.
- Setup: close > SMA200 and RSI(2) < 10. Pivot is the signal close.
- Trigger: next session trades back above the signal close. Max chase 2%.
- Stop: 3 x ATR(14), the author's choice (Connors uses no stop).
- Exits: hard stop; sell all on a close above SMA5 (the snap-back); time stop at 10 sessions.

## ETF overlay (portfolio level, not a standalone strategy)

Tests whether parking idle cash in ETFs improves after-tax risk-adjusted results of S1/S2.
Variants fixed in advance, no tuning:

- V0: strategy alone, idle cash earns nothing.
- V1: LIQUIDBEES always.
- V2: NIFTYBEES always.
- V3: regime switch, NIFTYBEES risk-on and LIQUIDBEES risk-off.
- V4: as V3 but GOLDBEES when its own band rule is on.
- Benchmarks: B1 buy-and-hold NIFTYBEES, B2 regime sleeve alone, plus NIFTY 50 and 500 TRI.
- Adoption rule: V2, V3 or V4 only if after-tax MAR beats V1's and max drawdown is no worse than
  B1's. Windows: in-sample 2016-2021 for S1/combined (S2: 2022-2024), hold-out only after
  approval.

## Methodology worth copying (from `docs/backtests/process.md`)

- In-sample for choosing, hold-out read once, refused if the config changed.
- Every in-sample run with new parameters counts as a trial for a deflated Sharpe ratio gate.
  Promotion needs DSR probability >= 0.95 and 200 live trades.
- Hold-out expectancy must be >= 0.5x in-sample expectancy.
- Minimum trades: S1 setups 30, S2 variants 40. Below that, report "too few to judge".
- Results always include CAGR ex top-5 trades and the top-5 share of P&L.
- Known look-ahead is flagged in code (`lookahead_full_day_volume`, daily-bar estimates recorded
  as `ESTIMATE_GAPS`).

## Key caveats

- All defaults are author-chosen; the repo lists them as "awaiting owner confirmation".
- Rotation is the only strategy with a stated parameter-selection study, and that study (2016-2024
  in-sample, per the seed comment) is not in this repo, so you cannot check for overfitting.
- The seed comment says top 20 / monthly / buffer 40 were picked in-sample. Treat that as a
  fitted parameter set, not a validated one.
