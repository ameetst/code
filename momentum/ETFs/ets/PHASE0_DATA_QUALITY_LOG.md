# ETS Phase 0 — Data Audit and Data-Quality Log

> **Date:** 2026-12-01 · **Spec:** `../ETF_Theme_Stock_Sleeve_Spec_and_Plan.md` v1.0 (frozen)
> **Status:** Phase 0 **substantially complete**; 5 items need your decision (section 7). No strategy code written. Nothing live was touched.
> Files below are in this folder (`ETFs/ets/`). The two mapping tables are machine-built from name rules plus manual overrides; they are first drafts for your review, not verified facts.

## Update (2026-12-01, later) — missing NSE files and mapping fixes

- **Recovered 8 of the 9 missing NSE files** by reading each index's niftyindices.com page for the constituent link (several files use names like `ind_nifty_Alpha_Index.csv`, `ind_Nifty50_Value20.csv`, `ind_niftydivopp50list.csv`). Recovered: Nifty Alpha 50 (50), Alpha Low-Volatility 30 (30), Dividend Opportunities 50 (50), Growth Sectors 15 (15), EV & New Age Automotive (37), Nifty50 Value 20 (20, all in Nifty 50), India Non-Cyclical Consumer (30). All symbols match the stock universe (100%).
- **Still missing (2), left out of v1:** Nifty50 Shariah (`SHARIABEES`) and Nifty100 ESG Sector Leaders (`ESG`). Their niftyindices.com pages carry only a factsheet/whitepaper PDF and no constituent CSV; ten filename guesses each failed. Both are one-fund, large-cap-only indices.
- **`SBINMID150` confirmed by you** as the SBI Nifty Midcap 150 ETF; it now maps to Nifty Midcap 150 (10 funds on that index) and is ready.
- **Counts now:** 213 ETFs READY (was 199), snapshot = 72 indices, 5,464 constituent rows. 41 BSE and 4 MSCI ETFs excluded from v1 by your decision.

## 1. Deliverables

| File | Content |
|:---|:---|
| `etf_to_index.csv` | 352 ETFs → tracked index, type, family, constituent source, eligibility, mapping confidence, constituent status |
| `index_family.csv` | 104 distinct indices → family, funds, constituent file, constituent count, status, Dhan index-series name, membership-history availability |
| `_review_low_confidence.csv` | the 23 ETFs whose mapping is medium/low confidence (needs your eye) |
| `constituents/2026-12/*.csv` | **59 official NSE constituent files**, downloaded 2026-12-01 (first dated snapshot) |
| `constituents/2026-12/_snapshot_long.csv` | all files stacked: 5,232 rows (snapshot date, index, symbol, ISIN, industry, company, file) |
| `constituents/2026-12/_download_log.tsv`, `_download_status.csv` | which URL/filename worked for which index |

## 2. ETF → index map results

- **352 ETFs → 104 distinct indices** (the live ranking lists 352 rows; 285 are "investable").
- Eligibility split: **199 ETFs READY** (index has an NSE constituent file), 84 non-equity (gold, silver, liquid, debt, hybrid) excluded, 6 international excluded, **41 BSE-index ETFs pending a source**, 4 MSCI-index ETFs pending a source, 2 unresolved (`ELMDIV`, `SBIVALETF`), plus 16 NSE-index ETFs whose file I could not fetch (section 4).
- The original sheet labels were unreliable, as expected: for example `SBIBPB` (a BSE PSU Bank fund) was tagged `NIFTY BANK`, `BBNPNBETF` (a Bank Nifty fund) was tagged `BHARATBOND`, `MOBANK10`/`PVTBANK` were tagged `BANK`/`PRIVATE_BANK`. The new family map fixes the key failure from the earlier analysis: all 7 private-bank funds now collapse into one theme in family `BANKING`.
- Mapping confidence: 329 high, 21 medium, 2 low. Medium rows are mostly SBI funds with no Dhan full name, plus a few that need confirming against the AMC factsheet (listed in section 7).
- Funds per index are highly duplicated (Nifty 50: 22 funds, Nifty Bank: 14, Nifty IT: 10, Nifty Midcap 150: 9), confirming that collapsing to one price series per index is required.

## 3. Constituent files (NSE)

