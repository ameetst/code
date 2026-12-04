# Can ETF Rankings Identify the Highest-Momentum Stocks? — Analysis and Proposed Algorithm

> **Date:** 2026-12-01 · **Status:** design only — no code written, nothing in the live system changed
> **Inputs reviewed:** `etf_rankings.xlsx` (30-Nov-2026 run), `ETF_Momentum_Strategy - v2.md`, `ETF_Rotation_Sleeve.md`, `../Sharpe/NSEAll_rankings.xlsx` (CALCS sheet, 2,633 stocks), `strategy_description.py`, `SECTOR.csv`, `STOCKDB.csv`, plus literature searches (sources at the end).
> **Not financial advice.** Every performance claim below about *your* system comes from your own logs; I have not re-run any backtest.

---

## 1. Bottom line

**Yes, but only indirectly, and only as an overlay — not as a stock picker.**

An ETF ranking tells you *where* momentum is (which index / sector / theme / size band is trending). It cannot tell you *which stock* inside that theme is the strongest. To get from one to the other you need a bridge (what is in each ETF) and a second, stock-level signal (you already have one: the Sharpe composite).

The recommended design is a **"theme tailwind" overlay** on the existing stock ranking:

1. Collapse the ~285 investable ETFs into the ~60–80 *distinct* underlying indices (33 of them are Nifty 50 clones, 21 are Bank Nifty clones).
2. Score each distinct theme by *relative* momentum versus the broad market.
3. Map every stock to the themes it belongs to, and compute a **Theme Tailwind** score per stock.
4. Add it to the existing Sharpe/Residual-momentum score at a **small, tested weight** (start at 0.10–0.25), and use it as a tiebreaker, a "leader vs laggard in a strong theme" classifier, and an exit/caution flag.
5. Prove it with a placebo-controlled backtest *before* it touches live ranking.

**My honest expectation:** a modest improvement at best, mostly as tiebreaker and risk flag. Reasons are in section 3 — the headline one is that in your own current data, sector explains only ~6–8% of the cross-sectional variation in stock momentum, and about a third of your current top-100 stocks sit below rank 750 by market cap (a quarter below rank 1,000), largely outside what any ETF covers.

---

## 2. What the evidence says

| Question | Finding | Confidence |
|:---|:---|:---|
| Does industry/sector momentum exist? | Yes. Moskowitz & Grinblatt (1999) find industry-momentum strategies "highly profitable" after controlling for size, book-to-market, individual-stock momentum and microstructure effects, and that stock-momentum strategies are significantly less profitable once industry momentum is controlled. | High that it exists; the *size* of its share of stock momentum is disputed |
| Does it explain *all* of stock momentum? | No. Several later studies find industry momentum does not fully explain stock momentum, and one review reports profits falling to an insignificant 0.16%/month in the original sample period. Newer work argues that both stock and industry momentum are partly *factor momentum*. | Mixed |
| Is there Indian evidence? | Garg & Varshney (2015) find strong momentum in several NSE industries; a cited Sehgal study says sectoral factors capture a large part of stock-momentum profits. But other work finds *short-horizon contrarian* behaviour in Metals, Auto, Banking and Energy, and the datasets mostly end in 2013–2015. | Moderate, dated |
| Is there academic evidence for "rank sectors first, then pick stocks inside the winners"? | I found **none** that is out-of-sample and rigorous. What exists is practitioner material (top-down relative strength workflows). One source itself warns that the strongest sector today can be a laggard weeks later. | Low — this is the part you must test yourself |
| Does anyone map ETF rankings to constituent-stock momentum via holdings? | I found no paper that does this directly. The nearest literature is ETF-flow price pressure (Ben-David, Franzoni & Moussawi, 2018): higher ETF ownership raises stock volatility and creates *temporary* price moves that partly revert within days. | Gap in the literature |
| Which momentum horizon? | Novy-Marx (2012): US momentum comes mostly from performance 12 to 7 months ago, not the most recent months — though later work disputes the framing. Your 12M/9M/6M/3M composite already spans this. | Moderate |

**Reading across the evidence:** the *theory* for a sector overlay is sound (industry momentum is real and persistent), but the *specific* "ETF-ranking → stock" pipeline is untested in the literature, so your own backtest has to carry the burden of proof.

---

## 3. What your own data says (checked 1-Dec-2026)

I ran these as one-off checks on the 30-Nov-2026 `NSEAll_rankings.xlsx` and the ETF ranking sheet. They are a single snapshot, so treat them as indicative.

### 3.1 Sector explains little of stock momentum in your universe
Share of cross-sectional variance in stock scores explained by industry (22 industries, adjusted R²):

