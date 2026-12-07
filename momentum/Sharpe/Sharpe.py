"""
N500 Momentum Ranking
=====================
Ranks NSE N500 stocks by a multi-window momentum composite.

Scores computed (via momentum_lib):
  SHARPE_ALL  — equal-weighted Z-score of 12M/9M/6M/3M Sharpe ratios
  SHARPE_3    — equal-weighted Z-score of 12M/6M/3M Sharpe ratios
  RES_MOM     — equal-weighted Z-score of 12M/9M/6M/3M residual Information
                Ratio (alpha / residual vol vs NIFTY500, date-aligned OLS)
                (display only — not used in ranking or exit logic)

Eligibility filter : PCT_FROM_52H >= -25%
Ranking            : SHARPE_ALL (COMPOSITE)

Exit Logic
----------
Two distinct exit triggers are evaluated every Monday rebalance.
They are intentionally separate — the 52H exit overrides the hold lock,
the rank exit respects it.

  1. 52H DISQUALIFICATION (overrides 28-day hold lock)
       If PCT_FROM_52H < -25%, the stock is removed from the ranking
       universe entirely (RANK = NaN). Any held stock with NaN rank
       is flagged EXIT_52H = True and must be sold immediately.

  2. RANK-BASED EXIT (respects 28-day hold lock)
       If a held stock's rank drops to > HOLD_RANK_BUFFER (manual setting,
       stored as "hold_rank_buffer" in dashboard_config.json)
       AND it has been held for >= MIN_HOLD_DAYS (default 28 calendar days),
       it is flagged EXIT_RANK = True.

  3. REGIME GATE on new entries
       New buys are only permitted when regime = BUY.
       In NOT BUY regime, existing positions are monitored for exit
       but no new entries are made.

Position Ledger
---------------
Positions are tracked in a JSON file (LEDGER_FILE) with the structure:
  {
    "TICKER": {
      "entry_date": "YYYY-MM-DD",
      "entry_price": float,
      "qty": float | null
    },
    ...
  }
`qty` is the real share count. The ledger is a DERIVED copy of the trade log:
the dashboards / webapp rewrite it from the trade log whenever a trade is
added, edited or deleted. This script treats it as READ-ONLY -- it never adds
its own recommended names and never removes its own exit signals, because a
recommendation is not a position until a trade is logged. (An older ledger may
still hold notional entries with qty = null; the equity curve then falls back
to equal-weighting for the day -- see EQUITY CURVE TRACKING below.)

The ledger is loaded at the start of each run and used to evaluate exit
conditions and the equity curve.

All-time high (display only)
----------------------------
CALCS gets ATH, ATH_DATE and PCT_FROM_ATH (last close vs the highest close ever, <= 0). The workbook
only holds ~1-2 years of prices, so each ticker's full history is fetched from Dhan ONCE (daily
closes, as supplied by Dhan) and kept in ATH_cache.json; later runs only raise it from the
workbook's own closes. The first run therefore needs one Dhan call per ticker (~5 per second);
it saves progress as it goes and can be interrupted and re-run. --no-ath-fetch skips the Dhan
calls (tickers without a cached ATH are left blank).

2-year return (display only)
----------------------------
CALCS also gets RET_2Y = (last close / close 2 years earlier - 1) x 100 and RET_2Y_NOTE. "2 years
earlier" is the same calendar date two years before the latest priced date (the last close before it
on a weekend/holiday); a ticker with less than 2 years of history uses its first close, and one with
less than ~6 months of history is left blank. The 2-years-ago prices are fetched from Dhan once per
ticker into RET2Y_cache.json and re-fetched every month as the date rolls forward; in between,
each run records the workbook's own closes into the cache so the rolling workbook window leaves no gap. Dhan closes are
not adjusted for splits/bonuses, so RET_2Y_NOTE flags tickers with a one-day move of -25% or worse
(or 2x or better) since the base date: their figure may reflect a corporate action. --no-ret2y-fetch
skips the Dhan calls (tickers without a cached entry are left blank).

Usage:  python Sharpe.py <UNIVERSE> [path/to/ledger.json]
          UNIVERSE examples: N500, N750, N1000, NSEAll
          Derives: <UNIVERSE>_updated.xlsx  ->  <UNIVERSE>_rankings.xlsx
                   <UNIVERSE>_positions_ledger.json (overridden by 2nd arg)
          --dry-run is accepted for compatibility; this script never writes the ledger.
"""

import sys
import json
import datetime
import argparse
import subprocess
import shutil
import numpy as np
import pandas as pd
import openpyxl
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from pathlib import Path

import momentum_lib as ml

# -- ARGUMENT PARSING ----------------------------------------------------------
_parser = argparse.ArgumentParser(description="Sharpe Momentum Ranking")
_parser.add_argument("universe", nargs="?", default="N500",
                     help="Universe name (e.g., N500, N750, N1000, NSEAll)")
_parser.add_argument("ledger", nargs="?", default=None,
                     help="Path to positions ledger JSON (optional)")
_parser.add_argument("--update", action="store_true",
                     help="Refresh price + volume data (see --data-source) before computing rankings")
_parser.add_argument("--data-source", choices=["dhan", "yfinance"], default="dhan",
                     help="Provider used by --update (default: dhan). Has no effect without --update; "
                          "rankings always read <UNIVERSE>_updated.xlsx")
_parser.add_argument("--no-ath-fetch", action="store_true",
                     help="Do not call Dhan to backfill all-time highs; use ATH_cache.json as it stands "
                          "(tickers without a cached ATH get a blank ATH column)")
_parser.add_argument("--no-ret2y-fetch", action="store_true",
                     help="Do not call Dhan to backfill the 2-years-ago prices for the 2Y return; use "
                          "RET2Y_cache.json as it stands (tickers without a cached entry get a blank 2Y return)")
_parser.add_argument("--min-turnover", type=float, default=1.0,
                     help="Minimum median daily turnover in Rs Cr (default: 1.0)")
_parser.add_argument("--min-cmp", type=float, default=None,
                     help="Minimum current market price in Rs for NEW entries; "
                          "0 disables (default: saved config)")
_parser.add_argument("--min-market-cap", type=float, default=None,
                     help="Minimum market cap in Rs Cr for NEW entries (from STOCKDB.csv); "
                          "0 disables (default: saved config)")
_parser.add_argument("--dry-run", action="store_true",
                     help="Accepted for compatibility. The positions ledger is never written by this "
                          "script (it is derived from the trade log by the dashboards/webapp).")
_args = _parser.parse_args()

# -- LOAD SHARED CONFIG (from dashboard_config.json, shared with dashboard) ----
_SCRIPT_DIR       = Path(__file__).resolve().parent
_saved_cfg        = ml.load_config(str(_SCRIPT_DIR))

# -- CONFIG --------------------------------------------------------------------
UNIVERSE          = _args.universe
FILE              = f"{UNIVERSE}_updated.xlsx"
OUTPUT_FILE       = f"{UNIVERSE}_rankings.xlsx"
LEDGER_FILE       = _args.ledger or f"{UNIVERSE}_positions_ledger.json"

PORTFOLIO_CAPITAL = _saved_cfg["capital"]    # INR — baseline for allocation display
RFR_ANNUAL        = 0.07
TRADING_DAYS      = 252
MIN_HOLD_DAYS     = 28          # calendar days before rank-based exit is permitted
LIQUID_YIELD_PA   = 0.06        # 6% p.a. on idle cash
# CLI --min-turnover overrides saved config; use saved config as default
MIN_TURNOVER_CR   = _args.min_turnover if _args.min_turnover != 1.0 else _saved_cfg["min_turnover"]
# CLI --min-cmp overrides saved config when explicitly passed; else use saved config
MIN_CMP           = _args.min_cmp if _args.min_cmp is not None else _saved_cfg["min_cmp"]
# CLI --min-market-cap overrides saved config when explicitly passed; else use saved config
MIN_MARKET_CAP    = _args.min_market_cap if _args.min_market_cap is not None else _saved_cfg["min_market_cap"]
DRY_RUN           = _args.dry_run

# -- UNIVERSE ELIGIBILITY FILTERS (from shared config) -------------------------
EQ_SERIES_FILTER        = _saved_cfg["eq_series_filter"]
CIRCUIT_FILTER_ENABLED  = _saved_cfg["circuit_filter_enabled"]
CIRCUIT_HIT_THRESHOLD   = _saved_cfg["circuit_threshold"]
REL_DD_BREACH_THRESHOLD = _saved_cfg["rel_dd_breach_threshold"]  # Rel_52H_DD exit trigger
STOCKDB_CSV             = _SCRIPT_DIR / "STOCKDB.csv"  # Series/Band/Market-Cap source (retired Price_Band_List.csv)

# -- DYNAMIC REGIME PARAMETERS -------------------------------------------------
MIN_N               = _saved_cfg["min_n"]   # minimum holdings at lowest regime score
MAX_N               = _saved_cfg["max_n"]   # maximum holdings at highest regime score

