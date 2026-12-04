# ETF-Theme Stock Sleeve — Specification and Validation Plan

> **Date:** 2026-12-01 · **Status:** **v1.0 FROZEN on 2026-12-01** — parameters in A3 and decision thresholds in B6 are locked; any later change is a new labelled experiment, not an edit. **No code written; nothing live is changed.**
> **Frozen defaults accepted with the freeze:** regime rule R1 primary (R2 only as experiment E3); paper capital ₹10,00,000; post-tax view uses a tax rate to be supplied (reporting only, not part of the B6 decision tests); NSE constituent files will be downloaded only with your explicit go-ahead at the start of Phase 0.
> **v0.2 change:** broad-market ETFs (Nifty 50/100/200/500, Sensex, Next 50 and similar) are now **included** as eligible themes (v0.1 excluded them). Edits are in A3, A4 Steps 1/3/5, A9, B2, B4 (new E8), the risk register and Part E.
> **Origin:** your 4-step idea (rank top-5 ETFs with regime check → pool their constituents → composite-rank the pool → buy top 15, rebalance monthly), revised after the critique in this session.
> **Related:** `ETF_to_Stock_Momentum_Analysis.md`, `ETF_Top_Stocks_Shortlist_Analysis.md`, `ETF_Momentum_Strategy - v2.md`, `ETF_Rotation_Sleeve.md`.
> **Not financial advice.** Anything stated about your existing strategies comes from your own docs and logs; none was re-run for this draft.

---

## Part A — Specification

### A1. Purpose and hypothesis
**Hypothesis (H1):** restricting a stock universe to the constituents of currently-trending *distinct* themes (as ranked by the existing ETF engine) and then ranking those stocks by the existing Sharpe composite produces a portfolio that is (a) liquid, (b) theme-confirmed, and (c) better than simply holding the source ETFs, net of costs.

**Hypothesis the sleeve does NOT claim:** that it beats the unconstrained Sharpe engine. It is a constrained version of it. If it also beats it, that is a bonus; the realistic adoption case is a **lower-risk, higher-capacity sleeve**.

### A2. Naming and isolation
- Working name: **ETF-Theme Stock Sleeve (ETS)**.
- Paper-trade only to start. Reads existing outputs; **never writes** to the live tradelog, positions ledger, `holdings_log.json`, or the Sharpe ledgers. Own state file and own config (same pattern as the rotation sleeve).

### A3. Frozen parameters (pre-registered defaults)

| Parameter | Value | Note |
|:---|:---:|:---|
| `K_THEMES` | 5 | distinct indices selected |
| `K_KEEP` | 7 | an incumbent's theme stays valid while ranked ≤ 7 (hysteresis) |
| `K_MAX` | 7 | widen to this if the pool is too small |
| `POOL_MIN` | 40 | eligible stocks required before filling slots |
| `N` | 15 | target positions |
| `THEME_CAP` | 5 | max positions per sector / thematic / factor theme |
| `BROAD_ELIGIBLE` | yes | **changed in v0.2**: broad-market and size indices can be selected as themes |
| `BROAD_THEME_CAP` | 5 | max positions attributed to any one broad/size family (new, pre-registered) |
| `BUFFER_RANK` | 25 | incumbent kept if still ranked ≤ 25 in the eligible pool |
| `QUALITY_FLOOR_PCTL` | 75 | full-universe `SHARPE_ALL` percentile minimum |
| Residual-momentum floor | > 0 | `RES_MOM` |
| Max distance below 52-wk high | 25% | same as the existing engines |
| Weighting | equal, 1/N each (6.67%) | unfilled slots stay in cash |
| Cash proxy | liquid fund, 6% p.a. | same as the Sharpe engine |
| Costs (base case) | 0.25% one-way all-in, plus a fixed per-leg fee | sensitivities 0.15% and 0.40% |
| Rebalance | monthly | see A5 for timing |
| Regime check | weekly | see A6 |

Rule: **parameters are frozen before the first test** and not adjusted after results are seen (see Part B).

### A4. Selection pipeline