| Measure | Adjusted R² |
|:---|:---:|
| SHARPE_ALL (your ranking score) | **6.4%** |
| Residual momentum | 8.0% |
| 12M Sharpe | 8.0% |
| 3M return | 4.5% |

Caveat: `SECTOR.csv` covers only ~38% of the 2,633 tickers (997 stocks), and 22 industries is a coarse grid. Finer sector/theme definitions would explain more — but so would overfitting. Among the 100 largest-cap stocks (the ones ETFs actually hold) the adjusted R² rises to ~19%, so the effect is stronger exactly where ETFs have coverage.

### 3.2 Your top picks mostly live outside ETF coverage
Of the current top-100 stocks by SHARPE_ALL:

| Market-cap band | Count |
|:---|:---:|
| Large cap | 8 |
| Mid cap | 17 |
| Small cap | 23 |
| Micro cap | 20 |
| Nano cap | 32 |

Share of the top-100 ranked inside the top-500 / 750 / 1000 by market cap: **48% / 68% / 76%**. So even with NIFTY Midcap-150 and Smallcap-250 ETFs, a theme overlay can touch roughly half to two-thirds of your leaders, and nothing for the rest. Stocks with no ETF coverage must be treated as **neutral (tailwind = 0), never penalised**.

### 3.3 ETF leaders and stock leaders only partly agree today
- ETF side (top ranks): private-bank ETFs (ranks 2–7, then 9), Pharma/Healthcare, Capital Markets, top-10 banks, PSU banks, MAFANG (an international ETF).
- Stock side (top-100 composition vs universe): Textiles (3.7× over-represented), Media (2.7×), Healthcare (1.5×), Auto (1.5×), Consumer Services (1.5×) — but **Financial Services is under-represented (0.81×)** despite banks dominating the ETF ranking.

Healthcare agrees; banks do not. This is the central practical risk of the idea: **a strong large-cap sector ETF does not mean the sector's stocks are the best momentum stocks across the whole market**, because high-Sharpe small caps dominate a 2,633-stock cross-section. The tailwind must be used to rank stocks *within the same size/theme neighbourhood*, not to override the stock-level score.

### 3.4 ETF scores and stock scores are not on the same scale
ETF Sharpe ratios (the ranking shows 1.2–1.7 for the top ETFs) benefit from diversification inside an index; individual stocks' Sharpe ratios are noisier and, in the small-cap tail, extreme (your top stock is ~4.5). Comparing the raw numbers is meaningless. Use **relative return vs the broad market** and **within-universe percentiles/z-scores**, never raw cross-universe Sharpe.

### 3.5 Data quality issues that would bite this project
- ETF sector labels in the ranking are inconsistent (e.g. `SBIBPB` "SBI BSE PSU BANK ETF" is tagged `NIFTY BANK`; `MOBANK10` is tagged `BANK`; several PSU-bank ETFs are tagged `BANK` while others are `NIFTY BANK`; ~16 are `OTHER`). A clean **ETF → tracked-index map** is a prerequisite.
- The ETF price file (`ETF_updated.xlsx`) holds ~13 months of history; the 10-year history (`History_ETFs.xlsx`, 283 tickers) lives in the backtest folder.
- The ETF universe is dominated by duplicates: 33 Nifty-50 funds, 26 gold, 21 Bank Nifty, 19 midcap, 19 silver, 19 liquid. Raw ETF count is not a measure of breadth.

---

## 4. Why not just "buy the stocks inside the top ETF"?

| Problem | Effect |
|:---|:---|
| Weight concentration | Bank Nifty is ~29% HDFC Bank and ~25% ICICI Bank; a "top ETF" is often one or two stocks. Momentum of the ETF ≈ momentum of its two biggest names. |
| Laggards ride along | The best ETF contains weak stocks. Buying all constituents dilutes exactly the stock-specific edge your Sharpe ranking provides. |
| Same information, later | An ETF's price is a weighted average of its stocks' prices. The ETF ranking contains no information the stock prices don't — it is a *compression*, not a new signal. Its only added value is the **grouping** (the cross-sectional structure). |
| Crowding / reversal | ETF-flow price pressure partly reverses within days (Ben-David et al.), so the very top of a hot ETF can be a short-term reversal risk. |
| Index rebalances | Constituents change semi-annually or quarterly; a static map ages. |
| Non-equity ETFs | Gold, silver, bonds, liquid and international ETFs have no stock constituents — they must be excluded from the mapping (their momentum is useful only for regime/asset-allocation, not stock selection). |

The honest framing: **ETF rankings supply a *grouping* and a *group-level trend*; the stock ranking supplies the *selection*.**