# Max Position Weight (%) / Max Position Size (INR) are derived from MAX_N — not
# independent settings. HOLD_RANK_BUFFER is a manual setting stored in
# dashboard_config.json ("hold_rank_buffer"), edited from the dashboard's
# Configuration tab; it is not derived from MAX_N, so revisit it if the
# universe or MAX_N changes.
MAX_WT                = 1.0 / MAX_N
MAX_WT_PCT            = MAX_WT * 100.0
MAX_POSITION_SIZE_INR = PORTFOLIO_CAPITAL / MAX_N
HOLD_RANK_BUFFER      = int(_saved_cfg["hold_rank_buffer"])   # exit rank threshold

# Regime-score band, configurable in dashboard_config.json (Configuration tab):
#   NEW_ENTRY_THRESHOLD — lower limit: regime score below this — no new buys
#   DYN_N_FULL_SCORE    — upper limit: score at which the target N reaches MAX_N
NEW_ENTRY_THRESHOLD, DYN_N_FULL_SCORE = ml.regime_band(_saved_cfg)
# Regime score universe (Configuration tab): False = whole universe, True = only stocks that pass
# MDTV + min CMP + min market cap. Ranking, entries and exits are unaffected either way.
REGIME_FILTERED_UNIVERSE = bool(_saved_cfg.get("regime_on_filtered_universe", False))
SIGNAL_WEIGHTS      = {      # must sum to 1.0
    "ema50_breadth":     0.35,   # % stocks > own EMA50
    "ema_trend_breadth": 0.25,   # % stocks with EMA50 > EMA200
    "breadth":           0.25,
    "momentum":          0.15,
}

WINDOWS        = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}
SHARPE_WINDOWS = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}

rfr_daily = RFR_ANNUAL / TRADING_DAYS

TODAY = datetime.date.today()

# -- POSITION LEDGER -----------------------------------------------------------

# compute_regime_score has been moved to momentum_lib.py (single source of truth)

def load_ledger(path: str) -> dict:
    """
    Load the position ledger from JSON.
    Returns a dict of { ticker: { entry_date, entry_price, qty } }.
    `qty` is optional — legacy/notional entries may have it as None, in
    which case the equity curve falls back to equal-weighting for the day.
    Creates an empty ledger if the file does not exist.
    """
    p = Path(path)
    if not p.exists():
        print(f"  Ledger not found at '{path}' — starting with empty ledger.")
        return {}
    with open(p, "r") as f:
        raw = json.load(f)
    # Validate and normalise
    ledger = {}
    for ticker, rec in raw.items():
        try:
            qty = rec.get("qty")
            ledger[ticker] = {
                "entry_date":  datetime.date.fromisoformat(rec["entry_date"]),
                "entry_price": float(rec["entry_price"]),
                "qty":         float(qty) if qty is not None else None,
            }
        except (KeyError, ValueError) as e:
            print(f"  Warning: skipping malformed ledger entry for {ticker}: {e}")
    print(f"  Ledger loaded: {len(ledger)} open position(s) from '{path}'")
    return ledger


def days_held(ticker: str, ledger: dict) -> int:
    """Return calendar days since entry for a held ticker. -1 if not in ledger."""
    if ticker not in ledger:
        return -1
    return (TODAY - ledger[ticker]["entry_date"]).days


# -- RUN DATA UPDATE (optional) ------------------------------------------------
# Both fetchers read a template workbook and write <UNIVERSE>_updated.xlsx into
# this folder in the same DATA/VOLUME shape, so everything downstream is
# provider-agnostic. Dhan is the default; yfinance is kept as a fallback.
#   dhan     : adjusted closes, NIFTY500 = plain price index (Dhan has no TRI)
#   yfinance : adjusted closes, NIFTY500 = ^CRSLDX Total Return Index
_GITHUB_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_DATA_SOURCES = {
    "dhan": {
        "script":   _GITHUB_ROOT / "dhan_datahq" / "update_stock_price_dhan.py",
        "cwd":      _GITHUB_ROOT / "dhan_datahq",
        "template": _GITHUB_ROOT / "dhan_datahq" / "base files",
        "universes": {"N750", "N1000", "NSEAll"},
    },
    "yfinance": {
        "script":   _GITHUB_ROOT / "code" / "yfinance data scripts" / "update_stock_price.py",
        "cwd":      _GITHUB_ROOT / "code" / "yfinance data scripts",
        "template": _GITHUB_ROOT / "code" / "yfinance data scripts",
        "universes": None,   # any universe with a template file
    },
}

if _args.update:
    _src          = _DATA_SOURCES[_args.data_source]
    UPDATE_SCRIPT = _src["script"]
    TEMPLATE_DIR  = _src["template"]
    SHARPE_DIR    = Path(__file__).resolve().parent

    if not UPDATE_SCRIPT.exists():
        print(f"ERROR: {UPDATE_SCRIPT.name} not found at {UPDATE_SCRIPT}")
        sys.exit(1)

    if _src["universes"] is not None and UNIVERSE not in _src["universes"]:
        print(f"ERROR: --data-source {_args.data_source} supports "
              f"{sorted(_src['universes'])}, not {UNIVERSE}. "
              f"Use --data-source yfinance or skip --update.")
        sys.exit(1)

    template_file = TEMPLATE_DIR / f"{UNIVERSE}.xlsx"
    if not template_file.exists():
        print(f"ERROR: Template {template_file} not found.")
        sys.exit(1)

    print(f"\n{'='*70}")
    print(f"STEP 1: Refreshing price + volume data via {UPDATE_SCRIPT.name} "
          f"[{_args.data_source}]")
    print(f"{'='*70}\n")

    _cmd = [sys.executable, str(UPDATE_SCRIPT), UNIVERSE,
            "--output-dir", str(SHARPE_DIR)]
    if _args.data_source == "dhan":
        _cmd += ["--template-dir", str(TEMPLATE_DIR)]
    ret = subprocess.run(_cmd, cwd=str(_src["cwd"]))
    if ret.returncode != 0:
        print(f"\nERROR: {UPDATE_SCRIPT.name} failed (exit code {ret.returncode})")
        sys.exit(1)

    print(f"\n{'='*70}")
    print(f"STEP 2: Computing Sharpe rankings")
    print(f"{'='*70}\n")

# -- LOAD PRICES ---------------------------------------------------------------
print(f"Loading {FILE} ...")
prices_df, nifty_series, stock_tickers, dates = ml.load_prices(FILE)

valid_days = sum(1 for d in prices_df.columns
                 if prices_df[d].notna().any() and (prices_df[d] != 0).any())
print(f"  {len(prices_df)} stocks  |  {len(dates)} date columns  "
      f"({valid_days} actual trading days)  "
      f"|  {dates[0].strftime('%d-%b-%Y')} -> {dates[-1].strftime('%d-%b-%Y')}\n")

# -- LOAD VOLUME (optional) ----------------------------------------------------
print(f"Loading volume data ...")
volume_df = ml.load_volume(FILE)
if volume_df is not None:
    print(f"  VOLUME sheet loaded: {len(volume_df)} tickers")
    turnover_df = ml.compute_turnover(prices_df, volume_df, stock_tickers)
    print(f"  Turnover computed for {turnover_df['TURNOVER_12M'].notna().sum()} (12M) / "
          f"{turnover_df['TURNOVER_6M'].notna().sum()} (6M) tickers")
else:
    print("  ⚠  No VOLUME sheet found — MDTV filter will be skipped.")
    print("    Run: python update_stock_price.py {universe} to generate volume data.")
    turnover_df = None

# -- LOAD LEDGER ---------------------------------------------------------------
print(f"Loading position ledger ...")
ledger = load_ledger(LEDGER_FILE)

# -- EQUITY CURVE TRACKING -----------------------------------------------------
EQUITY_FILE = f"{UNIVERSE}_equity_history.json"

def _load_equity_history(path: str) -> list:
    p = Path(path)
    if not p.exists():
        return []
    try:
        with open(p, "r") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        bak_path = p.with_suffix(".bak")
        if bak_path.exists():
            print(f"  Warning: '{path}' is corrupted ({e}) — recovering from '{bak_path}'.")
            with open(bak_path, "r") as f:
                return json.load(f)
        raise

def _save_equity_history(data: list, path: str):
    """Persist equity history using an atomic replace so a crash mid-write
    can't leave a truncated JSON file."""
    p = Path(path)
    tmp_path = p.with_suffix(".tmp")
    bak_path = p.with_suffix(".bak")
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2)
    if p.exists():
        shutil.copy2(p, bak_path)
    shutil.move(str(tmp_path), str(p))

print(f"Updating equity curve ...")
eq_history = _load_equity_history(EQUITY_FILE)
today_str = TODAY.isoformat()