**Step 1 — Theme list (rebuilt every rebalance)**
1. Take the ETF ranking exactly as produced today (`RANK_INVESTABLE`: 50/50 Sharpe + Clenow z-scores, 52-wk-high screen).
2. **Remove ineligible ETFs before ranking:** LIQUID, gold, silver, debt/G-Sec/bonds, international (e.g. MAFANG, Hang Seng), and any ETF without an NSE constituent list. **Broad-market indices (Nifty 50/100/200/500, Sensex, Next 50, equal-weight and similar) are eligible themes** (v0.2). They are ranked on the same score as every other theme.
3. **Map each ETF to the index it tracks** (table `etf_to_index`); collapse funds that track the same index into one theme, using the fund with the highest 20-day median turnover as the representative price series.
4. **Map each index to a family** (table `index_family`): e.g. Nifty Bank, Private Bank, PSU Bank, Bank 10 → `BANKING`; Pharma, Healthcare → `HEALTH`. A family can hold only **one** theme (replaces the unreliable text sector labels, which today let three private-bank funds fill 3 of 5 slots). Broad and size indices get their own families so they cannot crowd the list: `BROAD_LARGE` (Nifty 50, Sensex, Nifty 100, Nifty 200, Next 50, top-N equal weight), `BROAD_ALL` (Nifty 500 and total-market style), `SIZE_MID` (Midcap indices), `SIZE_SMALL` (Smallcap indices). Because these indices overlap heavily (Nifty 50 ⊂ Nifty 100 ⊂ Nifty 500), at most one theme per broad/size family is chosen, and the specificity rule in Step 3 decides which theme a stock is attributed to.
5. Walk the ranked themes top-down, skipping a theme if its family is taken, until `K_THEMES` are chosen.

**Step 2 — Regime gate** (see A6) decides whether *new* positions may be opened.

**Step 3 — Build the pool**
- Pool = union of constituents of the selected themes (from the dated membership snapshot, A8).
- A stock in several selected themes is counted once. **Attribution by specificity (v0.2):** the stock goes to the most specific theme it belongs to (sector/thematic/factor first, then size, then broad); ties go to the higher-ranked theme. This stops a broad index from absorbing every stock, and it makes the theme caps meaningful (a pharma stock counts against the pharma cap, not the Nifty 100 cap).
- If the **eligible** pool (after Step 4) has fewer than `POOL_MIN` stocks, add themes down the list up to `K_MAX`.

**Step 4 — Eligibility (existing gates, unchanged)**
Series EQ, minimum price, minimum turnover, circuit-hit filter, ≤ 25% below 52-week high, then the **quality floor**: `SHARPE_ALL` percentile ≥ 75 across the *full* universe and `RES_MOM > 0`. A rejected stock is listed with its reason.

**Step 5 — Rank and choose**
1. Rank the eligible pool by the **full-universe** `SHARPE_ALL` (as produced by the Sharpe engine; never recomputed inside the pool). Tie-break: `RES_MOM`.
2. **Incumbents** are retained if they are still eligible, their theme is within `K_KEEP`, and their pool rank ≤ `BUFFER_RANK`.
3. Fill the remaining slots from the top of the ranking, respecting `THEME_CAP` (sector/thematic/factor themes) and `BROAD_THEME_CAP` (broad and size families), using the attribution from Step 3.
4. If fewer than `N` qualify, the unfilled slots stay in cash. Do not lower the floor to fill them.

**Step 6 — Orders**
Trade only the delta between current and target holdings. Names that remain are **not** sold and rebought. Skip drift trades under 0.5% of equity (as in the rotation sleeve).

### A5. Timing and execution
- **Signal:** the last trading day of the month, using that day's closing data.
- **Fill:** next trading day's close (conservative, removes look-ahead; the same convention must be used in the backtest).
- Never use a partial-month ranking.

### A6. Regime and risk controls
- **Regime:** Nifty 500 price versus its 50-day EMA (the live ETF rule), evaluated **weekly**.
  - **Primary rule (R1):** BEAR → no new buys; incumbents run until an exit rule fires (matches the live ETF engine).
  - **Pre-registered alternative (R2):** two consecutive weekly BEAR readings → liquidate everything, re-enter at the next monthly rebalance when BULL (matches the `v2_trend200` paper variant philosophy).
- **Stock exits (weekly), reusing the existing Sharpe-engine rules without change:** the hard-loss floor, the 52-week-high distance rule, and the rank-degradation rule as configured in `momentum_lib.py` / `Sharpe.py`. *Confirm exact values at implementation; do not invent new ones for this sleeve.*
- Any stock exited mid-month is **not replaced** until the next monthly rebalance (keeps turnover low and the test clean).