---

## 5. Proposed algorithm — "Theme Tailwind Overlay"

### 5.1 Overview

```
 ETF prices ──► collapse to unique themes ──► relative theme momentum ──┐
                                                                         ├─► Tailwind per stock ──► overlay on Sharpe rank
 Index constituents (+weights) ──► stock × theme membership matrix ─────┘                               │
                                                                                                         ▼
                                              Quadrant label + entry priority + exit/caution flag
```

### 5.2 Step-by-step

**Step 0 — Build the bridge (one-off, then monthly refresh)**
- Map each ETF ticker to the **index it tracks** (not the fund house). Use the ETF name / `AMFI ETF Codes.csv`, then check by hand. Output: `etf_to_index.csv` (ETF, index, type).
- Classify each index: `BROAD` (Nifty 50/100/200/500, Sensex), `SIZE` (Midcap 150, Smallcap 250 …), `SECTOR` (Bank, IT, Pharma, Metal, Realty, PSU …), `STYLE/FACTOR` (Alpha, Momentum, Value, Quality, Low-vol), `OTHER_ASSET` (gold, silver, debt, liquid, international).
- Get constituents and free-float weights for every `SECTOR`, `SIZE` and `STYLE` index from NSE Indices (constituent CSVs and monthly factsheets; the factsheets give top-10 and sector weights and the index methodology). Build the membership matrix **M[stock, theme]** with weights **w[stock, theme]**.
- AMC monthly portfolio disclosures are an optional second source for actual ETF holdings (tracking differences), but the index list is the cleaner, free primary source.

**Step 1 — Deduplicate ETFs into themes**
- Several ETFs track the same index. For each index keep **one price series**: the most liquid ETF (or the median of the group) after your existing data hygiene (the ₹ glitch filter, ≥253 rows). This turns ~285 investable ETFs into roughly 60–80 independent themes and stops 33 Nifty-50 clones from voting 33 times.

**Step 2 — Theme relative momentum (comparable across themes)**
For each theme *j* and each window *k* ∈ {12M, 9M, 6M, 3M}:
```
RelRet[j,k] = log return of theme j over window k  −  log return of broad benchmark (Nifty 500) over window k
ThemeSharpe[j,k]    = your existing Sharpe on the theme price series (kept for reference)
ThemeMom[j] = mean over k of  z_across_themes( RelRet[j,k] / vol_j )         # risk-adjusted relative return
```
- Z-score **across themes only**, never against stocks.
- Treat `BROAD` themes as the benchmark, not as signals (their return *is* the market). Treat `SIZE` themes as a size-tilt signal with lower weight.
- Optional: use the same trend-quality term as your ETF ranking (Clenow-90D) as a secondary blend so themes are scored the way your ETF engine already scores them.

**Step 3 — Stock-level Theme Tailwind**
For stock *i*:
```
Tailwind[i] = Σ_j  s_j · w̃[i,j] · ThemeMom[j]   /   Σ_j  s_j · w̃[i,j]
```
- `s_j` = *specificity weight*: SECTOR = 1.0, STYLE = 0.5, SIZE = 0.5, BROAD = 0 (so a stock in Nifty 50 *and* Nifty Bank is driven by Bank, not by the 50).
- `w̃[i,j]` = membership weight, normalised so one theme with 90% of the stock's exposure is not diluted by incidental memberships. **Do not weight by free-float market cap inside the stock's own score** — that would make large caps the only stocks that get a strong tailwind. Use `w̃ = 1` for membership and let `s_j` do the weighting; tested alternative: `w̃ ∝ 1/ln(N_j)` (smaller themes are more specific).
- Stocks in **no** SECTOR/STYLE/SIZE theme: `Tailwind = 0` (neutral, never penalised) and flag `NO_ETF_COVERAGE`.

**Step 4 — Stock-specific leadership inside its theme (the "who" part)**
```
Leader[i] = percentile of the stock's SHARPE_ALL among the constituents of its primary theme
            (so it measures stock-specific strength relative to its own peers, independent of the theme's level)
```
- A stock that is in the top quartile of its theme's constituents *and* the theme itself is in the top third of themes is a **Confirmed Leader**.
- A stock below its theme median while the theme is strong is a **Laggard in a strong theme** — a *catch-up* temptation momentum says to avoid. It is the main thing the overlay should *prevent* buying.