# Only record once per day
if not any(e["date"] == today_str for e in eq_history):
    held_tickers = list(ledger.keys())
    n_held = len(held_tickers)

    last_eq_date = None
    if eq_history:
        last_eq_date = datetime.date.fromisoformat(eq_history[-1]["date"])

    # Usable price columns only. The newest column can be an empty placeholder
    # (prices not refreshed yet); treating it as "now" would silently zero the
    # stock leg of the return.
    col_dates = [d.date() if hasattr(d, 'date') else d for d in prices_df.columns]
    _coverage = prices_df.notna().mean().values
    valid_idx = [i for i, c in enumerate(_coverage) if c > 0.5]

    now_idx = valid_idx[-1] if valid_idx else None
    latest_date = col_dates[now_idx] if now_idx is not None else None

    # Return windows tile without overlap or gaps: each run starts from the price
    # date the previous run ended on (`price_date`). Rows written before that
    # field existed fall back to the last valid column on or before their date.
    ref_idx = None
    if valid_idx:
        if eq_history:
            _pd = eq_history[-1].get("price_date")
            _ref_target = datetime.date.fromisoformat(_pd) if _pd else last_eq_date
            for i in valid_idx:
                if col_dates[i] <= _ref_target:
                    ref_idx = i
        elif len(valid_idx) >= 2:
            ref_idx = valid_idx[-2]      # first ever run: previous trading day

    # No column newer than the reference => nothing to measure. The row still
    # records cash accrual; the price move is picked up once prices are updated.
    has_new_prices = ref_idx is not None and now_idx > ref_idx
    ref_date = col_dates[ref_idx] if ref_idx is not None else None

    # Cash accrues over calendar days since the previous row
    gap_calendar_days = max((TODAY - last_eq_date).days, 1) if last_eq_date else 1

    # Portfolio multi-day return — qty-weighted (real position size from the
    # ledger, synced from the trade log) when every held ticker has a known
    # qty; falls back to the old equal-weighted mean otherwise (e.g. a
    # notional entry from this script's own ranking recommendations that
    # hasn't been confirmed via a real trade yet).
    def _ref_px(t):
        """Start price for ticker t over this return window: the reference-
        column close, or the ledger entry_price when the position was opened
        after the reference date, so a new entry isn't credited with the move
        that happened before it was bought."""
        rec = ledger[t]
        if rec["entry_date"] > ref_date and rec["entry_price"] > 0:
            return rec["entry_price"]
        return prices_df.loc[t].iloc[ref_idx]

    used_qty_weighting = False
    if n_held > 0 and has_new_prices:
        qtys_known = all(ledger[t].get("qty") is not None for t in held_tickers)
        if qtys_known:
            val_ref = 0.0
            val_now = 0.0
            for t in held_tickers:
                if t in prices_df.index:
                    qty = ledger[t]["qty"]
                    px_now = prices_df.loc[t].iloc[now_idx]
                    px_ref = _ref_px(t)
                    if pd.notna(px_now) and pd.notna(px_ref) and px_ref > 0:
                        val_ref += qty * px_ref
                        val_now += qty * px_now
            avg_stock_ret = (val_now / val_ref - 1.0) if val_ref > 0 else 0.0
            used_qty_weighting = bool(val_ref > 0)  # numpy.bool_ -> bool (else json.dump rejects it)
        else:
            port_rets = []
            for t in held_tickers:
                if t in prices_df.index:
                    px_now = prices_df.loc[t].iloc[now_idx]
                    px_ref = _ref_px(t)
                    if pd.notna(px_now) and pd.notna(px_ref) and px_ref > 0:
                        port_rets.append(px_now / px_ref - 1.0)
            avg_stock_ret = float(np.mean(port_rets)) if port_rets else 0.0
            print("  Note: qty missing for one or more held tickers — using "
                  "equal-weight fallback for today's equity update. Open the "
                  "dashboard once to sync real quantities from the trade log.")
    else:
        avg_stock_ret = 0.0

    # With no new prices there is no stock return to weight. Record the method that
    # would have applied, so the dashboard doesn't flag the day as an equal-weight
    # fallback (that flag means "a held ticker was missing a synced qty").
    if n_held > 0 and not has_new_prices:
        used_qty_weighting = all(ledger[t].get("qty") is not None for t in held_tickers)

    # Cash drag: prorate by calendar days in gap
    invested_frac = min(n_held / MAX_N, 1.0)
    cash_frac = 1.0 - invested_frac
    cash_ret_for_gap = cash_frac * (LIQUID_YIELD_PA / 365.0) * gap_calendar_days
    portfolio_ret = invested_frac * avg_stock_ret + cash_ret_for_gap

    # Benchmark return (NIFTY 500) over the same window as the portfolio: last
    # NIFTY observation on or before each end date of the price window.
    bench_ret = 0.0
    nifty_px = nifty_series.dropna()
    if has_new_prices and len(nifty_px) >= 2:
        nifty_dates = [d.date() if hasattr(d, 'date') else d for d in nifty_px.index]

        def _nifty_idx_at(dt):
            idx = None
            for k, nd in enumerate(nifty_dates):
                if nd <= dt:
                    idx = k
            return idx

        _n_now, _n_ref = _nifty_idx_at(latest_date), _nifty_idx_at(ref_date)
        if _n_now is not None and _n_ref is not None and _n_now > _n_ref:
            bench_ret = float(nifty_px.iloc[_n_now] / nifty_px.iloc[_n_ref] - 1.0)

    # Compound NAV
    if eq_history:
        prev = eq_history[-1]
        port_nav  = prev["portfolio_nav"] * (1.0 + portfolio_ret)
        bench_nav = prev["benchmark_nav"] * (1.0 + bench_ret)
    else:
        port_nav  = 100.0 * (1.0 + portfolio_ret)
        bench_nav = 100.0 * (1.0 + bench_ret)

    new_entry = {
        "date":          today_str,
        "portfolio_nav": round(port_nav, 4),
        "benchmark_nav": round(bench_nav, 4),
        "portfolio_ret": round(portfolio_ret, 6),
        "benchmark_ret": round(bench_ret, 6),
        "n_held":        n_held,
        "invested_frac": round(invested_frac, 3),
        "qty_weighted":  used_qty_weighting,
        "price_date":    latest_date.isoformat() if latest_date else None,
    }
    # 50-trading-day SMA of the portfolio NAV, saved with the entry (null until 50 trading days
    # of history exist). Same helper the dashboards use, so the numbers match everywhere.
    new_entry[ml.NAV_SMA_KEY] = ml.nav_sma(eq_history + [new_entry])[-1]
    eq_history.append(new_entry)
    _save_equity_history(eq_history, EQUITY_FILE)
    if not has_new_prices:
        print(f"  Note: no price column newer than {ref_date} — stock/benchmark return "
              f"recorded as 0 (cash accrual only); the move is picked up once prices update.")
    _gap_str = f"  (gap: {gap_calendar_days}d)" if gap_calendar_days > 1 else ""
    _wt_str = "qty-weighted" if used_qty_weighting else "equal-weight fallback"
    print(f"  Portfolio NAV: {port_nav:.2f}  |  Benchmark NAV: {bench_nav:.2f}  "
          f"|  Held: {n_held}/{MAX_N}  |  Invested: {invested_frac:.0%}{_gap_str}  |  {_wt_str}")
else:
    print(f"  Already recorded for {today_str} — skipping.")

# -- COMPUTE RANKINGS (unified pipeline from momentum_lib) ---------------------
# ACTIVE: Raw Sharpe (production baseline: CAGR 38.3% / MDD -16.3%)
# DORMANT: Adjusted Sharpe (Skew + Kurtosis penalty: CAGR 42.2% / MDD -20.2%)
print("\nComputing Sharpe rankings ...")
result, regime_score, regime_detail = ml.compute_universe_rankings(
    prices_df, nifty_series, stock_tickers,
    volume_df=volume_df,
    min_turnover_cr=MIN_TURNOVER_CR,
    min_cmp=MIN_CMP,
    min_market_cap=MIN_MARKET_CAP,
    eq_series_filter=EQ_SERIES_FILTER,
    circuit_filter_enabled=CIRCUIT_FILTER_ENABLED,
    circuit_threshold=CIRCUIT_HIT_THRESHOLD,
    stockdb_csv_path=str(STOCKDB_CSV),
    windows=SHARPE_WINDOWS,
    trading_days=TRADING_DAYS,
    rfr_annual=RFR_ANNUAL,
    signal_weights=SIGNAL_WEIGHTS,
    min_n=MIN_N,
    max_n=MAX_N,
    new_entry_threshold=NEW_ENTRY_THRESHOLD,
    dyn_n_full_score=DYN_N_FULL_SCORE,
    regime_filtered_universe=REGIME_FILTERED_UNIVERSE,
)
dynamic_n  = regime_detail["dynamic_n"]
allow_new  = regime_detail["allow_new"]

# Print summary stats for CLI
n_eligible = int(result["RANK"].notna().sum())
n_total    = len(result)
n_non_eq   = int((result.get("SERIES", pd.Series("EQ", index=result.index)) != "EQ").sum())
n_circuit  = int((result.get("TOTAL_CIRCUIT_HITS", pd.Series(0, index=result.index)) >= CIRCUIT_HIT_THRESHOLD).sum())
n_cmp_fail = int((~result.get("CMP_ELIGIBLE", pd.Series(True, index=result.index))).sum())
n_mcap_fail = int((~result.get("MCAP_ELIGIBLE", pd.Series(True, index=result.index))).sum())
print(f"  {n_eligible} / {n_total} stocks eligible "
      f"(52H >= -25% AND MDTV >= {MIN_TURNOVER_CR} Cr"
      f"{' AND Series=EQ' if EQ_SERIES_FILTER else ''}"
      f"{' AND Circuit<' + str(CIRCUIT_HIT_THRESHOLD) if CIRCUIT_FILTER_ENABLED else ''})")