### A7. Output (new workbook `ETS_rankings.xlsx`, own file)
- **Theme sheet:** rank, index, family, representative ETF, theme score, selected/rejected reason.
- **Pool sheet:** every pool stock with theme, stock rank, `SHARPE_ALL`, `RES_MOM`, % from 52H, turnover, gates passed, rejection reason.
- **Target sheet:** the 15 targets, weights, `NEW/HOLD/SELL`, theme count vs `THEME_CAP`.
- **Diagnostics:** pool size, share of pool above the floor, weight share of banks vs other families, count in cash, turnover this month, regime.
- **Flags:** `POOL_THIN`, `THEME_CAP_HIT`, `REGIME_BEAR`, `STALE_MEMBERSHIP`.

### A8. Data requirements

| Data | Source | Notes |
|:---|:---|:---|
| ETF prices | `ETF_updated.xlsx` (live), `History_ETFs.xlsx` (10 yrs, 283 tickers, in the backtest folder) | ≥ 253 rows required, as in the rotation sleeve's hygiene rules |
| Stock prices, volume, composite | `NSEAll_updated.xlsx` / `NSEAll_rankings.xlsx` (CALCS) | the existing Sharpe outputs |
| ETF → index map, index → family map | **to be built by hand once** (`etf_to_index.csv`, `index_family.csv`) | current sector labels are inconsistent and unusable |
| Constituents and weights | NSE Indices constituent files and factsheets | verify the download URL pattern before relying on it; archive a **dated copy monthly** from day one |
| Index price history for theme ranking in the backtest | NSE index series | avoids the ETF-universe-in-2017 problem (B3) |

### A9. Known limitations of the spec
- Only ~50–70% of the stocks your unconstrained engine favours are in any ETF index, so the sleeve cannot reproduce those picks.
- **Broad themes weaken the "theme confirmation" idea (v0.2).** If a broad index (for example Nifty 500, about 500 stocks) is one of the 5 themes, the pool becomes very large and the sleeve gets close to the unconstrained engine restricted to roughly the top 500 stocks by market cap, with a 5-stock cap per broad family. Part of any result may then come from *size coverage* rather than from *theme selection*; baseline B1b and experiment E8 separate the two.
- Broad ETFs are ranked on the same absolute trend/Sharpe score as sector ETFs, so a broad index ranks high mainly when the whole market trends smoothly; in that case the sleeve is effectively a market-wide momentum portfolio.
- The ETF-ranking stage has shown a small edge on its own (your v2 doc: 12.2% vs 12.0% CAGR, benefit mostly lower drawdown), so it may add little beyond theme confirmation.
- Short-horizon reversal exists at the one-month point; the composite already spans 12/9/6/3 months, so no skip-month is added in v1 (candidate for a later, separately pre-registered test).

---

## Part B — Validation Plan

### B1. Principles
1. Everything in A3 is **frozen before the first run**. Any later change is a new, labelled experiment.
2. You have already run many variants on the same 10-year sample. Treat every extra experiment as a cost; report **all** results, not the best.
3. Conclusions come only from point-in-time-safe tiers (B3 Tier B and C). Tier A is a sanity check, not evidence.

### B2. Baselines (same engine, same costs, same buffer logic unless stated)

| ID | Portfolio | What it answers |
|:---|:---|:---|
| **B0** | Nifty 500 (price index) | does it beat the market? |
| **B1** | **Unconstrained top-15 by the same composite from the full universe** (monthly, same floor and buffer) | what does the ETF stage cost or add? (the key comparison) |
| **B1b** | **Unconstrained top-15 restricted to the top 500 stocks by market cap** (same composite, floor, buffer, costs) | isolates the effect of ETF *coverage* from ETF *theme selection*, now that broad themes are included |
| **B2** | Same sleeve with the ETF stage replaced by **random themes** of the same count and similar size (≥ 200 draws) | placebo — is the theme choice better than chance? |
| **B3** | Equal-weight holding of the K selected theme ETFs/indices, rebalanced monthly | does stock-picking beat just holding the ETFs? |
| **B4** | Sleeve with the buffer **off** (sell all, buy fresh 15 — your original rule) | quantifies the cost of full replacement |
| **B5** | The live ETF strategy and the Sharpe N750 engine from your own logs | context and correlation (for portfolio allocation) |

### B3. Test tiers (membership handling)