**Step 5 — Combine with the existing score (small weight, tested)**
```
OverlayScore[i] = z(COMPOSITE[i])  +  λ · z(Tailwind[i])  +  μ · z(Leader[i])
Starting prior (to be tested, not tuned): λ ∈ {0, 0.10, 0.20, 0.30},  μ = 0
```
- Keep `μ` at 0 in the first test; add `Leader` only if the first test shows value.
- Winsorise Tailwind at ±2σ so one hot theme cannot dominate.
- Use the overlay in three places only:
  1. **Tiebreaker / entry priority** among eligible stocks with similar COMPOSITE.
  2. **Caution flag on a holding:** if the stock's theme has fallen out of the top half and the stock is below its theme median, flag it for review (do not auto-exit — your 28-day hold and exit rules stay in force).
  3. **Breadth input:** `% of themes with positive relative momentum` as an extra *display* column beside your regime score. Don't feed it into position count until tested.

**Step 6 — Output (additions to the Rankings workbook, no change to existing columns)**
`THEME_PRIMARY`, `THEME_MOM_RANK`, `TAILWIND`, `THEME_PCTL`(stock inside theme), `QUADRANT` (Leader/Laggard × Strong/Weak theme), `NO_ETF_COVERAGE`.

### 5.3 Alternative / complementary method — returns-based theme exposure (no holdings needed)

