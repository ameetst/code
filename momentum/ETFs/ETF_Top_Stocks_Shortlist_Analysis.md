# Highest-Momentum Stocks Inside the Top-Ranked ETFs — Scope, Analysis and Algorithm

> **Date:** 2026-12-01 · **Status:** design only — no code written, nothing live changed
> **Scope (confirmed by you):** produce a shortlist of the highest-momentum *constituent stocks of the top-ranked ETFs*. This is **not** an overlay on the Sharpe stock ranking (that was the earlier report, `ETF_to_Stock_Momentum_Analysis.md`; its data-bridge and validation sections still apply).
> **Not financial advice.** Figures about your system come from your own files and have not been re-backtested.

---

## 1. Bottom line

It is feasible and well-defined, but the key insight from your own data is this:

> **A top-ranked ETF is not a basket of top-momentum stocks.** An ETF's momentum is a weighted average, dominated by its largest constituents, and often by 1–3 names. The stocks inside it vary enormously in quality.

So the algorithm must do three jobs, not one:

1. **Choose the ETFs** (deduplicated to distinct indices, regime-aware, excluding non-equity ETFs).
2. **Check the ETF's quality of participation** — is the ETF strong because *most* stocks are strong, or because two mega-weights are? Weak participation means the stock-level pickings are thin.
3. **Rank the constituents** with a stock-level momentum signal (not the ETF's), subject to liquidity and risk filters, and cap per-theme concentration.

The shortlist is a **different product** from your Sharpe engine's top-N: it will be more liquid and thematic, but it will have *lower* average stock momentum than an unconstrained ranking (proof below). Whether that trade-off is worth it is what the validation in section 6 must answer. The right test is **does the shortlist beat simply holding the ETF**, net of costs.

---

## 2. A concrete illustration from today's data (30-Nov-2026)

Ranking each ETF's constituents with your existing stock score (`SHARPE_ALL`, rank out of 2,633 stocks):

**Top ETF theme today — private banks (ETF ranks 2–7, 9).** *Constituent list below is from my memory of the Nifty Private Bank index, not downloaded or verified; weights not shown.*

| Stock rank (of 2,633) | Stock | SHARPE_ALL | Residual mom | 3M % | 12M % | % from 52H |
|:---:|:---|:---:|:---:|:---:|:---:|:---:|
| 74 | KOTAKBANK | 2.55 | 1.84 | +20.6 | +19.1 | −0.8 |
| 78 | SOUTHBANK | 2.51 | 1.00 | +26.8 | +45.4 | −6.3 |
| 86 | FEDERALBNK | 2.48 | 0.82 | +9.5 | +47.2 | 0.0 |
| 108 | ICICIBANK | 2.40 | 0.50 | +16.8 | +21.2 | 0.0 |
| 381 | AXISBANK | 1.55 | 0.33 | +10.7 | +9.0 | −3.8 |
| **398** | **HDFCBANK** (largest weight) | 1.51 | **−1.13** | +23.0 | **−12.8** | −13.4 |
| 526 | INDUSINDBK | 1.24 | 0.46 | −5.3 | +12.1 | −11.2 |
| 601 | BANDHANBNK | 1.10 | 0.14 | −0.2 | +12.9 | −21.9 |

What this teaches:
- **Not one bank in the top-70 of the full universe.** The best private bank is ranked 74th, while the unconstrained top-18 are ranks 1–18. Constraining to the theme costs momentum quality.
- **The ETF's strength comes from the 3-month bounce of its biggest weight.** HDFC Bank has a *negative* 12M return and negative residual momentum, yet its 3M +23% lifts the index. A shortlist built from "the ETF is #1" would be built on a thin, recent move.
- **Dispersion inside the ETF is huge:** ranks 74 to 601. Picking the right 3–4 names is where almost all of the value is.

**Healthcare (ETF ranks 8, 37, 40 …), proxied by the `SECTOR.csv` "Healthcare" industry, not a verified index list:** the sector's top stocks rank 5, 7, 18, 20, 25, 26 … in the full universe (LAURUSLABS, DIVISLAB, SAILIFE, GLAND, SHILPAMED, RUBICON). Here the ETF theme and the stock leaders agree, and a theme-constrained shortlist loses very little.

**Conclusion:** the usefulness of "top ETF → top stocks" varies by theme. Some ETFs (pharma/healthcare today) are broad-based strength; others (private banks today) are narrow. The algorithm needs a **participation test** to tell them apart.

---

## 3. Design decisions and why

| # | Decision | Recommendation | Reason |
|:--|:---|:---|:---|
| 1 | Which ETFs count as "top" | Rank **distinct indices**, not funds. Take your existing `RANK_INVESTABLE` (blend of Sharpe + Clenow, 52-week-high screen), keep the best-ranked, most liquid fund per index. | 33 Nifty-50 clones and 21 Bank Nifty clones would otherwise fill the top list with one theme (the bank cluster occupies ranks 2–35 today). |
| 2 | Which ETF types | Only **equity ETFs with identifiable constituents**: sector, thematic, factor, size. Exclude gold, silver, debt, liquid, international, and (default) broad market indices. | Non-equity ETFs have no stocks; broad indices contain everything and add no focus. Broad ETFs can optionally be added as a "core" bucket. |
| 3 | How many ETFs | Top **K = 5–8 distinct themes**, one per sector family (mirrors your `SECTOR_CAP = 1`). | Prevents 5 correlated bank ETFs becoming one giant bank bet. |
| 4 | Regime | Respect the existing binary regime (Nifty 500 vs 50-day EMA): in risk-off, publish the list as *watch only* (no new buys), consistent with your live rules. | Keeps the shortlist consistent with how the rest of the system behaves. |
| 5 | Stock signal | Use the **stock's own momentum**, not the ETF's: Sharpe composite (12/9/6/3M) as primary, residual momentum and Clenow trend quality as secondary. | The ETF signal is already used to pick the ETF; reusing it adds no information about which constituent is best. |
| 6 | Relative to its ETF | Add **excess return versus its own ETF** (stock return − ETF return over 3/6/12M). | A stock beating its ETF is a *driver*; one lagging the ETF is a *passenger* or catch-up candidate that momentum says to avoid. |
| 7 | Stocks in several selected ETFs | Assign a **primary theme** (the most specific sector theme) and give a small bonus for multi-theme membership. | Avoids double counting a stock that is in Nifty Bank, Private Bank and Nifty 100. |
| 8 | Eligibility filters | Reuse your engine's: ≤25% below 52-week high, minimum turnover, circuit-band hits, min price, EQ series. | A shortlist that ignores liquidity is not tradable. |
| 9 | Concentration | Max 3 stocks per ETF theme; total shortlist of 10–15; cap any one stock's *index* weight influence (see participation test). | Controls cluster risk. |

---

## 4. Algorithm — "ETF → Stock Shortlist"

### Stage 0 — Bridge (one-off, then monthly)
- Build `etf_to_index.csv`: ETF ticker → tracked index → type (`SECTOR`, `THEMATIC`, `FACTOR`, `SIZE`, `BROAD`, `OTHER_ASSET`). Today's ETF sector labels are inconsistent (e.g. a PSU-bank fund tagged `NIFTY BANK`, others `BANK`, ~16 `OTHER`), so this must be cleaned by hand once.
- Build `index_constituents`: index → stocks with free-float weights, from NSE Indices constituent files / factsheets. **Archive a dated snapshot every month** so point-in-time history exists later. (The factsheets give top-10 and sector weights and the rebalance rule — indices rebalance semi-annually or quarterly, so refresh after each.)
- Stock universe and momentum data come from the existing `NSEAll_rankings.xlsx` / `CALCS`.

### Stage 1 — Select the ETFs
```
for each distinct index j (best fund per index):
    ETF_score[j] = your existing blended score (Sharpe + Clenow), already screened for 52-week-high
eligible themes = type in {SECTOR, THEMATIC, FACTOR, SIZE}
sort by ETF_score; take top K (5-8), one per sector family
```

### Stage 2 — Participation test (the quality check on each ETF)
For each selected ETF *j* with constituents *i* and weights *w*:
```
Breadth_j      = share of constituents with positive 6M return AND price > 50-day EMA
WeightShare_j  = share of index weight sitting in constituents with positive 12M excess return vs the ETF-benchmark
Concentration_j = share of the ETF's 3M/6M return contributed by its top-3 contributors
                  (contribution_i = w_i × return_i)
Participation_j = average of Breadth_j and WeightShare_j,  penalised if Concentration_j is above e.g. 60%
```
- **Strong participation** (e.g. pharma today): shortlist more stocks from this theme (up to 3–4).
- **Narrow participation** (e.g. private banks today): shortlist at most 1–2 stocks, only those with strong *stock-level* signals, and label the ETF `NARROW`.
- **Very weak participation:** drop the ETF from the selection and move to the next-ranked theme.

This step stops the failure shown in section 2, where the ETF's rank is carried by one weight.

### Stage 3 — Filter the constituents
Keep a constituent only if it passes your existing engine's gates (52-week-high distance, turnover, circuit filter, price, series). Everything else is reported as `FILTERED` with the reason.

### Stage 4 — Score the constituents
For each remaining stock *i* in theme *j* (primary theme):
```
S_own[i]    = z( SHARPE_ALL[i] )            # z-scored across the shortlist universe (all selected-ETF constituents)
S_res[i]    = z( RES_MOM[i] )               # momentum not explained by the market
S_rel[i]    = z( ExcessVsETF[i] )           # stock return minus its ETF over 3/6/12M, vol-adjusted
S_trend[i]  = z( CLENOW_SCORE[i] )          # optional, trend quality
ShortlistScore[i] = 0.50*S_own + 0.20*S_res + 0.20*S_rel + 0.10*S_trend + 0.05*Participation_j + small multi-theme bonus
```
The weights above are a prior, **not tuned**; test at most 2–3 alternatives.

### Stage 5 — Select and label
```
for each theme j:    take the top m_j stocks by ShortlistScore   (m_j = 3-4 strong, 1-2 narrow)
union across themes; if a stock appears in two themes keep it once
global cap: 10-15 stocks, max 3 per theme
```
Each name gets a label:
| Label | Meaning |
|:---|:---|
| `DRIVER` | outperforms its ETF over 6M and 12M and is in the top quartile of its theme — the intended picks |
| `PASSENGER` | tracks the ETF; included only if nothing better is left |
| `CATCH-UP` | lags its ETF — shown for information, **not** shortlisted (momentum says avoid) |
| `NARROW-ETF` | the stock's ETF failed the participation test |
| `FILTERED` | excluded by liquidity or risk gates |

### Stage 6 — Output (new sheet, existing sheets untouched)
Per shortlisted stock: theme (ETF/index), ETF rank, stock rank in full universe, `ShortlistScore`, `DRIVER/PASSENGER` label, weight in the ETF, contribution to the ETF's recent return, 3/6/12M returns, excess vs ETF, % from 52H, turnover, filters passed. Per ETF: participation metrics, constituent count, concentration, a warning if narrow.

### Stage 7 — Monitor (weekly)
Refresh with the weekly run. A shortlisted stock is flagged if (a) its ETF drops out of the top K, (b) the ETF's participation turns weak, (c) it becomes a laggard vs its ETF over 3M, or (d) it hits your existing exit rules (25% from high, trailing stop, rank rule). The flags are advisory only, like your existing `--tsl` check.

---

## 5. How this differs from the Sharpe engine's picks

| | Unconstrained Sharpe top-N | ETF-constrained shortlist |
|:---|:---|:---|
| Typical stock rank (full universe) | 1–18 | Often 5–600 depending on the theme (section 2) |
| Cap profile | 8 large / 17 mid / 23 small / 20 micro / 32 nano in the current top-100 | Mostly large/mid/small constituents of NSE indices |
| Liquidity | Needs a turnover screen | Higher by construction |
| Theme confirmation | None | Built in |
| Benchmark to beat | Nifty 500 | **The ETF itself** (the alternative of just holding the fund) |

**Honest implication:** in a market where the best-ranked stocks are micro/nano caps outside any ETF, the shortlist cannot match the unconstrained momentum quality. Its role is a *higher-capacity, lower-risk, theme-confirmed* sleeve — for example for capital the small-cap names cannot absorb — rather than a replacement for the Sharpe engine.

---

## 6. Validation plan

1. **Primary test — shortlist vs. the ETF it came from**, net of costs. If stock-picking inside a hot ETF doesn't beat holding the ETF (on return *and* drawdown), the shortlist has no purpose.
2. **Secondary tests:** vs. an equal-weight portfolio of all constituents of the selected ETFs; vs. the unconstrained Sharpe top-N; vs. Nifty 500.
3. **Ablations:** ETF selection only (hold the ETFs), stock rank only (no ETF stage), without participation test, without `S_rel`. Each stage must earn its place.
4. **Placebo:** randomly reassign constituents among themes, 200+ runs; the real shortlist should beat most of them.
5. **Point-in-time membership.** Free NSE files are current-only; testing the past with them leaks survivorship and look-ahead. Prefer: forward paper-trading from today with archived snapshots; for history, either buy historical membership or approximate membership by constituent-style regression on past returns and treat the result as an upper bound.
6. **Pre-register** the weights and K/m settings; you have already run many variants on one 10-year sample, so every extra variant raises the overfitting risk.
7. **Suggested pass criteria (set before looking at results):** beats the source ETF by a meaningful margin after 0.2% trade costs, with no more than a modest increase in drawdown; beats at least 90% of placebo runs; stable in at least two of three sub-periods.
8. **Paper-trade forward ≥ 6 months** before using real money, as with the rotation sleeve.

---

## 7. Risks and limits

- **Cost of constraint:** the shortlist will usually rank below the engine's own picks, so it only makes sense if it wins on risk, liquidity or capacity.
- **Narrow ETFs** can mislead; the participation test reduces but doesn't remove this.
- **Stale constituent lists** between index rebalances and **point-in-time data** are the main data risks.
- **Short-horizon reversal:** ETF-flow price pressure partly reverses within days (Ben-David, Franzoni & Moussawi), so don't chase the last week's move.
- **Evidence gap:** I found no rigorous study of "pick the strongest stocks inside the strongest ETFs"; industry momentum itself is well supported (Moskowitz & Grinblatt), but that is evidence for industry momentum, not for this specific two-stage pipeline.
- **Overfitting** from many parameters (K, m, weights). Keep fixed.

---

## 8. Open decisions for you

1. **K and shortlist size:** 5–8 themes and 10–15 stocks (my default), or something smaller?
2. **Broad ETFs:** exclude (default), or include a "core" bucket from Nifty 100/200/500 constituents?
3. **Narrow ETFs:** keep with a 1–2 stock cap and a warning (default), or drop them?
4. **Use:** a watchlist to review manually, or a sleeve with its own position sizing and exits?
5. **Constituent source:** NSE index files with monthly archiving (default), or actual AMC holdings disclosures?

---

## Sources
- [Moskowitz & Grinblatt, "Do Industries Explain Momentum?" (1999)](https://onlinelibrary.wiley.com/doi/abs/10.1111/0022-1082.00146)
- [Ben-David, Franzoni & Moussawi, "Do ETFs Increase Volatility?" (2018)](https://onlinelibrary.wiley.com/doi/abs/10.1111/jofi.12727)
- [Novy-Marx, "Is momentum really momentum?" (2012)](https://www.sciencedirect.com/science/article/abs/pii/S0304405X11001152)
- [Garg & Varshney, "Momentum Effect in Indian Stock Market: A Sectoral Study" (2015)](https://journals.sagepub.com/doi/10.1177/0972150915569940)
- [NSE Indices — Nifty Bank factsheet](https://nsearchives.nseindia.com/content/indices/ind_nifty_bank.pdf) · [NSE equity index methodology](https://nsearchives.nseindia.com/content/indices/Method_NIFTY_Equity_Indices.pdf)

*Limits:* the private-bank constituent list was written from memory and the healthcare list is an industry proxy; neither is an official index file. Figures are a single-day snapshot (30-Nov-2026) from `NSEAll_rankings.xlsx`.