| Tier | Membership used | Status as evidence |
|:---|:---|:---|
| **A** | Today's constituents applied to the past | **Upper bound only** — look-ahead and survivorship bias |
| **B** | **Reconstructed point-in-time membership** via returns-based exposure: each month, regress each stock's trailing 252-day returns on non-overlapping index/theme returns (ridge or non-negative, orthogonalised to Nifty 500) and assign stocks to themes by exposure; validate the method on the months where true lists are known | Primary evidence for history; carries estimation error — report both outcomes and the disagreement rate with true lists |
| **C** | Archived monthly constituent snapshots, paper-traded forward | Real out-of-sample evidence; start immediately |

Theme ranking in the backtest should use **NSE index total/price series** (available since 2016 or longer), not ETFs that did not yet exist, so the theme universe is stable over time. Record the ETF-vs-index tracking difference as a check.

### B4. Experiments (all pre-registered)

| # | Experiment | Purpose |
|:--|:---|:---|
| E1 | Base spec (A3, R1) vs B0–B3 | primary result |
| E2 | Base spec vs B4 (buffer off) | cost of full monthly replacement |
| E3 | R1 vs R2 regime handling | regime rule choice |
| E4 | **Robustness grid**: `K_THEMES` ∈ {4, 5, 7}, `N` ∈ {12, 15, 20}, `THEME_CAP` ∈ {4, 5, 7}; costs ∈ {0.15%, 0.25%, 0.40%} | judge stability, **not** to pick the best cell |
| E5 | Ablations: no quality floor; no theme cap; no participation/breadth context; no regime | does each rule earn its place? |
| E6 | Placebo (B2) distribution vs the real result | is the edge distinguishable from noise? |
| E8 | **Broad themes on (default) vs off**, plus the share of months in which a broad family was among the selected themes | does allowing broad ETFs help, hurt, or just dilute the theme signal? Compare both against B1b |
| E7 | Sub-periods: 2017–2019, 2020–2022, 2023–2026 (and monthly rolling 12M) | stability |

### B5. Metrics (net of costs)
CAGR, volatility, max drawdown, Sharpe (rf 6%) and Sortino, Calmar, information ratio vs B0 and vs B1, hit rate, average holding period, monthly **turnover** and annual notional/equity, average pool size, % months in cash, theme concentration (max family share), correlation with the live ETF strategy and the N750 engine (monthly returns), worst month, and a **post-tax view** (approximate; short-term gains tax rate to be confirmed, shown separately from pre-tax results).

### B6. Decision criteria (set now, applied later)

| Outcome | Condition |
|:---|:---|
| **Adopt as an alpha sleeve** | beats B0 by ≥ 3 pts CAGR net (base cost), beats B3 by ≥ 2 pts, max drawdown ≤ B0's, beats ≥ 90% of placebo draws, positive vs B0 in ≥ 2 of 3 sub-periods, and the above holds in ≥ 70% of E4 grid cells |
| **Adopt as a capacity/risk sleeve** | fails the alpha test but: beats B0 on risk-adjusted return, has lower max drawdown than B1 **and** B0, correlation with the N750 engine ≤ 0.6, and turnover ≤ 10× equity a year |
| **Reject** | otherwise, or if only Tier A (not B/C) supports it |

*These thresholds are my proposal; change them now if you disagree, not after seeing results.*

### B7. Forward paper trading (Tier C)
- Minimum 6 months before any real capital; track the sleeve versus B0, B1 and B3 daily.
- Success = no breach of the pre-registered thresholds on the forward window, no data-integrity incidents, and live turnover within 20% of the backtest.

---

## Part C — Delivery Plan

| Phase | Work | Deliverable | Gate |
|:--|:---|:---|:---|
| **0 — Data audit** (≈ 2–3 days) | Build `etf_to_index.csv` and `index_family.csv` by hand; list every equity ETF and its index; download and **archive** constituent files for every selected-universe index; verify the NSE URL pattern; confirm exact exit-rule values in `momentum_lib.py` | mapping tables + first dated membership snapshot + a data-quality log | every equity ETF mapped or explicitly excluded |
| **1 — Spec freeze** (≈ 0.5 day) | You review this document; lock A3 and B6 | frozen spec, version-tagged | your sign-off |
| **2 — Backtest harness** (≈ 3–4 days) | Extend the existing weekly hold-and-replace engine into a monthly-signal / delta-trade engine with next-close fills, cost model and per-theme caps; unit tests for look-ahead | harness + tests | reproduces one known engine result first |
| **3 — Tier A + baselines** (≈ 2 days) | Run B0–B5 and E1–E2 on current constituents | Tier A report (labelled upper bound) | harness sanity only |
| **4 — Tier B** (≈ 4–5 days) | Implement returns-based membership; validate against known lists; rerun E1–E7 | full results pack incl. placebo and grid | decision per B6 |
| **5 — Go / No-go** | Apply B6; write a one-page decision memo | memo | adopt / adopt-as-capacity / reject |
| **6 — Paper sleeve** (≈ 3–4 days build) | Read-only module `etf_theme_stock_sleeve.py` + `ets_config.json` + own state file; a dashboard tab; tests | paper-trade running monthly with weekly checks | forward results per B7 |
| **7 — Review** (after ≥ 6 months) | Compare forward vs backtest; decide on real capital and sizing | review note | your decision |

