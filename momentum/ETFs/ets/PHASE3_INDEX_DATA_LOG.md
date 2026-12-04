# ETS Phase 3 data step — Dhan index price history (pulled 2026-12-01)

Authorised by you in chat. Read-only calls to the Dhan daily-history endpoint through the existing `dhandata` package (it handles authentication and rate limits); no credential file was read or printed. Script: `pull_index_history.py`.

## Files (in `data/`)

| File | Content |
|:---|:---|
| `theme_index_close.csv` | close prices, date × theme (63 themes, 2016-08-29 → 2026-11-30) — this is the theme price input for the backtest (`--theme-source file`) |
| `index_prices/*.csv` | raw OHLCV per Dhan index series (64 files incl. NIFTY 500) |
| `index_coverage.csv` | first/last date, rows, longest gap, largest one-day move, non-positive prices, duplicate dates per theme |

## Result

- **63 of 64 series downloaded.** One failed twice with Dhan error DH-907 ("no data present"): `NiftyMS400 MQ 100` (Nifty MidSmallcap400 Momentum Quality 100, ETF `MIDSMALL`). It is excluded from the backtest theme list.
- **Data quality is clean:** no non-positive prices, no duplicate dates, largest one-day move 26% (Nifty PSU Bank, plausible), longest gap 5 days (holidays), except Nifty Total Market, Healthcare, and the Nifty100 Equal Weight / Low Volatility 30 series with gaps of 21–50 days in their early history.
- **Benchmark check:** Dhan's NIFTY 500 index series equals the benchmark series inside the stock ranking cache on all 2,468 overlapping days (maximum difference 0).
- **Index vs ETF check (weekly returns):** correlation 0.984–0.996 for Nifty 50, Bank, IT, PSU Bank and Midcap 150 against their ETFs (tracking difference 1.7–5.2% a year). The index series are the cleaner reference; the ETF history has stale and missing prints, which daily returns show strongly.

## Important limitation: many indices have short histories

Dhan's history for newer indices starts at launch or first data, not at 2016:

| Group | Start of history | Series |
|:---|:---|:-:|
| Full 10 years (2016-08-29) | — | 28 (broad Nifty 50/100/200/500, Bank, Private/PSU Bank, IT, Pharma, Auto, Metal, Realty, FMCG, Energy, Infra, PSE, CPSE, MNC, Consumption, Commodities, Services, Financial Services, Midcap 50/100/150, Value 20, Growth Sectors 15, Dividend Opps 50) |
| 2019–2022 | Smallcap 250 (2019-01), Oil & Gas and LargeMidcap 250 (2021-08), Next 50 (2021-10), Manufacturing, Digital, Total Market, Midcap150 Quality 50 (2022-01), Smallcap 100, Alpha 50, Nifty100 Equal Weight and Low Volatility 30 (2022-02) | 12 |
| 2023–2024 | Healthcare (2023-07), Midcap150 Momentum 50 (2024-01), Capital Markets and Defence (2024-11), Fin Services ex-Bank (2024-12) | 5 |
| 2025 onward | most factor, equal-weight and thematic indices (2025-06 / 2025-08) | 18 |


**Rankable themes (at least 253 trading days) at 1 January of each year:** 2018: 28 · 2019: 28 · 2020: 28 · 2021: 29 · 2022: 29 · 2023: 32 · 2024: 40 · 2025: 41 · 2026: 45.
That is about double the ETF-proxy count in the early years (14 in 2018) but still thin: for most of the sample the ranker can choose only among about 28 mostly broad and sector indices, and no factor, defence, healthcare or capital-markets theme exists before 2023–2025. Results over 2018–2022 therefore test "sector and size rotation among ~28 indices", not the full theme universe the live sleeve would use today.

## Implications for the plan

1. The backtest is valid for the theme universe that existed at each date (no look-ahead), but later periods are richer than earlier ones. Report results by sub-period (spec E7) and expect the 2023+ results to be the most representative of live behaviour.
2. Do not read a full-period result as evidence about the factor/thematic themes; they have almost no history.
3. Membership is still the bigger weakness: point-in-time lists exist only for Nifty 500 and Smallcap 250 (Phase 0 section 6). Sector and thematic themes use today's constituents (Tier A) until the returns-based reconstruction (Tier B) is built.

## Reproduce

`python pull_index_history.py` (re-pulls everything; about 1 minute). Then `python run_backtest.py --theme-source file --theme-file data/theme_index_close.csv --tag tierA`.