- **URL pattern verified:** `https://nsearchives.nseindia.com/content/indices/ind_<name>list.csv` works for the core indices (Nifty 50/Next 50/100/200/500, Midcap 150/50/100, Smallcap 250/100, Bank, Private/PSU Bank, IT, Pharma, Auto, Metal, Realty, FMCG, Energy, Oil & Gas, Infra, PSE, CPSE, etc.). Many factor, thematic and equal-weight files use a different pattern on `https://www.niftyindices.com/IndexConstituent/ind_<CamelName>_list.csv`. The working filename for each index is in `_download_log.tsv`.
- **59 indices downloaded**, plus 2 more mapped by substitution (Nifty50 Equal Weight → Nifty 50 members, Nifty100 Equal Weight → Nifty 100 members, since equal-weighting does not change membership). 62+ are `READY`.
- **Symbol check against your stock universe:** 5,232 constituent rows, **99.6% resolve to a ticker in `NSEAll_rankings.xlsx`**. The unmatched are REITs/InvITs (BAGMANE, BIRET, EMBASSY), `HEGRAPHITE`, and a `DUMMYINXGN` placeholder.
- **Rule to carry into the build:** several index files contain more rows than their name implies (Nifty 500 has 501, Total Market 752, Smallcap 250 251). The extras are non-equity series (`RR` = REIT/InvIT) and the dummy symbol. The pool must keep **Series EQ/BE only** (consistent with the engine's EQ-series filter) and drop dummy symbols.
- **Current-only caveat:** these are today's lists. They are fine for the forward (Tier C) archive, not for historical testing.

## 4. Gaps in constituent data

| Gap | Items | Impact |
|:---|:---|:---|
| NSE file not found by filename (10 indices) | Nifty Alpha 50, Alpha Low-Volatility 30, Dividend Opportunities 50, EV & New Age Automotive, Growth Sectors 15, India Non-Cyclical Consumer, Nifty100 ESG Sector Leaders, Nifty50 Shariah, Nifty50 Value 20, and `SBINMID150` (index unconfirmed) | 16 ETFs are temporarily not selectable; all are small style/thematic indices |
| BSE indices (24 indices, 41 ETFs) | BSE Sensex (10 funds), BSE Top 10 Banks (5), BSE 500, BSE Healthcare, BSE PSU Bank, BSE Capital Markets & Insurance, BSE Select IPO, Bharat 22, etc. | **excluded from v1 (decided 2026-12-01)** |
| MSCI India (4 funds) | MSCI list not available publicly in the same form | **excluded from v1 (decided 2026-12-01)** |
| Unresolved funds | `ELMDIV`, `SBIVALETF`: Dhan gives only the ticker as a name | exclude until named |

Two quick filename retries would likely recover several of the 10 missing NSE files; the factsheet page on niftyindices.com lists exact names. I stopped to keep requests modest.

## 5. Cross-checks using the Dhan pipeline

| Check | Result |
|:---|:---|
| Full fund names from Dhan's public scrip master | resolved names for most ETFs whose sheet name was just the ticker (for example `PVTBKGROWW` = Groww Nifty Private Bank ETF, `PVTBANK` = Kotak Nifty Private Bank ETF); 13 tickers have no full name in the master (mostly SBI funds) |
| ETF prices: live `ETF_updated.xlsx` (27-Oct-2025 → 30-Nov-2026) vs. `History_ETFs.xlsx` (12-Sep-2016 → 10-Sep-2026) | 229 overlapping dates, 292 common tickers: **no comparable price pair differs by more than 0.05%**. Both files come from the same source, so this checks file consistency, not independent accuracy |
| Mapped ETFs missing from `History_ETFs.xlsx` | 69 (mostly liquid/debt ETFs and newer listings, for example `IVZBANKNF`, `PVTBANK`, `PVTBKGROWW`, `MAFANG`) |
| Number of equity **index themes with at least 253 rows of ETF history at 1 January** | 2018: **14**, 2019: 15, 2020: 18, 2021: 21, 2022: 23, 2023: 27, 2024: 39, 2025: 45, 2026: **60** |
| Index price series in the Dhan master (segment `I`) | 66 of the 74 NSE indices have a named series (missing: Cement, Chemicals, India Internet, Railways PSU, Total Market Momentum Quality 50, Flexicap Quality 30, Nifty500 Healthcare, plus the unconfirmed Midcap 150 row). Whether each series has 10 years of history still needs a check; I did **not** call the API (it needs your credentials). |

**Consequence for the backtest design:** with only 14 ETF themes available in early 2018 versus 60 today, ranking ETFs historically would test a very different strategy in each period. This **confirms the spec's rule to rank themes using index series in the backtest**, not the ETFs, and the index series exist in Dhan for about 90% of the needed indices.

## 6. Membership history (point-in-time) in your Dhan folder

`dhan_datahq/nifty_index_membership/index_membership_periods.csv` already holds inclusion/exclusion periods for **Nifty 500 (since 1998), Nifty Smallcap 250 (since 2017) and a snapshot for Microcap 250**, built from NSE's inclusion/exclusion history and reconciled against current lists by ISIN. Its QA notes record patches (for example 45 stocks excluded from Nifty 500 and 22 re-added by correction). It does **not** cover sector indices, Midcap 150, Nifty 50/100/200 or the factor indices.

- Tier B for the **broad and small-cap families** can therefore use true historical membership.
- Tier B for **sector and thematic indices** still needs the returns-based reconstruction from the spec (B3), or a purchased/obtained NSE history.
- Do not rely on it for dates before the in-date is known: some in-dates are marked `in_date_inferred=True` (for example 1998-08-01 for continuous members).

## 7. Confirmed existing exit and gate values (to reuse unchanged)

From `Sharpe/Sharpe.py` and the live `Sharpe/dashboard_config.json` (read 2026-12-01):

| Rule | Live value |
|:---|:---|
| 52-week-high eligibility and forced exit | below −25% from 52-week high → excluded; this exit **overrides** the hold lock |
| Relative 52-week drawdown breach exit | `rel_dd_breach_threshold = −25` (respects the 28-day lock) |
| Rank exit | `hold_rank_buffer = 90` (rank > 90, respects the 28-day lock) |
| Minimum hold before rank/relative-DD exits | 28 calendar days |
| Min turnover | ₹1.0 Cr (MDTV) |
| Min price / min market cap | ₹50 / ₹1,000 Cr |
| Circuit filter | disabled (`circuit_filter_enabled = false`) |
| Series filter | EQ only |

**Spec clarification (not a parameter change):** Part A6 of the spec said "hard-loss floor"; the engine has no such floor. The real rules are the three above (52-week-high, relative drawdown, rank), so the sleeve reuses those. The code comments in `Sharpe.py` still mention rank > 40 while the configured value is 90; the sleeve follows the configured value.

## 8. Decisions needed from you

1. ~~**BSE and MSCI indices (41 + 4 ETFs)**~~ — **DECIDED 2026-12-01: excluded from v1.** Their rows are now marked `EXCLUDED_BSE_V1` / `EXCLUDED_MSCI_V1` in both tables. Sensex exposure stays covered by the Nifty 50/100 themes. Revisit only as a separately labelled later experiment.
2. ~~**10 missing NSE files**~~ — **8 recovered, 2 left out of v1** (Shariah, ESG; see the update at the top).
3. **Medium/low confidence mappings:** please glance at `_review_low_confidence.csv` (22 rows left). `SBINMID150` is now confirmed. Still needing a human check: `NIFTY500`, `SMALLGROWW`, `MOMMIDCAP`, `ELMDIV`, `SBIVALETF`.
4. **Monthly snapshot archive:** I have not created any scheduled job. Approve a monthly task (first trading day of each month) that re-downloads the same 59 files into `constituents/YYYY-MM/`? This keeps the forward evidence clock running.
5. **Dhan index history:** OK for me to call the Dhan API (using your stored credentials through the existing `dhandata` package) to test whether each index series has full 10-year history? That is the next Phase 0 check and the last data dependency for the backtest harness.

## 9. Phase 0 exit criteria (from the plan) — status

| Criterion | Status |
|:---|:---|
| Every equity ETF mapped or explicitly excluded | **Met** (2 unresolved, listed) |
| `etf_to_index.csv` and `index_family.csv` built | **Met** (drafts, review pending) |
| First dated membership snapshot archived | **Met** (59 files, 2026-12-01) |
| NSE URL pattern verified | **Met** |
| Exit-rule values confirmed | **Met** (section 7) |
| Data-quality log | **This document** |