if EQ_SERIES_FILTER:
    print(f"  Series EQ filter: {n_non_eq} non-EQ stocks excluded")
if CIRCUIT_FILTER_ENABLED:
    print(f"  Circuit hit filter (>= {CIRCUIT_HIT_THRESHOLD} days): {n_circuit} stocks excluded")
if MIN_CMP and MIN_CMP > 0:
    print(f"  Min CMP filter (>= Rs {MIN_CMP}): {n_cmp_fail} stocks excluded from NEW entries "
          f"(existing holdings unaffected)")
if MIN_MARKET_CAP and MIN_MARKET_CAP > 0:
    print(f"  Min Market Cap filter (>= Rs {MIN_MARKET_CAP} Cr): {n_mcap_fail} stocks excluded "
          f"from NEW entries (existing holdings unaffected)")

print(f"\nDynamic Regime Score ...")
print(f"  Regime Score  : {regime_score:.2f}  "
      f"(EMA50Brdth={regime_detail['ema50_score']:.2f}  "
      f"TrendBrdth={regime_detail['ema_trend_score']:.2f}  "
      f"Breadth={regime_detail['breadth_score']:.2f}  "
      f"Mom={regime_detail['momentum_score']:.2f})")
print(f"  Dynamic N     : {dynamic_n}  "
      f"({'NEW BUYS ALLOWED' if allow_new else 'NO NEW BUYS  (score < ' + str(NEW_ENTRY_THRESHOLD) + ')'}  )")
print(f"  Regime basis  : {regime_detail['regime_universe']} ({regime_detail['regime_universe_n']} stocks)  |  "
      f"whole {regime_detail['whole_score']:.2f} / N={regime_detail['whole_dynamic_n']}  vs  "
      f"filtered {regime_detail['filtered_score']:.2f} / N={regime_detail['filtered_dynamic_n']} "
      f"({regime_detail['filtered_universe_n']} stocks)")

# -- EXIT EVALUATION -----------------------------------------------------------
#
# Exit triggers — evaluated independently for every held position.
#
# EXIT_52H  — 52H disqualification.
#   The stock has PCT_FROM_52H < -25%.
#   This overrides the 28-day hold lock unconditionally.
#
# EXIT_FILTER — Non-rank eligibility disqualification.
#   The stock has no RANK for a non-52H reason, e.g. MDTV failure or missing data.
#   This is kept separate so liquidity/data issues are not mislabeled as 52H breaches.
#
# EXIT_REL_DD — Relative 52H drawdown breach.
#   The stock has REL_52H_DD < REL_DD_BREACH_THRESHOLD, i.e. it is drawing
#   down worse than the benchmark (relative to each one's own peak) by more
#   than the configured margin. Respects the 28-day hold lock, same as
#   EXIT_RANK.
#
# EXIT_RANK — Rank-based exit.
#   The stock's rank has fallen beyond HOLD_RANK_BUFFER (from dashboard_config.json)
#   AND the stock has been held for at least MIN_HOLD_DAYS (28 days).
#   The hold lock protects against rank whipsaw for recently bought stocks.
#
# DYNAMIC REGIME — new entries gated by regime_score >= NEW_ENTRY_THRESHOLD.
#   Portfolio size = dynamic_n. Below threshold: exits only, no new buys.
#
print(f"\n{'-'*60}")
print(f"  EXIT EVALUATION  ({TODAY.strftime('%d-%b-%Y')})")
print(f"  Held positions   : {len(ledger)}")
print(f"{'-'*60}")

exit_52h_list    = []   # immediate exits — 52H breach (lock overridden)
exit_filter_list = []   # non-52H eligibility exits — e.g. MDTV failure / missing rank
exit_reldd_list  = []   # relative 52H drawdown exits — respects hold lock
exit_rank_list   = []   # rank exits — rank > 40 AND hold >= 28 days
hold_list        = []   # retained positions

for ticker, rec in ledger.items():
    held_days  = days_held(ticker, ledger)
    rank_val   = result.loc[ticker, "RANK"] if ticker in result.index else np.nan
    pct52h_val = result.loc[ticker, "PCT_FROM_52H"] if ticker in result.index else np.nan
    reldd_val  = result.loc[ticker, "REL_52H_DD"] if ticker in result.index else np.nan
    adtv_val   = result.loc[ticker, "ADTV_ELIGIBLE"] if (
        ticker in result.index and "ADTV_ELIGIBLE" in result.columns
    ) else True

    # -- Trigger 1: 52H disqualification (direct 52H test)
    if pd.notna(pct52h_val) and pct52h_val < -25:
        exit_52h_list.append({
            "ticker":       ticker,
            "held_days":    held_days,
            "rank":         None,
            "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
            "rel_dd":       round(reldd_val, 1) if pd.notna(reldd_val) else None,
            "entry_date":   rec["entry_date"].isoformat(),
            "entry_price":  rec["entry_price"],
            "exit_trigger": "52H_BREACH",
        })

    # -- Trigger 1b: non-52H eligibility failure (Circuit / Series / MDTV / missing data)
    elif pd.isna(rank_val):
        is_circ_fail = False
        if CIRCUIT_FILTER_ENABLED and ticker in result.index and "TOTAL_CIRCUIT_HITS" in result.columns:
            c_h = result.loc[ticker, "TOTAL_CIRCUIT_HITS"]
            if pd.notna(c_h) and c_h >= CIRCUIT_HIT_THRESHOLD:
                is_circ_fail = True

        is_seq_fail = False
        if EQ_SERIES_FILTER and STOCKDB_CSV.exists() and ticker in result.index:
            s_val = result.loc[ticker, "SERIES"] if "SERIES" in result.columns else None
            if pd.notna(s_val) and str(s_val).strip() != "EQ":
                is_seq_fail = True

        if is_circ_fail:
            trigger = "CIRCUIT_BREACH"
        elif is_seq_fail:
            trigger = "SERIES_BREACH"
        elif not bool(adtv_val):
            trigger = "ADTV_FAIL"
        else:
            trigger = "FILTER_BREACH"

        exit_filter_list.append({
            "ticker":       ticker,
            "held_days":    held_days,
            "rank":         None,
            "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
            "rel_dd":       round(reldd_val, 1) if pd.notna(reldd_val) else None,
            "entry_date":   rec["entry_date"].isoformat(),
            "entry_price":  rec["entry_price"],
            "exit_trigger": trigger,
        })

    # -- Trigger 2: Relative 52H drawdown exit (respects 28-day lock)
    elif pd.notna(reldd_val) and reldd_val < REL_DD_BREACH_THRESHOLD:
        if held_days >= MIN_HOLD_DAYS:
            exit_reldd_list.append({
                "ticker":       ticker,
                "held_days":    held_days,
                "rank":         int(rank_val) if pd.notna(rank_val) else None,
                "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
                "rel_dd":       round(reldd_val, 1),
                "entry_date":   rec["entry_date"].isoformat(),
                "entry_price":  rec["entry_price"],
                "exit_trigger": "REL_DD_BREACH",
            })
        else:
            # Relative drawdown breached but hold lock still active — hold and note
            hold_list.append({
                "ticker":       ticker,
                "held_days":    held_days,
                "rank":         int(rank_val) if pd.notna(rank_val) else None,
                "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
                "rel_dd":       round(reldd_val, 1),
                "note":         f"rel_dd {reldd_val:.1f} < {REL_DD_BREACH_THRESHOLD} but lock active "
                                f"({held_days}/{MIN_HOLD_DAYS}d)",
            })

    # -- Trigger 3: Rank exit (respects 28-day lock)
    elif rank_val > HOLD_RANK_BUFFER:
        if held_days >= MIN_HOLD_DAYS:
            exit_rank_list.append({
                "ticker":       ticker,
                "held_days":    held_days,
                "rank":         int(rank_val),
                "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
                "rel_dd":       round(reldd_val, 1) if pd.notna(reldd_val) else None,
                "entry_date":   rec["entry_date"].isoformat(),
                "entry_price":  rec["entry_price"],
                "exit_trigger": "RANK_EXIT",
            })
        else:
            # Rank has dropped but hold lock still active — hold and note
            hold_list.append({
                "ticker":       ticker,
                "held_days":    held_days,
                "rank":         int(rank_val),
                "pct_52h":      round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
                "rel_dd":       round(reldd_val, 1) if pd.notna(reldd_val) else None,
                "note":         f"rank {int(rank_val)} > {HOLD_RANK_BUFFER} but lock active "
                                f"({held_days}/{MIN_HOLD_DAYS}d)",
            })
    else:
        # Healthy — rank within buffer, no 52H breach, no rel_dd breach
        hold_list.append({
            "ticker":    ticker,
            "held_days": held_days,
            "rank":      int(rank_val),
            "pct_52h":   round(pct52h_val, 1) if pd.notna(pct52h_val) else None,
            "rel_dd":    round(reldd_val, 1) if pd.notna(reldd_val) else None,
            "note":      "HOLD",
        })