If constituent lists prove hard to keep point-in-time, estimate exposures from prices instead (Sharpe's returns-based style analysis):
- For each stock, regress daily returns over the last 252 days on a small set of **non-overlapping theme returns** (e.g., sector ETFs orthogonalised to Nifty 500) with ridge or non-negative constraints.
- The fitted exposures give `M[i,j]`; ThemeMom is the same as above.
- Pros: point-in-time by construction, covers any stock, no membership files. Cons: noisy for small, illiquid names, and collinearity among sector ETFs needs regularisation.
- Use it as **validator and fallback**: where the official constituent mapping and the returns-based mapping disagree, drop the tailwind for that stock.

### 5.4 Choices I considered and rejected
| Option | Why not |
|:---|:---|
| Pick the top-N stocks of the #1 ETF | Concentrates in 1–2 mega-cap weights; ignores your whole stock-ranking edge. |
| Replace Sharpe composite with theme score | Throws away the signal that produced your 45% CAGR / 1.82 Sharpe backtest (your own log), for an untested one. |
| Hard filter: "only buy stocks in top-k themes" | Excludes the 30–50% of leaders outside ETF coverage and creates a coverage bias; also very sensitive to the k chosen. |
| Weight by free-float cap | Biases the overlay toward large caps — the opposite of where your picks are. |
| Many-parameter ML model | Overfitting risk given ~10 years of one market and the number of variants you have already run. |

---

## 6. How to validate it (before any live use)

1. **Pre-register the test** — one overlay design, λ ∈ {0, 0.10, 0.20, 0.30}, μ = 0. No further tuning after seeing results. You have already run dozens of variants on the same sample; every extra one raises overfitting risk.
2. **Point-in-time membership.** Free sources give *current* constituents only. Using them for a 9-year backtest leaks survivorship/look-ahead (a stock's present index membership is partly *because of* its past rise). Options, in order of preference: (a) archive NSE constituent files from now on and test forward in paper-trade; (b) approximate with the returns-based exposure method (5.3), which is point-in-time; (c) restrict the historic test to indices whose membership is stable and flag results as upper bounds.
3. **Use your existing engine** (weekly hold-and-replace, 0.2% trade cost, same exit rules). Report the difference versus baseline for: CAGR, volatility, max drawdown, information ratio, turnover, hit rate, average holding period.
4. **Placebo test.** Randomly reassign stocks to themes (keep theme sizes) 200+ times. A real overlay should beat the placebo distribution; if the real result sits in the middle of the placebo cloud, the overlay is noise.
5. **Ablations.** Tailwind alone as the only score (expect weak), Leader alone, size-tilt only, sector-only, and "exclude the NO_ETF_COVERAGE stocks" (to see whether the gain is just a large-cap effect).
6. **Sub-period and regime breakdown.** 2018–20 (your weakest block), 2021 mid/small-cap run, and the current period. Pass criteria suggested up front: ≥ +1.0 pt CAGR *or* ≥ 10% lower max drawdown at similar CAGR, turnover not up by more than ~15%, and a result better than 90% of placebo runs.
7. **Paper-trade forward** next to the live system for ≥ 6 months, as you did for the ETF rotation sleeve.

---

## 7. Realistic expectation and risks

- **Value:** probably modest. Industry momentum is real, but your stock engine already embeds each stock's own trend (which includes its sector's), and sector explains ~6–8% of variance in the current cross-section. The main benefit is likely risk control (avoiding "laggards in a hot theme" and flagging holdings whose whole theme is rolling over).
- **Coverage:** only ~50–70% of your leaders could be mapped; the rest get zero tailwind.
- **Data effort:** the constituent bridge is the real cost (building the ETF→index map, getting lists, refreshing at each index rebalance, keeping history).
- **Overfitting:** the largest risk is *your process*, not the maths — many variants on one 10-year sample.
- **Tax/liquidity:** none of this changes the cost of trading the stocks; it only changes which ones you consider first.
- **Alternative use of the same ETF data** that may be higher value: feed theme momentum (not stock-level) into the **regime / position-count decision** or the **ETF rotation sleeve**, where it already works as a first-order signal.

---

## 8. Questions that would change the design

1. **Goal:** is this meant to (a) improve the existing Sharpe stock ranking (the overlay above), (b) produce a separate "stocks inside the best ETFs" shortlist for manual review, or (c) feed the ETF strategy's weekly report with "which stocks drive each ETF"?
2. **Universe:** should it cover only the stocks that ETFs hold (≈ Nifty 500 + midcap/smallcap indices), or the full NSEAll list with neutral treatment for uncovered stocks (my default)?
3. **Constituent data:** are you comfortable using NSE Indices' constituent CSVs / factsheets (free, current only), with the returns-based method as fallback — and starting to archive monthly snapshots from today?
4. **Backtest depth:** do you have (or want to buy) historical index membership, or should I design for forward paper-trading plus the returns-based approximation?
5. **Weight on the overlay:** should it only be a tiebreaker (λ ≤ 0.2), or are you open to it affecting entry eligibility in strong/weak themes if the tests justify it?
6. **ETF scope:** should international (e.g. MAFANG, Hang Seng) and commodity ETFs be ignored for stock mapping (my default) and used only in the regime/asset-allocation layer?

---

## Sources

- [Moskowitz & Grinblatt, "Do Industries Explain Momentum?" (Journal of Finance, 1999)](https://onlinelibrary.wiley.com/doi/abs/10.1111/0022-1082.00146) · [full text](http://www-stat.wharton.upenn.edu/~steele/Courses/956/Resource/Momentum/MoskowitzGrinblatt99.pdf)
- [Replication of Moskowitz & Grinblatt (Fraulo & Nguyen)](https://www.semanticscholar.org/paper/Do-Industries-Explain-Momentum-A-Replication-of-and-Fraulo-Nguyen/d9d22fca5abe3e650d1c4662c337c15ff29502d2)
- [Momentum: what do we know 30 years after Jegadeesh and Titman? (Springer, 2022)](https://link.springer.com/article/10.1007/s11408-022-00417-8)
- [Factor momentum (Wharton Rodney White Center)](https://rodneywhitecenter.wharton.upenn.edu/wp-content/uploads/2018/03/Juhani.pdf)
- [Can exchange traded funds be used to exploit country and industry momentum? (EFMA)](https://www.efmaefm.org/0EFMAMEETINGS/EFMA%20ANNUAL%20MEETINGS/2011-Braga/papers/0166.pdf)
- [Novy-Marx, "Is momentum really momentum?" (JFE, 2012)](https://www.sciencedirect.com/science/article/abs/pii/S0304405X11001152)
- [Ben-David, Franzoni & Moussawi, "Do ETFs Increase Volatility?" (Journal of Finance, 2018)](https://onlinelibrary.wiley.com/doi/abs/10.1111/jofi.12727) · [NBER](https://www.nber.org/papers/w20071)
- [Garg & Varshney, "Momentum Effect in Indian Stock Market: A Sectoral Study" (2015)](https://journals.sagepub.com/doi/10.1177/0972150915569940)
- [Aravind, "Contrarian and Momentum Strategies … Sectoral Portfolios in NSE" (SSRN)](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2797119)
- [NSE Indices — Nifty 50 factsheet](https://www.niftyindices.com/Factsheet/ind_nifty50.pdf) · [Nifty Bank factsheet](https://nsearchives.nseindia.com/content/indices/ind_nifty_bank.pdf) · [NSE equity index methodology](https://nsearchives.nseindia.com/content/indices/Method_NIFTY_Equity_Indices.pdf)
- [CMT Association — Mastering Top-Down Relative Strength](https://cmtassociation.org/chartadvisor/mastering-top-down-relative-strength/) (practitioner, untested)

*Limits of the research:* I found no rigorous paper on holdings-weighted ETF-to-stock momentum mapping, nor a recent peer-reviewed NSE sector-rotation study; several Indian studies end in 2013–2015. The niftyindices.com constituent-CSV URL pattern came from a forum post and should be verified before relying on it. Section 3 figures come from a single-day snapshot of your own files.
