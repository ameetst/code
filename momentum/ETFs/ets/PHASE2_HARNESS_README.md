# ETS Phase 2 — Backtest Harness (built 2026-12-01)

Spec: `../ETF_Theme_Stock_Sleeve_Spec_and_Plan.md` v1.0 (frozen). Phase 0 data log: `PHASE0_DATA_QUALITY_LOG.md`.
**Backtest code only. Nothing live is read-write: the harness never touches the tradelog, ledgers, holdings logs or any ranking workbook.**

## Files

| File | Role |
|:---|:---|
| `ets_config.json` | frozen parameters (spec A3) + existing exit-rule values (Phase 0) + `HYGIENE_MAX_LOGRET` |
| `ets_core.py` | pure selection logic: theme scoring (port of the live ETF engine), family de-dup, eligibility, quality floor, exits, specificity attribution, theme caps, buffer, pool widening |
| `ets_data.py` | read-only loaders: weekly stock ranking cache, theme prices, membership providers (snapshot, point-in-time, composite), spike cleaning |
| `ets_engine.py` | monthly-signal / delta-trade simulator (next-close fills, costs, cash yield, R1/R2 regime), baselines B1/B1b/B3/B4 via the same machinery, metrics |
| `ets_replay.py` | cache replay of the existing live-engine research study — the reproduction gate |
| `run_backtest.py` | one command: ETS + B0, B1, B1b, B3, B4 → `results/<timestamp>_<tag>/` |
| `tests/` | 33 tests (selection rules, exits, no-look-ahead, costs, NAV conservation, regime R1/R2, hygiene, reproduction gate) |

Run tests: `python -m pytest tests -q` (about 30 s). Run a backtest: `python run_backtest.py --theme-source etf-proxy --tag smoke`.

## Reproduction gate — PASSED

Replaying the stored weekly rankings through the existing study's rules (`backtest_vol_sizing_nseall.py`, EQUAL sizing, full NSEAll run) reproduces the reference run to numerical precision (relative difference < 1e-7):

| Series | CAGR | Annual vol | Max drawdown | Final equity (₹20 L start) |
|:---|:-:|:-:|:-:|:-:|
| Live-engine replay (EQUAL) | 24.3851% | 20.4822% | −29.9515% | 14,328,998.90 |
| NIFTY 500 benchmark | 11.7826% | 16.0719% | −34.3942% | 5,464,583.88 |

Both match the reference summary file exactly. This validates the data path (price panel, weekly dates, the exit/entry mechanics, equity and benchmark accounting) that the sleeve engine builds on.

## What the tests prove

- **No look-ahead:** truncating all data after a date leaves every earlier NAV and trade unchanged; fills use the next trading day's close; each fill price equals that day's close.
- **Accounting:** cost paid = exactly `COST_ONE_WAY` × traded value; with zero cost and zero cash yield, NAV equals the independent rebuild from the trade log.
- **Selection:** theme and broad-family caps, specificity attribution (sector beats broad), buffer retention at pool rank ≤ 25, incumbent dropped when its theme leaves the valid set, pool widening, unfilled slots stay cash (floor never lowered), no immediate rebuy of an exited name, one theme per family.
- **Risk:** exit rules and 28-day lock, R1 holds through bear and blocks new buys, R2 liquidates after two bear weeks, mid-month exits are not replaced until the monthly rebalance, never more than N positions.
- **Data hygiene:** a theme with a vendor glitch in its window is not scored; reverting one-day spikes are removed, genuine level changes are not.

## Deviations from the spec, all deliberate and disclosed

1. **Signal date.** The cache holds *weekly* rankings, so the "monthly signal" is the last weekly record of the month (up to 4 trading days before month-end). Fills still happen the next trading day.
2. **Theme z-score pool.** Scores are z-scored over *eligible equity themes only* (the spec removes gold/silver/debt/international before ranking), not over the live ETF sheet's mixed pool, so theme scores are not identical to the live ETF rank.
3. **Hygiene rule added** to theme scoring (reuse of the rotation sleeve's glitch rule); not a tuned parameter.
4. **Exit values** are the live ones confirmed in Phase 0 (52-week −25%, relative drawdown −25%, rank > 90, 28-day lock), not the older −20 / 75 used inside the 2026-09/10 research studies.
5. **Market-cap gate** uses the cache's `MCAP_ELIGIBLE`, which was built from *today's* market cap (look-ahead on that one gate; inherited from the existing cache).
6. **Universe is survivors-only** (tickers present in the price file today), as in all existing backtests; delisted names are absent.
7. **Cache window:** 2017-08-18 to 2026-08-21.

## Not built yet (later phases)

- **Index price series for theme ranking** (needs the Dhan API with your credentials — you have not approved this yet). Until then the harness can only run with ETF-proxy themes, which thin out badly before 2023 (14 themes in Jan-2018, 60 in 2026).
- **Tier B** returns-based membership reconstruction for sector/thematic/factor indices. Point-in-time membership exists only for Nifty 500 and Smallcap 250.
- **Placebo, robustness grid, ablations, sub-period tables** (Phase 4).
- The read-only paper-trade module and dashboard tab (Phase 6).

## Smoke run (2026-12-01) — harness check, NOT evidence

`python run_backtest.py --theme-source etf-proxy --tag smoke_etfproxy_clean` ran all six portfolios end to end (results in `results/2026-12-01_11-53-59_smoke_etfproxy_clean/`). It uses ETF-proxy themes and current-constituent membership (Tier A) for every theme except Nifty 500 and Smallcap 250, so it carries survivorship and look-ahead bias and a thin early-year theme universe. Treat it only as proof that the pipeline runs; do not draw performance conclusions from it.