# -- PRINT EXIT SUMMARY --------------------------------------------------------
all_exits = exit_52h_list + exit_filter_list + exit_reldd_list + exit_rank_list

if exit_52h_list:
    print(f"\n  [EXIT — 52H BREACH]  Sell immediately. Hold lock overridden.")
    print(f"  {'TICKER':<14} {'HELD':>5}  {'RANK':>6}  {'52H%':>7}  {'ENTRY':>10}  {'@ PRICE':>10}")
    print(f"  {'-'*62}")
    for e in exit_52h_list:
        print(f"  {e['ticker']:<14} {e['held_days']:>4}d  "
              f"  {'NaN':>6}  {str(e['pct_52h']):>7}  "
              f"{e['entry_date']:>10}  {e['entry_price']:>10,.2f}")

if exit_filter_list:
    print(f"\n  [EXIT — ELIGIBILITY]  Failed non-52H eligibility filter.")
    print(f"  {'TICKER':<14} {'HELD':>5}  {'TRIGGER':>10}  {'52H%':>7}  {'ENTRY':>10}  {'@ PRICE':>10}")
    print(f"  {'-'*70}")
    for e in exit_filter_list:
        print(f"  {e['ticker']:<14} {e['held_days']:>4}d  "
              f"  {e['exit_trigger']:>10}  {str(e['pct_52h']):>7}  "
              f"{e['entry_date']:>10}  {e['entry_price']:>10,.2f}")

if exit_reldd_list:
    print(f"\n  [EXIT — REL DD BREACH]  Rel_52H_DD < {REL_DD_BREACH_THRESHOLD}% and hold >= {MIN_HOLD_DAYS} days.")
    print(f"  {'TICKER':<14} {'HELD':>5}  {'RANK':>6}  {'52H%':>7}  {'REL_DD':>7}  {'ENTRY':>10}  {'@ PRICE':>10}")
    print(f"  {'-'*70}")
    for e in exit_reldd_list:
        print(f"  {e['ticker']:<14} {e['held_days']:>4}d  "
              f"  {str(e['rank']):>6}  {str(e['pct_52h']):>7}  {str(e['rel_dd']):>7}  "
              f"{e['entry_date']:>10}  {e['entry_price']:>10,.2f}")

if exit_rank_list:
    print(f"\n  [EXIT — RANK DROP]  Rank > {HOLD_RANK_BUFFER} and hold >= {MIN_HOLD_DAYS} days.")
    print(f"  {'TICKER':<14} {'HELD':>5}  {'RANK':>6}  {'52H%':>7}  {'ENTRY':>10}  {'@ PRICE':>10}")
    print(f"  {'-'*62}")
    for e in exit_rank_list:
        print(f"  {e['ticker']:<14} {e['held_days']:>4}d  "
              f"  {e['rank']:>6}  {str(e['pct_52h']):>7}  "
              f"{e['entry_date']:>10}  {e['entry_price']:>10,.2f}")

if hold_list:
    print(f"\n  [HOLD]  {len(hold_list)} position(s) retained.")
    print(f"  {'TICKER':<14} {'HELD':>5}  {'RANK':>6}  {'52H%':>7}  NOTE")
    print(f"  {'-'*62}")
    for h in hold_list:
        print(f"  {h['ticker']:<14} {h['held_days']:>4}d  "
              f"  {str(h['rank']):>6}  {str(h['pct_52h']):>7}  {h['note']}")

if not ledger:
    print("  No open positions in ledger — nothing to evaluate.")

print(f"\n  Summary: {len(exit_52h_list)} 52H exit(s)  |  "
      f"{len(exit_filter_list)} eligibility exit(s)  |  "
      f"{len(exit_reldd_list)} rel-DD exit(s)  |  "
      f"{len(exit_rank_list)} rank exit(s)  |  {len(hold_list)} hold(s)")
print(f"{'-'*60}")

# -- ENTRY CANDIDATES ----------------------------------------------------------
#
# New entries this week:
#   - Best-ranked stocks not already held, enough to fill whatever slots are
#     open after today's exits -- NOT simply "top dynamic_n minus held names",
#     since a held stock can rank below dynamic_n without being exited (the
#     exit rule uses the much looser HOLD_RANK_BUFFER). Scanning only
#     result.head(dynamic_n) undercounts when held names have drifted below
#     that cutoff, and overcounts (stages more notional ledger entries below
#     than there are open slots) whenever fewer of them have. Confirmed via
#     the 2026-09-21 rebalance: 15 held after exits, dynamic_n=18 (3 slots
#     open), but the old head(dynamic_n)-based logic produced 8 "candidates".
#   - Only when regime_score >= NEW_ENTRY_THRESHOLD
#
currently_held  = set(ledger.keys()) - {e["ticker"] for e in all_exits}
top_n_tickers   = result.head(dynamic_n).index.tolist()  # used later for allocation weighting only
n_new_positions = dynamic_n - len(currently_held)

if allow_new and n_new_positions > 0:
    entry_candidates = []
    for t in result.index:  # already RANK-sorted; walks past dynamic_n if it must
        if t in currently_held:
            continue
        if not bool(result.loc[t].get("CMP_ELIGIBLE", True)):
            continue  # below Min CMP — blocked for new entries only, held positions unaffected
        if not bool(result.loc[t].get("MCAP_ELIGIBLE", True)):
            continue  # below Min Market Cap — blocked for new entries only, held positions unaffected
        if len(entry_candidates) >= n_new_positions:
            break
        entry_candidates.append(t)

    if entry_candidates:
        print(f"\n  [NEW ENTRIES — REGIME SCORE {regime_score:.2f}]  {len(entry_candidates)} candidate(s) "
              f"({n_new_positions} slot(s) open):")
        for t in entry_candidates:
            px = prices_df.loc[t].dropna()
            last_px = px.iloc[-1] if len(px) > 0 else np.nan
            rank_val = result.loc[t, 'RANK']
            rank_str = f"{int(rank_val):>3}" if pd.notna(rank_val) else "  —"
            print(f"    {t:<14}  rank {rank_str}  "
                  f"last price: {last_px:,.2f}")
    else:
        print(f"\n  [NEW ENTRIES]  No eligible candidates found to fill {n_new_positions} open slot(s).")
elif allow_new:
    entry_candidates = []
    print(f"\n  [NEW ENTRIES]  Portfolio already holds {len(currently_held)}/{dynamic_n} target "
          f"position(s) after exits. No new buys.")
else:
    entry_candidates = []
    print(f"\n  [NEW ENTRIES BLOCKED]  Regime score {regime_score:.2f} < threshold {NEW_ENTRY_THRESHOLD}")
    print(f"  No new buys this week. Existing positions monitored for exit only.")

# -- LEDGER (READ-ONLY) --------------------------------------------------------
#
# The positions ledger is NOT touched here. Exits and new entries above are
# recommendations only; the ledger changes when the trades are actually logged
# (the dashboards / webapp re-sync it from the trade log). Writing the
# recommendations into it staged names you never bought and dropped exits you
# had not yet sold, so the next run's holdings count and NAV were wrong.
print(f"\n  Ledger '{LEDGER_FILE}' left unchanged (read-only here; it follows the trade log).")

# -- CAPITAL ALLOCATION (VOLATILITY WEIGHTING) ---------------------------------
print("\nCalculating Dynamic Volatility Weights for Top N Portfolio ...")

result["TARGET_WT"] = np.nan
result["ALLOC_INR"] = np.nan

raw_weights = {}
for ticker in top_n_tickers:
    comp_score = result.loc[ticker, "COMPOSITE"]
    px = prices_df.loc[ticker].dropna()

    if len(px) > 10:
        vols = []
        for w in [252, 189, 126, 63]:
            px_w  = px.iloc[-w:] if len(px) >= w else px
            log_r = np.diff(np.log(px_w.values))
            if len(log_r) > 5:
                vols.append(np.std(log_r, ddof=1) * np.sqrt(252))
        if vols and np.mean(vols) > 0:
            raw_weights[ticker] = comp_score / np.mean(vols)
        else:
            raw_weights[ticker] = comp_score
    else:
        raw_weights[ticker] = comp_score

total_raw = sum(raw_weights.values())
for ticker in top_n_tickers:
    norm_w      = raw_weights[ticker] / total_raw if total_raw > 0 else 1.0 / len(top_n_tickers)
    raw_alloc   = norm_w * PORTFOLIO_CAPITAL
    capped_alloc = min(raw_alloc, MAX_POSITION_SIZE_INR)
    capped_w    = capped_alloc / PORTFOLIO_CAPITAL if PORTFOLIO_CAPITAL > 0 else 0.0
    result.loc[ticker, "TARGET_WT"] = capped_w
    result.loc[ticker, "ALLOC_INR"] = capped_alloc