*Estimates are rough effort for one developer and exclude waiting on data or your review time.* Phase 0 and the monthly snapshot archive should start **now**, since the forward evidence in Tier C cannot be created retroactively.

### Planned code components (for later, not written)
- `etf_theme_stock_sleeve.py` — selection + targets + state (read-only toward live files).
- `ets_backtest.py` — monthly-signal engine, baselines, placebo, grid runner.
- `tests/test_ets_*.py` — no look-ahead, one-theme-per-family, theme cap, buffer logic, cash for unfilled slots, delta-only orders, regime R1/R2, thin-pool widening, idempotent monthly update.
- Config files `ets_config.json`, `etf_to_index.csv`, `index_family.csv`, dated `constituents/YYYY-MM/*.csv`.

---

## Part D — Risk Register

| Risk | Impact | Mitigation |
|:---|:---|:---|
| Look-ahead / survivorship from current constituents | Inflated backtest | Tier B/C only as evidence; Tier A labelled upper bound |
| Overfitting to a 10-year single sample | False confidence | Frozen parameters, grid reported in full, placebo, forward test |
| ETF stage adds little | Pipeline ≈ B1 minus coverage | B1 comparison; capacity-sleeve outcome defined |
| Thin pool forces weak picks | Poor selection | quality floor + cash instead of filler |
| Theme concentration (e.g. banks) | One-sector drawdown | one theme per family, `THEME_CAP` |
| Broad themes dilute the theme signal (v0.2) | Sleeve becomes an unconstrained large/mid-cap momentum portfolio with extra steps | specificity-based attribution, `BROAD_THEME_CAP`, baseline B1b, experiment E8 |
| Constituent lists go stale between index rebalances | Wrong pool | monthly snapshot, `STALE_MEMBERSHIP` flag |
| Cost and tax drag | Net edge vanishes | buffer + delta trading; costs at 3 levels; post-tax view |
| Regime whipsaw | Missed rallies | weekly check, R1/R2 compared |
| Data glitches (bad prints) | Wrong signals | reuse existing hygiene rules (gap and non-positive price checks) |

---

## Part E — Decisions (Phase 1 spec freeze completed 2026-12-01)

*Status: items 1–4 resolved by the freeze; item 5 is a reporting input still to be supplied; item 6 needs your explicit go-ahead when Phase 0 starts.*

1. Approve or edit the frozen parameters (A3) and the decision thresholds (B6).
2. ~~Broad-market ETFs~~ — **decided: included** (v0.2). `BROAD_THEME_CAP = 5` **confirmed** (kept equal to `THEME_CAP`).
3. Regime variant: R1 as primary (default), R2 only as an experiment?
4. Paper-capital for the sleeve (the rotation sleeve uses ₹10,00,000; same here?).
5. Tax view: share the current short-term gains rate you want modelled (I have not verified it for FY 2026-27).
6. Okay to start archiving NSE constituent files monthly from now (Phase 0 starts the evidence clock)?

---

## Sources
- [Moskowitz & Grinblatt, "Do Industries Explain Momentum?" (1999)](https://onlinelibrary.wiley.com/doi/abs/10.1111/0022-1082.00146)
- [Ben-David, Franzoni & Moussawi, "Do ETFs Increase Volatility?" (2018)](https://onlinelibrary.wiley.com/doi/abs/10.1111/jofi.12727)
- [Novy-Marx, "Is momentum really momentum?" (2012)](https://www.sciencedirect.com/science/article/abs/pii/S0304405X11001152)
- [NSE equity index methodology](https://nsearchives.nseindia.com/content/indices/Method_NIFTY_Equity_Indices.pdf) · [NSE Indices factsheets (example: Nifty Bank)](https://nsearchives.nseindia.com/content/indices/ind_nifty_bank.pdf)