total_equity_weight = result["TARGET_WT"].sum()   # TARGET_WT is NaN outside top_n_tickers, so this
                                                    # correctly totals all dynamic_n target positions
total_cash_weight   = max(0.0, 1.0 - total_equity_weight)
total_cash_inr      = total_cash_weight * PORTFOLIO_CAPITAL

# -- CONSOLE OUTPUT ------------------------------------------------------------
SEP  = "-" * 100
HEAD = (f"{'RNK':>4}  {'TICKER':<12}  {'STATUS':<10}  {'TARGET_WT':>9}  {'ALLOC_INR':>11}  "
        f"{'SHARPE_ALL':>10}  {'RES_MOM':>9}  {'SHARPE_3':>9}  {'52H%':>8}")

# Determine per-ticker display status
exit_tickers  = {e["ticker"] for e in exit_52h_list}
filter_exit_set = {e["ticker"] for e in exit_filter_list}
reldd_exit_set = {e["ticker"] for e in exit_reldd_list}
rank_exit_set = {e["ticker"] for e in exit_rank_list}
new_entry_set = set(entry_candidates)

def ticker_status(ticker):
    if ticker in exit_tickers:   return "EXIT-52H"
    if ticker in filter_exit_set:return "EXIT-FLTR"
    if ticker in reldd_exit_set: return "EXIT-RELDD"
    if ticker in rank_exit_set:  return "EXIT-RANK"
    if ticker in new_entry_set:  return "NEW BUY"
    if ticker in currently_held: return "HOLD"
    return "WATCH"

print(f"\n{'':=<100}")
print(f"  {UNIVERSE} MOMENTUM - TOP {dynamic_n} (Dynamic N)  .  Sharpe Z + Sharpe 3W + Residual")
print(f"  REGIME SCORE   : {regime_score:.2f}  "
      f"(EMA50Brdth={regime_detail['ema50_score']:.2f}  "
      f"TrendBrdth={regime_detail['ema_trend_score']:.2f}  "
      f"Breadth={regime_detail['breadth_score']:.2f}  "
      f"Mom={regime_detail['momentum_score']:.2f})  "
      f"{'| NEW BUYS ALLOWED' if allow_new else '| NEW BUYS BLOCKED'}")
print(f"  Windows        : 12M/9M/6M/3M (Overlapping)  |  RFR={RFR_ANNUAL*100:.1f}%")
print(f"  Policies       : Weekly | {MIN_HOLD_DAYS}-Day Hold Lock | "
      f"52H% >= -25% | Rank buffer = {HOLD_RANK_BUFFER}")
print(f"  Capital Model  : {PORTFOLIO_CAPITAL:,.0f} INR | {MAX_WT_PCT:.1f}% Cap "
      f"({MAX_POSITION_SIZE_INR:,.0f} INR) Vol Sizing | "
      f"Cash yield {LIQUID_YIELD_PA*100:.0f}% p.a. | "
      f"Regime band {NEW_ENTRY_THRESHOLD:g} (entry) - {DYN_N_FULL_SCORE:g} (full N)")
print(f"{'':=<100}")

print(HEAD); print(SEP)

def fs(v, w=7): return f"{v:>{w}.3f}" if pd.notna(v) else f"{'--':>{w}}"
def fp(v, w=7): return f"{v:>{w}.1f}" if pd.notna(v) else f"{'--':>{w}}"
def fw(v, w=7): return f"{v*100:>{w}.1f}%" if pd.notna(v) else f"{'--':>{w}}"

for i, (ticker, row) in enumerate(result.head(dynamic_n).iterrows(), 1):
    status = ticker_status(ticker)
    print(f"{i:>4}  {ticker:<12}  {status:<10}  "
          f"{fw(row['TARGET_WT'],8)}     {row['ALLOC_INR']:9,.0f}  "
          f"{fs(row['COMPOSITE'],10)}  "
          f"{fs(row['RES_MOM'],9)}  {fs(row['SHARPE_3'],9)}  "
          f"{fp(row['PCT_FROM_52H'], 8)}")

print(SEP)
print(f" {'-':>4}  {'CASH (LIQUID)':<12}  {'':10}  {total_cash_weight*100:8.1f}%     "
      f"{total_cash_inr:9,.0f}")
print(SEP)
print(f"\n  SHARPE_ALL = mean(Z_12M..Z_3M)  |  "
      f"SHARPE_3 = mean(Z_12M,Z_6M,Z_3M)  |  "
      f"RES_MOM = residual Information Ratio composite (display only)\n")

# -- EXCEL OUTPUT --------------------------------------------------------------
print(f"Writing {OUTPUT_FILE} ...")
wb_out = openpyxl.Workbook()
wb_out.remove(wb_out.active)

def fill(hex_colour):
    return PatternFill("solid", fgColor=hex_colour)

def border_all():
    s = Side(style="thin", color="CCCCCC")
    return Border(left=s, right=s, top=s, bottom=s)

HDR_FILL    = fill("E8EEF2")
ALT_FILL    = fill("F8F9FA")
POS_FILL    = fill("E6F4EA")
NEG_FILL    = fill("FCE8E6")
EXIT52_FILL = fill("FFF3E0")   # amber — 52H exit
EXITRK_FILL = fill("FCE8E6")   # red-tint — rank exit
NEWBY_FILL  = fill("E8F5E9")   # green-tint — new buy
HOLD_FILL   = fill("FFFFFF")

GOLD_FONT   = Font(name="Calibri", color="1A365D", bold=True,  size=11)
CYAN_FONT   = Font(name="Calibri", color="0055CC", bold=True,  size=11)
TEXT_FONT   = Font(name="Calibri", color="111111",             size=11)
MUTED_FONT  = Font(name="Calibri", color="707070",             size=11)
HDR_FONT    = Font(name="Calibri", color="1A365D", bold=True,  size=11)
GREEN_FONT  = Font(name="Calibri", color="137333", bold=True,  size=11)
RED_FONT    = Font(name="Calibri", color="C5221F", bold=True,  size=11)
AMBER_FONT  = Font(name="Calibri", color="E65100", bold=True,  size=11)

def set_hdr(cell, value):
    cell.value     = value
    cell.font      = HDR_FONT
    cell.fill      = HDR_FILL
    cell.alignment = Alignment(horizontal="center", vertical="center")
    cell.border    = border_all()

def set_cell(cell, value, font=None, bg=None, num_fmt=None, align="right"):
    cell.value     = value
    cell.font      = font or TEXT_FONT
    cell.fill      = bg or fill("FFFFFF")
    cell.alignment = Alignment(horizontal=align, vertical="center")
    cell.border    = border_all()
    if num_fmt:
        cell.number_format = num_fmt

def row_style(ticker):
    """Return (font, bg_fill) based on exit / entry status."""
    if ticker in exit_tickers:   return AMBER_FONT, EXIT52_FILL
    if ticker in filter_exit_set:return RED_FONT,   EXITRK_FILL
    if ticker in reldd_exit_set: return RED_FONT,   EXITRK_FILL
    if ticker in rank_exit_set:  return RED_FONT,   EXITRK_FILL
    if ticker in new_entry_set:  return GREEN_FONT, NEWBY_FILL
    return GOLD_FONT, HOLD_FILL

# -- SHEET 1 — TOP20 -----------------------------------------------------------
ws1 = wb_out.create_sheet("TOP20")
ws1.sheet_view.showGridLines = False
ws1.freeze_panes = "C3"

ws1.merge_cells("A1:G1")
tc           = ws1["A1"]
tc.value     = (f"{UNIVERSE} MOMENTUM  .  Top {dynamic_n} (Dynamic N)  .  "
                f"Filter: PCT_FROM_52H >= -25%  .  RFR={RFR_ANNUAL*100:.1f}%  .  "
                f"{dates[0].strftime('%d-%b-%Y')} -> {dates[-1].strftime('%d-%b-%Y')}  .  "
                f"Regime Score: {regime_score:.2f} ({'BUY' if allow_new else 'NO NEW BUYS'})  .  Run: {TODAY.strftime('%d-%b-%Y')}")
tc.font      = Font(name="Calibri",
                    color="FF2222" if not allow_new else "1A365D",
                    bold=True, size=11)
tc.fill      = fill("2A0000") if not allow_new else fill("F0F4F8")
tc.alignment = Alignment(horizontal="center", vertical="center")
ws1.row_dimensions[1].height = 22

top20_cols = [
    ("RNK",        5), ("TICKER",    12), ("STATUS",    11),
    ("TARGET_WT%", 11), ("ALLOC_INR", 13),
    ("SHARPE_ALL", 12), ("RES_MOM",   10), ("SHARPE_3", 10), ("52H%", 10),
]
for c, (col_name, col_w) in enumerate(top20_cols, 1):
    set_hdr(ws1.cell(row=2, column=c), col_name)
    ws1.column_dimensions[get_column_letter(c)].width = col_w
ws1.row_dimensions[2].height = 18

for i, (ticker, row) in enumerate(result.head(dynamic_n).iterrows(), 3):
    row_fnt, row_bg = row_style(ticker)
    rank_v          = int(row["RANK"]) if pd.notna(row["RANK"]) else None
    pct52h          = row["PCT_FROM_52H"]
    pct52h_ok       = pd.notna(pct52h) and pct52h >= -25
    pct52h_fnt      = GREEN_FONT if pct52h_ok else RED_FONT
    status          = ticker_status(ticker)

    values = [
        (rank_v,           row_fnt,   row_bg, None),
        (ticker,           row_fnt,   row_bg, None),
        (status,           row_fnt,   row_bg, None),
        (row["TARGET_WT"], row_fnt,   row_bg, "0.00%"),
        (row["ALLOC_INR"], row_fnt,   row_bg, "₹_ * #,##0_ ;_ * -#,##0_ ;_ * \"-\"_ ;_ @_ "),
        (row["COMPOSITE"], CYAN_FONT, row_bg, "0.000"),
        (row["RES_MOM"],   TEXT_FONT, row_bg, "0.000"),
        (row["SHARPE_3"],  CYAN_FONT, row_bg, "0.000"),
        (pct52h,           pct52h_fnt,row_bg, "0.0"),
    ]
    for c, (val, fnt, bg_c, nfmt) in enumerate(values, 1):
        v = None if (isinstance(val, float) and np.isnan(val)) else val
        set_cell(ws1.cell(row=i, column=c), v, fnt, bg_c, nfmt,
                 align="left" if c == 2 else "right")
    ws1.row_dimensions[i].height = 16

# Cash summary row
summary_row = dynamic_n + 3
set_cell(ws1.cell(row=summary_row, column=1), "-",             GOLD_FONT, fill("FFFFFF"), None)
set_cell(ws1.cell(row=summary_row, column=2), "CASH (LIQUID)", GOLD_FONT, fill("FFFFFF"), None, align="left")
set_cell(ws1.cell(row=summary_row, column=3), "",              MUTED_FONT,fill("FFFFFF"), None)
set_cell(ws1.cell(row=summary_row, column=4), total_cash_weight, GOLD_FONT, fill("FFFFFF"), "0.00%")
set_cell(ws1.cell(row=summary_row, column=5), total_cash_inr,  GOLD_FONT, fill("FFFFFF"),
         "₹_ * #,##0_ ;_ * -#,##0_ ;_ * \"-\"_ ;_ @_ ")
for extra_col in range(6, 10):
    set_cell(ws1.cell(row=summary_row, column=extra_col), "-", MUTED_FONT, fill("FFFFFF"), None)

# -- SHEET 2 — EXITS -----------------------------------------------------------
ws_exit = wb_out.create_sheet("EXITS")
ws_exit.sheet_view.showGridLines = False

ws_exit.merge_cells("A1:I1")
te           = ws_exit["A1"]
te.value     = (f"Exit Actions  .  {TODAY.strftime('%d-%b-%Y')}  .  "
                f"{len(all_exits)} exit(s) this rebalance")
te.font      = Font(name="Calibri", color="C5221F", bold=True, size=11)
te.fill      = fill("FFF3E0")
te.alignment = Alignment(horizontal="center", vertical="center")
ws_exit.row_dimensions[1].height = 22

exit_cols = [
    ("TICKER", 14), ("TRIGGER", 14), ("RANK", 8), ("52H%", 8), ("REL_DD", 8),
    ("HELD_DAYS", 10), ("ENTRY_DATE", 12), ("ENTRY_PRICE", 13), ("NOTE", 30),
]
for c, (col_name, col_w) in enumerate(exit_cols, 1):
    set_hdr(ws_exit.cell(row=2, column=c), col_name)
    ws_exit.column_dimensions[get_column_letter(c)].width = col_w
ws_exit.row_dimensions[2].height = 18

for i, e in enumerate(all_exits, 3):
    is_52h = e["exit_trigger"] == "52H_BREACH"
    row_fnt = AMBER_FONT if is_52h else RED_FONT
    row_bg  = EXIT52_FILL if is_52h else EXITRK_FILL
    note    = (
        "Lock overridden — 52H breach" if is_52h
        else f"Rank > {HOLD_RANK_BUFFER}, held >= {MIN_HOLD_DAYS}d" if e["exit_trigger"] == "RANK_EXIT"
        else f"Rel_52H_DD < {REL_DD_BREACH_THRESHOLD}%, held >= {MIN_HOLD_DAYS}d" if e["exit_trigger"] == "REL_DD_BREACH"
        else "Failed non-52H eligibility filter"
    )
    vals = [
        (e["ticker"],      row_fnt, row_bg),
        (e["exit_trigger"],row_fnt, row_bg),
        (e.get("rank"),    row_fnt, row_bg),
        (e["pct_52h"],     row_fnt, row_bg),
        (e.get("rel_dd"),  row_fnt, row_bg),
        (e["held_days"],   row_fnt, row_bg),
        (e["entry_date"],  row_fnt, row_bg),
        (e["entry_price"], row_fnt, row_bg),
        (note,             TEXT_FONT, row_bg),
    ]
    for c, (val, fnt, bg_c) in enumerate(vals, 1):
        set_cell(ws_exit.cell(row=i, column=c), val, fnt, bg_c,
                 align="left" if c in (1, 2, 9) else "right")
    ws_exit.row_dimensions[i].height = 16

if not all_exits:
    ws_exit.merge_cells("A3:I3")
    nc = ws_exit["A3"]
    nc.value = "No exits this rebalance."
    nc.font  = MUTED_FONT
    nc.alignment = Alignment(horizontal="center", vertical="center")

# -- SHEET 3 — CALCS -----------------------------------------------------------
ws2 = wb_out.create_sheet("CALCS")
ws2.sheet_view.showGridLines = False
ws2.freeze_panes = "C3"

ws2.merge_cells("A1:AD1")
t2           = ws2["A1"]
t2.value     = (f"{UNIVERSE}  .  Full Calculations  .  All {len(stock_tickers)} stocks  .  "
                f"{dates[0].strftime('%d-%b-%Y')} -> {dates[-1].strftime('%d-%b-%Y')}  .  "
                f"Regime Score: {regime_score:.2f}")
t2.font      = Font(name="Calibri",
                    color="FF2222" if not allow_new else "1A365D",
                    bold=True, size=11)
t2.fill      = fill("2A0000") if not allow_new else fill("F0F4F8")
t2.alignment = Alignment(horizontal="center", vertical="center")
ws2.row_dimensions[1].height = 22

calcs_cols = [
    ("RANK",       6), ("TICKER",    12),
    ("S_12M",      9), ("S_9M",       9), ("S_6M",     9), ("S_3M",    9),
    ("Z_12M",      9), ("Z_9M",       9), ("Z_6M",     9), ("Z_3M",    9),
    ("SHARPE_ALL",10), ("SHARPE_3",  10),
    ("RS_12M",     9), ("RS_9M",      9), ("RS_6M",    9), ("RS_3M",   9),
    ("RZ_12M",     9), ("RZ_9M",      9), ("RZ_6M",    9), ("RZ_3M",   9),
    ("RES_MOM",   10),
    ("3M%",        8), ("12M%",     8),
    ("52H%",      10), ("REL_DD",    10), ("BETA",      8),
    ("CLENOW_SCORE", 13),
    ("ATH",        11), ("ATH_DATE",  11), ("PCT_FROM_ATH", 13),
    ("RET_2Y",      9), ("RET_2Y_NOTE", 36),
]
# Display-only: Clenow book score (90d exp-regression slope x R2). Not used in
# ranking, regime or entries/exits.
clenow_scores = ml.compute_clenow_book_scores(prices_df, stock_tickers)

# Display-only: all-time high on a closing basis (see the docstring). Never allowed to break the run.
ATH_CACHE_PATH = _SCRIPT_DIR / ml.ATH_CACHE_FILENAME


def _dhan_history_fetcher():
    """fetch_history(symbols) for ml.update_ath_cache, or None when Dhan is not importable."""
    _dh_dir = _GITHUB_ROOT / "dhan_datahq"
    if str(_dh_dir) not in sys.path:
        sys.path.insert(0, str(_dh_dir))
    try:
        import dhandata as _dh
    except Exception as e:
        print(f"  ATH: Dhan library not available ({e}) -- skipping the backfill.")
        return None
    try:
        import update_stock_price_dhan as _usp          # renamed-ticker map shared with the price updater
        _alias = dict(_usp.ALIAS_MAP)
    except Exception:
        _alias = {}
    _to_default = (TODAY + datetime.timedelta(days=1)).isoformat()   # Dhan's toDate is non-inclusive

    def fetch(symbols, from_date=None, to_date=None):
        data, unmatched, failed = _dh.get_daily_history_bulk(
            symbols, from_date=from_date or ml.ATH_HISTORY_START, to_date=to_date or _to_default,
            fields=["close"], alias_map=_alias, progress=False)
        # A symbol the provider knows but returned no usable bars for gets an EMPTY series (not "unmatched"):
        # the ATH backfill treats it as no data; the 2Y return reads it as "listed after the fetched range".
        closes = {t: (df["close"] if "close" in df.columns else pd.Series(dtype=float)) for t, df in data.items()}
        return closes, list(unmatched), failed
    return fetch


print("Computing all-time highs ...")
_ath_cache = ml.load_ath_cache(ATH_CACHE_PATH)
_ath_missing = [t for t in stock_tickers if not (_ath_cache.get(t) or {}).get("full")]
if _args.no_ath_fetch:
    print(f"  --no-ath-fetch: {len(_ath_missing)} ticker(s) without a cached ATH stay blank.")
elif _ath_missing:
    print(f"  {len(_ath_missing)} ticker(s) have no cached all-time high; fetching their full history "
          f"from Dhan (~5 per second, progress is saved, safe to interrupt) ...")
    try:
        _fetch = _dhan_history_fetcher()
        if _fetch is not None:
            _st = ml.update_ath_cache(_ath_cache, stock_tickers, _fetch,
                                      on_chunk=lambda c: ml.save_ath_cache(ATH_CACHE_PATH, c))
            if _st["aborted"]:
                print("  ATH: Dhan rate-limited the run; the rest will be fetched next time.")
    except Exception as e:
        print(f"  ATH: backfill stopped ({e}); continuing with what is cached.")
ath_table = ml.compute_ath_table(prices_df, stock_tickers, _ath_cache)
try:
    ml.save_ath_cache(ATH_CACHE_PATH, _ath_cache)
except OSError as e:
    print(f"  ATH: could not write {ATH_CACHE_PATH.name} ({e})")
print(f"  ATH available for {int(ath_table['ATH'].notna().sum())} of {len(ath_table)} tickers")

# Display-only: 2-year return (see the docstring). Never allowed to break the run.
RET2Y_CACHE_PATH = _SCRIPT_DIR / ml.RET2Y_CACHE_FILENAME
print("Computing 2-year returns ...")
_px_dates = pd.to_datetime(prices_df.columns)
_last_priced = _px_dates[prices_df.notna().any(axis=0).values].max().date()
_wb_start = _px_dates.min().date()
_ret2y_anchor = ml.ret2y_anchor_date(_last_priced)
print(f"  latest price {_last_priced:%d-%b-%Y}; 2 years earlier = {_ret2y_anchor:%d-%b-%Y} "
      f"(workbook starts {_wb_start:%d-%b-%Y})")
_ret2y_cache = ml.load_ret2y_cache(RET2Y_CACHE_PATH)
if _args.no_ret2y_fetch:
    print("  --no-ret2y-fetch: using RET2Y_cache.json as it stands.")
else:
    try:
        _fetch = _dhan_history_fetcher()
        if _fetch is not None:
            _st = ml.update_ret2y_cache(_ret2y_cache, stock_tickers, _fetch, _ret2y_anchor, _wb_start,
                                        today=TODAY, on_chunk=lambda c: ml.save_ret2y_cache(RET2Y_CACHE_PATH, c))
            if _st["todo"]:
                print(f"  2Y return backfill done: {_st['filled']} ok, {_st['no_data']} no data, "
                      f"{_st['failed']} failed of {_st['todo']}.")
            if _st["aborted"]:
                print("  2Y return: Dhan rate-limited the run; the rest will be fetched next time.")
    except Exception as e:
        print(f"  2Y return: backfill stopped ({e}); continuing with what is cached.")
ret2y_table = ml.compute_ret2y_table(prices_df, stock_tickers, _ret2y_cache, _ret2y_anchor)
ml.extend_ret2y_cache_from_workbook(prices_df, stock_tickers, _ret2y_cache, _last_priced)
try:
    ml.save_ret2y_cache(RET2Y_CACHE_PATH, _ret2y_cache)
except OSError as e:
    print(f"  2Y return: could not write {RET2Y_CACHE_PATH.name} ({e})")
print(f"  2Y return available for {int(ret2y_table['RET_2Y'].notna().sum())} of {len(ret2y_table)} tickers; "
      f"{int((ret2y_table['RET_2Y_NOTE'] != '').sum())} flagged as a possible split/bonus")
for c, (col_name, col_w) in enumerate(calcs_cols, 1):
    set_hdr(ws2.cell(row=2, column=c), col_name)
    ws2.column_dimensions[get_column_letter(c)].width = col_w
ws2.row_dimensions[2].height = 18

for i, (ticker, row) in enumerate(result.iterrows(), 3):
    bg         = ALT_FILL if i % 2 == 0 else fill("FFFFFF")
    rank_v     = int(row["RANK"]) if pd.notna(row["RANK"]) else None
    pct52h     = row["PCT_FROM_52H"]
    pct52h_ok  = pd.notna(pct52h) and pct52h >= -25
    pct52h_fnt = GREEN_FONT if pct52h_ok else MUTED_FONT
    pct52h_bg  = fill("E6F4EA") if pct52h_ok else fill("F0F0F0")
    reldd      = row.get("REL_52H_DD", np.nan)
    if pd.isna(reldd):
        reldd_fnt, reldd_bg = MUTED_FONT, fill("F0F0F0")
    elif reldd < REL_DD_BREACH_THRESHOLD:
        reldd_fnt, reldd_bg = RED_FONT, fill("FCE8E6")
    elif reldd >= 0:
        reldd_fnt, reldd_bg = GREEN_FONT, fill("E6F4EA")
    else:
        reldd_fnt, reldd_bg = TEXT_FONT, bg

    values = [
        (rank_v,             GOLD_FONT,  bg,        None),
        (ticker,             GOLD_FONT,  bg,        None),
        (row["S_12M"],       TEXT_FONT,  bg,        "0.000"),
        (row["S_9M"],        TEXT_FONT,  bg,        "0.000"),
        (row["S_6M"],        TEXT_FONT,  bg,        "0.000"),
        (row["S_3M"],        TEXT_FONT,  bg,        "0.000"),
        (row["Z_12M"],       TEXT_FONT,  bg,        "0.000"),
        (row["Z_9M"],        TEXT_FONT,  bg,        "0.000"),
        (row["Z_6M"],        TEXT_FONT,  bg,        "0.000"),
        (row["Z_3M"],        TEXT_FONT,  bg,        "0.000"),
        (row["COMPOSITE"],   CYAN_FONT,  bg,        "0.000"),
        (row["SHARPE_3"],    TEXT_FONT,  bg,        "0.000"),
        (row["RS_12M"],      MUTED_FONT, bg,        "0.000"),
        (row["RS_9M"],       MUTED_FONT, bg,        "0.000"),
        (row["RS_6M"],       MUTED_FONT, bg,        "0.000"),
        (row["RS_3M"],       MUTED_FONT, bg,        "0.000"),
        (row["RZ_12M"],      MUTED_FONT, bg,        "0.000"),
        (row["RZ_9M"],       MUTED_FONT, bg,        "0.000"),
        (row["RZ_6M"],       MUTED_FONT, bg,        "0.000"),
        (row["RZ_3M"],       MUTED_FONT, bg,        "0.000"),
        (row["RES_MOM"],     CYAN_FONT,  bg,        "0.000"),
        (row["3M%"],         TEXT_FONT,  bg,        "0.0"),
        (row["12M%"],        TEXT_FONT,  bg,        "0.0"),
        (pct52h,             pct52h_fnt, pct52h_bg, "0.0"),
        (reldd,              reldd_fnt,  reldd_bg,  "0.0"),
        (row.get("BETA", np.nan), MUTED_FONT, bg, "0.00"),
        (clenow_scores.get(ticker, np.nan), CYAN_FONT, bg, "0.0"),
        (ath_table["ATH"].get(ticker, np.nan),          MUTED_FONT, bg, "0.00"),
        (ath_table["ATH_DATE"].get(ticker),             MUTED_FONT, bg, None),
        (ath_table["PCT_FROM_ATH"].get(ticker, np.nan), TEXT_FONT,  bg, "0.0"),
        (ret2y_table["RET_2Y"].get(ticker, np.nan),     TEXT_FONT,  bg, "0.0"),
        (ret2y_table["RET_2Y_NOTE"].get(ticker, "") or None, MUTED_FONT, bg, None),
    ]
    for c, (val, fnt, bg_c, nfmt) in enumerate(values, 1):
        v = None if (isinstance(val, float) and np.isnan(val)) else val
        set_cell(ws2.cell(row=i, column=c), v, fnt, bg_c, nfmt,
                 align="left" if c == 2 else "right")
    ws2.row_dimensions[i].height = 15

wb_out.save(OUTPUT_FILE)
print(f"  +  Saved -> {OUTPUT_FILE}")
print(f"     Sheet 'TOP20' : top {dynamic_n} stocks with status (NEW BUY / HOLD / EXIT)")
print(f"     Sheet 'EXITS' : {len(all_exits)} exit action(s) this rebalance")
print(f"     Sheet 'CALCS' : all {len(stock_tickers)} stocks, full calculations")
