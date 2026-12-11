"""
momentum_lib.py
===============
Reusable computation library for momentum scoring of NSE stocks.

Functions
---------
load_prices(filepath)
    Load price data from the DATA sheet of an n500-format xlsx file.
    Returns (prices_df, nifty_series, stock_tickers, dates)

compute_sharpe(prices_df, stock_tickers, windows, rfr_daily, trading_days)
    Compute per-window Sharpe ratios and cross-sectional Z-scores.
    Returns (sharpe_df, z_df)
    z_df contains Z_<label> columns plus COMPOSITE, SHARPE_ALL, SHARPE_3.

compute_adjusted_sharpe(prices_df, stock_tickers, windows, rfr_daily, trading_days)
    [DORMANT — not used in live ranking. Activate by swapping into Sharpe.py]
    Compute Pezier-White Adjusted Sharpe per window and cross-sectional Z-scores.
    Rewards positive skewness; penalises excess kurtosis (fat-tail risk).
    Formula: Adj_S = S * [1 + (Skew/6)*S - (ExcessKurt/24)*S^2]
    Returns (adj_sharpe_df, z_df) — same shape as compute_sharpe output.
    Backtest result: CAGR ~42.2% / MDD ~-20.2% vs baseline 38.3% / -16.3%.

compute_clenow(prices_df, stock_tickers, windows, trading_days)
    Compute per-window Clenow scores (AnnSlope × R²) and Z-scores.
    Returns (slope_df, r2_df, raw_df, cz_df)
    cz_df contains CZ_<label> columns plus CLENOW_Z.

compute_residual_momentum(prices_df, stock_tickers, nifty_series, windows, trading_days, rfr_daily)
    Compute per-window residual Information Ratio (date-aligned excess-return
    OLS vs NIFTY500: alpha / residual volatility) and Z-scores.
    Returns (resmom_df, rs_z_df)
    rs_z_df contains RZ_<label> columns plus RES_MOM.

compute_returns(prices_df, stock_tickers)
    Compute 1M / 3M / 12M price returns for each stock.
    Returns ret_df with columns 1M%, 3M%, 12M%.

compute_pct_from_52h(prices_df, stock_tickers)
    Compute % distance from 52-week high for each stock.
    Returns a Series (negative = below high).

compute_market_regime(nifty_series)
    EMA-based market regime check on NIFTY500.
    Returns label: str.
    Two states:
      BUY     — price > EMA50
      NOT BUY — price <= EMA50

normalise_composite(v)
    Non-linear normalisation: v>1 → v+1, v<0 → 1/(1-v), else unchanged.

load_volume(filepath)
    Load the VOLUME sheet from the xlsx file (same format as DATA).
    Returns volume_df (index=ticker, columns=dates) or None if sheet absent.

compute_turnover(prices_df, volume_df, stock_tickers, windows)
    Compute median daily turnover (price × volume) per stock per window.
    Returns turnover_df with TURNOVER_12M, TURNOVER_6M columns (in ₹ Cr).
"""

import datetime
import json
import warnings

import numpy as np
import pandas as pd
import openpyxl
from pathlib import Path
from scipy import stats

warnings.filterwarnings("ignore")


# ── SHARED CONFIGURATION ─────────────────────────────────────────────────────

CONFIG_FILENAME = "dashboard_config.json"

# Regime-score band (see compute_regime_score). Both limits are configurable and saved in
# dashboard_config.json; these are the defaults and the fallback for a missing/invalid value.
DEFAULT_NEW_ENTRY_THRESHOLD = 0.40   # LOWER limit: regime score below this -> no new buys
DEFAULT_DYN_N_FULL_SCORE    = 0.75   # UPPER limit: score at which dynamic_n saturates at max_n
# Smallest filtered population the regime score will be computed on when regime_on_filtered_universe
# is set; below this the whole universe is used instead (a handful of stocks makes breadth meaningless).
MIN_REGIME_UNIVERSE         = 50

CONFIG_DEFAULTS = {
    "file":                    "N750_updated.xlsx",
    "capital":                 1_500_000,
    "min_n":                   5,     # minimum holdings at lowest regime score
    "max_n":                   25,    # maximum holdings at highest regime score
    "min_turnover":            1.0,
    "min_cmp":                 10.0,  # min current market price (Rs); 0 disables
    "min_market_cap":          500.0, # min market cap (Rs Cr, from STOCKDB.csv); 0 disables
    "eq_series_filter":        True,
    "circuit_filter_enabled":  True,
    "circuit_threshold":       20,
    "rel_dd_breach_threshold": -20,
    "hold_rank_buffer":        50,    # exit rank threshold (rank > this, after the hold lock)
    "regime_entry_threshold":  DEFAULT_NEW_ENTRY_THRESHOLD,  # regime score below this -> no new buys
    "regime_full_score":       DEFAULT_DYN_N_FULL_SCORE,     # regime score at which target N reaches max_n
    # False: regime score measures the whole universe. True: it measures only the stocks that pass
    # the MDTV, min-CMP and min-market-cap filters (ranking / entries / exits are unaffected).
    "regime_on_filtered_universe": False,
}
# Max Position Weight (%) / Max Position Size (INR) are derived from
# capital / max_n (see Sharpe.py, sharpe_dashboard.py) — not stored here,
# since they're a calculation, not an independent setting.


def load_config(config_dir: str = None) -> dict:
    """
    Load persistent configuration from dashboard_config.json.
    Returns CONFIG_DEFAULTS merged with any saved overrides.

    Parameters
    ----------
    config_dir : str or Path, optional
        Directory containing dashboard_config.json.
        Defaults to the directory containing momentum_lib.py.
    """
    if config_dir is None:
        config_dir = Path(__file__).resolve().parent
    config_path = Path(config_dir) / CONFIG_FILENAME
    cfg = dict(CONFIG_DEFAULTS)
    if config_path.exists():
        try:
            with open(config_path, "r") as f:
                saved = json.load(f)
            cfg.update(saved)
        except Exception:
            pass  # fall back to defaults on any read error
    return cfg


def save_config(config: dict, config_dir: str = None) -> Path:
    """
    Save configuration to dashboard_config.json.
    Only saves keys that exist in CONFIG_DEFAULTS (ignores unknown keys).

    Returns the path to the saved file.
    """
    if config_dir is None:
        config_dir = Path(__file__).resolve().parent
    config_path = Path(config_dir) / CONFIG_FILENAME
    # Only persist known keys
    to_save = {k: config[k] for k in CONFIG_DEFAULTS if k in config}
    with open(config_path, "w") as f:
        json.dump(to_save, f, indent=2)
    return config_path


def regime_band(cfg: dict = None) -> tuple:
    """
    (entry_threshold, full_score) — the lower and upper limits of the regime-score band — from a
    config dict (e.g. load_config() or the dashboard's session values).

      entry_threshold : regime score below this blocks new buys (existing positions still exit
                        normally).
      full_score      : regime score at which the target number of holdings reaches max_n; the
                        target scales linearly from min_n at score 0 up to max_n at this score.

    Missing, non-numeric or inconsistent values (outside 0..1, full_score <= 0, or
    entry_threshold > full_score) fall back to the defaults, so a hand-edited config can never
    produce a nonsensical band.
    """
    cfg = cfg or {}
    try:
        entry = float(cfg.get("regime_entry_threshold", DEFAULT_NEW_ENTRY_THRESHOLD))
        full = float(cfg.get("regime_full_score", DEFAULT_DYN_N_FULL_SCORE))
    except (TypeError, ValueError):
        return DEFAULT_NEW_ENTRY_THRESHOLD, DEFAULT_DYN_N_FULL_SCORE
    if not (0.0 <= entry <= 1.0 and 0.0 < full <= 1.0 and entry <= full):
        return DEFAULT_NEW_ENTRY_THRESHOLD, DEFAULT_DYN_N_FULL_SCORE
    return entry, full

# ── DATA LOADING ──────────────────────────────────────────────────────────────

def _infer_dates_for_columns(date_indices: list[int]) -> list:
    """
    Reconstruct trading dates when openpyxl cannot read cached header values.

    Replicates the sheet formula:
      SEQUENCE(365,1, WORKDAY(TODAY()-365)) filtered to Mon-Fri weekdays

    The array formula always starts at col B (0-based index 1).
    date_indices are the 0-based column indices where price data was found,
    so date_indices[k] - 1 gives the offset into the formula's date sequence.
    """
    today = datetime.date.today()
    start = today - datetime.timedelta(days=365)
    while start.weekday() >= 5:        # advance to first weekday (WORKDAY)
        start += datetime.timedelta(days=1)

    # Build the full 365-date sequence the formula produces
    formula_dates: list[datetime.date] = []
    d = start
    while len(formula_dates) < 365:
        if d.weekday() < 5:
            formula_dates.append(d)
        d += datetime.timedelta(days=1)

    # Map each price column index to its formula date
    # formula is at col index 1 (col B), so col index i -> formula_dates[i - 1]
    result = []
    for i in date_indices:
        offset = i - 1   # col B = index 1 = formula_dates[0]
        if 0 <= offset < len(formula_dates):
            result.append(formula_dates[offset])
        else:
            # Column is beyond formula range — extend forward
            extra = offset - len(formula_dates) + 1
            last = formula_dates[-1]
            ext = []
            while len(ext) < extra:
                last += datetime.timedelta(days=1)
                if last.weekday() < 5:
                    ext.append(last)
            formula_dates.extend(ext)
            result.append(formula_dates[offset])
    return result


class PriceDataError(ValueError):
    """The price workbook loaded but is unusable (e.g. an empty benchmark row from a failed
    refresh). Raised instead of letting the pipeline quietly compute on missing data."""


def _check_benchmark_present(prices_df: pd.DataFrame, nifty_series: pd.Series, filepath: str) -> None:
    """A failed price refresh can leave the NIFTY500 row empty. Everything benchmark-based
    then degrades silently: regime score -> neutral 0.5, Res_mom -> 0, Beta / Rel_52H_DD ->
    blank, benchmark return -> 0. Fail loudly instead.

    The benchmark must have a close on the latest column that is actually populated, i.e.
    the last one where more than half of the stocks have a price (a holiday column is empty
    for everyone and a just-appended column may be only partly filled, so those are skipped)."""
    if not nifty_series.notna().any():
        raise PriceDataError(
            f"NIFTY500 benchmark row in {Path(filepath).name} has no prices at all -- the last "
            f"price refresh looks incomplete. Re-run the price update and try again.")
    coverage = prices_df.notna().mean(axis=0)
    live = [c for c, frac in coverage.items() if frac > 0.5]
    if live and pd.isna(nifty_series.get(live[-1])):
        raise PriceDataError(
            f"NIFTY500 benchmark has no price for {live[-1]}, the latest date with stock prices "
            f"in {Path(filepath).name} -- the last price refresh looks incomplete. "
            f"Re-run the price update and try again.")


def load_prices(filepath: str):
    """
    Load the DATA sheet from an n500-format xlsx file.

    The date header row is driven by a dynamic Excel array formula whose
    cached values are wiped whenever openpyxl saves the file.  This function
    first tries to read dates from the header; if none are found it infers
    them by replicating the formula logic anchored to today's date.

    Returns
    -------
    prices_df     : DataFrame  (index=ticker, columns=dates) — stocks only
    nifty_series  : Series     — NIFTY500 daily closes
    stock_tickers : list[str]  — all tickers except NIFTY500
    dates         : list       — date objects for each price column
    """
    wb       = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
    ws       = wb["DATA"]
    all_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    header = all_rows[0]

    # ── Try to read dates directly from the header row ────────────────────────
    date_indices = [i for i, h in enumerate(header)
                    if isinstance(h, (datetime.datetime, datetime.date))]

    if date_indices:
        dates = [h.date() if isinstance(h, datetime.datetime) else h
                 for h in (header[i] for i in date_indices)]
    else:
        # ── Fallback: infer from where numeric price data sits ────────────────
        print("  Note: date headers not cached in file — inferring dates from "
              "price column positions and today's date.")
        candidate: set[int] = set()
        for row in all_rows[1: min(11, len(all_rows))]:
            for i, v in enumerate(row):
                if i == 0:
                    continue
                try:
                    if v is not None and float(v) > 0:
                        candidate.add(i)
                except (TypeError, ValueError):
                    pass
        if not candidate:
            raise ValueError(
                "load_prices: no date columns found in header and no numeric "
                "price data detected. Ensure the file was populated by "
                "update_stock_price.py before running Sharpe.py."
            )
        date_indices = sorted(candidate)
        dates        = _infer_dates_for_columns(date_indices)
        print(f"  Inferred {len(dates)} trading dates: "
              f"{dates[0].strftime('%d-%b-%Y')} -> {dates[-1].strftime('%d-%b-%Y')}")

    tickers, price_matrix = [], []
    for row in all_rows[1:]:
        if row[0] is None:
            continue
        px = []
        for i in date_indices:
            v = row[i] if i < len(row) else None
            try:
                px.append(float(v) if v and float(v) > 0 else np.nan)
            except Exception:
                px.append(np.nan)
        ticker_name = str(row[0]).strip()
        if ticker_name.upper() == "NIFTY 500":
            ticker_name = "NIFTY500"
        tickers.append(ticker_name)
        price_matrix.append(px)

    prices_df = pd.DataFrame(price_matrix, index=tickers, columns=dates)
    n_dupes   = prices_df.index.duplicated(keep="first").sum()
    if n_dupes:
        print(f"  Warning: {n_dupes} duplicate ticker row(s) found — keeping first occurrence only.")
    prices_df     = prices_df[~prices_df.index.duplicated(keep="first")]
    if "NIFTY500" not in prices_df.index:
        raise PriceDataError(f"No NIFTY500 benchmark row in {Path(filepath).name}.")
    nifty_series  = prices_df.loc["NIFTY500"].copy()
    stock_tickers = [t for t in prices_df.index if t != "NIFTY500"]
    prices_df     = prices_df.loc[stock_tickers]
    _check_benchmark_present(prices_df, nifty_series, filepath)

    return prices_df, nifty_series, stock_tickers, dates


# ── VOLUME LOADING ────────────────────────────────────────────────────────────

def load_volume(filepath: str):
    """
    Load the VOLUME sheet from the xlsx file.

    Same layout as DATA: tickers in col A, daily traded volume across date
    columns.  Returns a DataFrame (index=ticker, columns=dates) or None if
    the VOLUME sheet does not exist (backward-compatible with older files).
    """
    wb = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
    if "VOLUME" not in wb.sheetnames:
        wb.close()
        return None

    ws = wb["VOLUME"]
    all_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    if not all_rows:
        return None

    header = all_rows[0]

    # Identify date columns from the header
    date_indices = [i for i, h in enumerate(header)
                    if isinstance(h, (datetime.datetime, datetime.date))]

    if not date_indices:
        # Fallback: use same column positions as DATA sheet would
        candidate: set[int] = set()
        for row in all_rows[1: min(11, len(all_rows))]:
            for i, v in enumerate(row):
                if i == 0:
                    continue
                try:
                    if v is not None and float(v) > 0:
                        candidate.add(i)
                except (TypeError, ValueError):
                    pass
        if not candidate:
            return None
        date_indices = sorted(candidate)
        # Mirror DATA fallback so price and volume columns align by date.
        dates = _infer_dates_for_columns(date_indices)
    else:
        dates = [h.date() if isinstance(h, datetime.datetime) else h
                 for h in (header[i] for i in date_indices)]

    tickers, vol_matrix = [], []
    for row in all_rows[1:]:
        if row[0] is None:
            continue
        vols = []
        for i in date_indices:
            v = row[i] if i < len(row) else None
            try:
                vols.append(float(v) if v is not None and float(v) >= 0 else np.nan)
            except Exception:
                vols.append(np.nan)
        ticker_name = str(row[0]).strip()
        if ticker_name.upper() == "NIFTY 500":
            ticker_name = "NIFTY500"
        tickers.append(ticker_name)
        vol_matrix.append(vols)

    volume_df = pd.DataFrame(vol_matrix, index=tickers, columns=dates)
    volume_df = volume_df[~volume_df.index.duplicated(keep="first")]
    # Exclude NIFTY500 — no meaningful volume for the index
    volume_df = volume_df.loc[[t for t in volume_df.index if t != "NIFTY500"]]

    return volume_df


# ── TURNOVER ──────────────────────────────────────────────────────────────────

def compute_turnover(prices_df, volume_df, stock_tickers,
                     windows={"12M": 252, "6M": 126}):
    """
    Compute median daily turnover (LTP × volume) per stock per window.

    Parameters
    ----------
    prices_df    : DataFrame  (index=ticker, columns=dates)
    volume_df    : DataFrame  (index=ticker, columns=dates)
    stock_tickers: list[str]
    windows      : dict  e.g. {"12M": 252, "6M": 126}

    Returns
    -------
    turnover_df : DataFrame with columns TURNOVER_12M, TURNOVER_6M
                  Values are median daily turnover in ₹ Crores (÷ 1e7)
    """
    results = {}
    for ticker in stock_tickers:
        if ticker not in prices_df.index or ticker not in volume_df.index:
            results[ticker] = {f"TURNOVER_{k}": np.nan for k in windows}
            continue

        px  = prices_df.loc[ticker].dropna()
        vol = volume_df.loc[ticker].dropna()

        # Align on common date columns
        common = px.index.intersection(vol.index)
        if len(common) < 20:
            results[ticker] = {f"TURNOVER_{k}": np.nan for k in windows}
            continue

        daily_turnover = px[common] * vol[common]  # ₹ value traded per day

        row = {}
        for label, w in windows.items():
            tail = daily_turnover.iloc[-w:] if len(daily_turnover) >= w else daily_turnover
            if len(tail) >= 10:
                row[f"TURNOVER_{label}"] = float(tail.median()) / 1e7  # ₹ Cr
            else:
                row[f"TURNOVER_{label}"] = np.nan
        results[ticker] = row

    return pd.DataFrame(results).T


# ── SHARPE ────────────────────────────────────────────────────────────────────

def _sharpe_ratio(series: pd.Series, window: int,
                  rfr_daily: float, trading_days: int) -> float:
    """Annualised Sharpe for a single stock over `window` trading days."""
    px = series.dropna()
    if len(px) < window * 0.90:
        return np.nan
    px_w     = px if len(px) < window + 1 else px.iloc[-(window + 1):]
    log_rets = np.diff(np.log(px_w.values))
    excess   = log_rets - rfr_daily
    sd       = excess.std(ddof=1)
    if sd < 1e-12:
        return np.nan
    return (excess.mean() / sd) * np.sqrt(trading_days)


def _cross_section_z(series: pd.Series) -> pd.Series:
    """Z-score a series cross-sectionally (mean=0, std=1)."""
    mu, sd = series.mean(), series.std(ddof=1)
    return (series - mu) / sd if sd > 0 else series * 0.0


def _adjusted_sharpe_ratio(series: pd.Series, window: int,
                           rfr_daily: float, trading_days: int) -> float:
    """
    Pezier-White Adjusted Sharpe Ratio (DORMANT — not used in live ranking).

    Extends the raw annualised Sharpe with two higher-order moment corrections:
      • Positive skewness  → upside asymmetry bonus  (boosts score)
      • Excess kurtosis    → fat-tail penalty         (reduces score)

    Formula
    -------
    Adj_S = S * [1 + (Skew / 6) * S  -  (ExcessKurt / 24) * S^2]

    where S          = raw annualised Sharpe ratio
          Skew       = Fisher skewness of excess daily log-returns
          ExcessKurt = Fisher kurtosis (already kurt - 3) of excess returns

    Backtest evidence (Apr 2020 – Apr 2026, 500 stocks)
    ----------------------------------------------------
    Raw Sharpe baseline  →  CAGR 38.3%  /  MDD -16.3%
    Adjusted Sharpe      →  CAGR 42.2%  /  MDD -20.2%
    Trade-off: +3.9 pp CAGR gained, -3.9 pp extra drawdown risk.
    """
    px = series.dropna()
    if len(px) < window * 0.90:
        return np.nan
    px_w     = px if len(px) < window + 1 else px.iloc[-(window + 1):]
    log_rets = np.diff(np.log(px_w.values))
    excess   = log_rets - rfr_daily
    sd       = excess.std(ddof=1)
    if sd < 1e-12:
        return np.nan

    raw_sharpe   = (excess.mean() / sd) * np.sqrt(trading_days)
    skewness     = stats.skew(excess)
    excess_kurt  = stats.kurtosis(excess, fisher=True)  # excess kurtosis (kurt - 3)

    adjustment   = (
        1
        + (skewness / 6) * raw_sharpe
        - (excess_kurt / 24) * raw_sharpe ** 2
    )
    return raw_sharpe * adjustment


def compute_sharpe(prices_df: pd.DataFrame,
                   stock_tickers: list,
                   windows: dict,
                   rfr_daily: float,
                   trading_days: int = 252):
    """
    Compute Sharpe ratios and cross-sectional Z-scores for all windows.

    Parameters
    ----------
    windows : dict  e.g. {"12M":252, "9M":189, "6M":126, "3M":63, "1M":21}
              The COMPOSITE (SHARPE_ALL) uses all windows except "1M" if present.
              Short-term for MOM_ACCEL = mean(Z_1M, Z_3M, Z_6M) if 1M present,
              else mean(Z_3M, Z_6M).
              Long-term = mean(Z_9M, Z_12M).

    Returns
    -------
    sharpe_df : DataFrame  raw Sharpe per window, cols = window labels
    z_df      : DataFrame  Z_<label> per window + COMPOSITE / SHARPE_ALL /
                           SHARPE_ST / SHARPE_LT / SHARPE_3 / MOM_ACCEL
    """
    print("Computing Sharpe ratios ...")
    sharpe_data = {}
    for label, window in windows.items():
        col = [_sharpe_ratio(prices_df.loc[t], window, rfr_daily, trading_days)
               for t in stock_tickers]
        valid = sum(1 for v in col if not np.isnan(v))
        sharpe_data[label] = col
        print(f"  {label} ({window}d): {valid}/{len(stock_tickers)} valid")

    sharpe_df = pd.DataFrame(sharpe_data, index=stock_tickers)

    print("\nZ-scoring Sharpe cross-sectionally ...")
    z_df = pd.DataFrame(index=stock_tickers)
    for label in windows:
        z_df[f"Z_{label}"] = _cross_section_z(sharpe_df[label])

    # Stocks with insufficient data for a window get Z = 0 (universe average)
    # so they can still receive a composite score rather than being dropped.
    z_label_cols = [f"Z_{l}" for l in windows]
    missing_mask = z_df[z_label_cols].isna()
    n_affected   = missing_mask.any(axis=1).sum()
    if n_affected > 0:
        affected = (missing_mask.sum(axis=1)[missing_mask.any(axis=1)]
                    .rename("missing_windows"))
        print(f"  Note: {n_affected} stock(s) have partial window coverage; "
              f"missing Z-scores set to 0 (universe mean):")
        for ticker, count in affected.items():
            missing_lbls = [l for l in windows
                            if pd.isna(z_df.loc[ticker, f"Z_{l}"])]
            print(f"    {ticker:<16}  missing: {', '.join(missing_lbls)}")
    z_df[z_label_cols] = z_df[z_label_cols].fillna(0.0)

    # COMPOSITE / SHARPE_ALL: 4 core windows (exclude 1M if present)
    core_labels = [l for l in windows if l != "1M"]
    z_cols             = [f"Z_{l}" for l in core_labels]
    z_df["COMPOSITE"]  = z_df[z_cols].mean(axis=1)

    z_df["SHARPE_3"]  = z_df[["Z_12M", "Z_6M", "Z_3M"]].mean(axis=1)

    return sharpe_df, z_df


def compute_adjusted_sharpe(prices_df: pd.DataFrame,
                             stock_tickers: list,
                             windows: dict,
                             rfr_daily: float,
                             trading_days: int = 252):
    """
    [DORMANT — not wired into live ranking]

    Compute Pezier-White Adjusted Sharpe ratios and cross-sectional Z-scores.

    Identical call signature and return shape to compute_sharpe(), making it
    a drop-in replacement.  To activate in Sharpe.py, replace:

        sharpe_df, z_df = ml.compute_sharpe(...)

    with:

        sharpe_df, z_df = ml.compute_adjusted_sharpe(...)

    Parameters
    ----------
    Same as compute_sharpe().

    Returns
    -------
    adj_sharpe_df : DataFrame  raw Adjusted Sharpe per window (cols = window labels)
    z_df          : DataFrame  Z_<label> per window + COMPOSITE / SHARPE_3

    Backtest evidence (Apr 2020 – Apr 2026, N500 universe)
    -------------------------------------------------------
    Raw Sharpe baseline  →  CAGR 38.3%  /  MDD -16.3%
    Adjusted Sharpe      →  CAGR 42.2%  /  MDD -20.2%
    Trade-off: +3.9 pp CAGR at the cost of -3.9 pp extra max drawdown.
    """
    print("Computing Adjusted Sharpe ratios (Skew + Kurtosis) ...")
    adj_data = {}
    for label, window in windows.items():
        col = [_adjusted_sharpe_ratio(prices_df.loc[t], window, rfr_daily, trading_days)
               for t in stock_tickers]
        valid = sum(1 for v in col if not np.isnan(v))
        adj_data[label] = col
        print(f"  {label} ({window}d): {valid}/{len(stock_tickers)} valid")

    adj_sharpe_df = pd.DataFrame(adj_data, index=stock_tickers)

    print("\nZ-scoring Adjusted Sharpe cross-sectionally ...")
    z_df = pd.DataFrame(index=stock_tickers)
    for label in windows:
        z_df[f"Z_{label}"] = _cross_section_z(adj_sharpe_df[label])

    z_label_cols = [f"Z_{l}" for l in windows]
    z_df[z_label_cols] = z_df[z_label_cols].fillna(0.0)

    core_labels        = [l for l in windows if l != "1M"]
    z_cols             = [f"Z_{l}" for l in core_labels]
    z_df["COMPOSITE"]  = z_df[z_cols].mean(axis=1)

    if all(k in windows for k in ["12M", "6M", "3M"]):
        z_df["SHARPE_3"] = z_df[["Z_12M", "Z_6M", "Z_3M"]].mean(axis=1)

    return adj_sharpe_df, z_df


# ── CLENOW ────────────────────────────────────────────────────────────────────

def _clenow_window(series: pd.Series, window: int,
                   trading_days: int) -> tuple:
    """Fit log(price) = a + b*t for last `window` days. Returns (slope, r2, slope*r2)."""
    px = series.dropna()
    if len(px) < window * 0.90:
        return np.nan, np.nan, np.nan
    n         = min(len(px), window)
    px_w      = px.iloc[-n:].values
    x         = np.arange(n)
    y         = np.log(px_w)
    slope, _, r, _, _ = stats.linregress(x, y)
    r2        = r ** 2
    ann_slope = slope * trading_days
    return ann_slope, r2, ann_slope * r2


def compute_clenow(prices_df: pd.DataFrame,
                   stock_tickers: list,
                   windows: dict,
                   trading_days: int = 252):
    """
    Compute multi-window Clenow scores and cross-sectional Z-scores.

    Returns
    -------
    slope_df : DataFrame  CL_<label>  annualised slope per window
    r2_df    : DataFrame  CR_<label>  R² per window
    raw_df   : DataFrame  CS_<label>  raw Clenow (slope × R²) per window
    cz_df    : DataFrame  CZ_<label>  Z-scored Clenow + CLENOW_Z composite
    """
    print("\nComputing multi-window Clenow scores ...")
    slope_data, r2_data, raw_data = {}, {}, {}

    for label, window in windows.items():
        slopes, r2s, raws = [], [], []
        for t in stock_tickers:
            sl, r2, raw = _clenow_window(prices_df.loc[t], window, trading_days)
            slopes.append(sl); r2s.append(r2); raws.append(raw)
        slope_data[f"CL_{label}"] = slopes
        r2_data[f"CR_{label}"]    = r2s
        raw_data[f"CS_{label}"]   = raws
        valid = sum(1 for v in raws if not np.isnan(v))
        print(f"  {label} ({window}d): {valid}/{len(stock_tickers)} valid")

    slope_df = pd.DataFrame(slope_data, index=stock_tickers)
    r2_df    = pd.DataFrame(r2_data,    index=stock_tickers)
    raw_df   = pd.DataFrame(raw_data,   index=stock_tickers)

    cz_df = pd.DataFrame(index=stock_tickers)
    for label in windows:
        cz_df[f"CZ_{label}"] = _cross_section_z(raw_df[f"CS_{label}"])

    cz_cols           = [f"CZ_{l}" for l in windows]
    cz_df["CLENOW_Z"] = cz_df[cz_cols].mean(axis=1)

    return slope_df, r2_df, raw_df, cz_df


# ── CLENOW BOOK SCORE ─────────────────────────────────────────────────────────
# Single-window score from the book's "Stocks on the Move" system. Ported from
# the standalone Clenow Score tool's clenow_score()/analyse_ticker() so the
# rankings workbook needs no dependency on that tool. Distinct from the
# multi-window compute_clenow() above (252-day basis, Z-scored).

CLENOW_BOOK_WINDOW       = 90    # trading days in the regression
CLENOW_BOOK_TRADING_DAYS = 250   # book's annualisation constant (not 252)


def _clenow_book_score(prices: np.ndarray) -> float:
    """Annualised exp-regression slope (%) x R² over the given price window."""
    if len(prices) < 2 or np.any(prices <= 0):
        return np.nan
    slope, _, r, _, _ = stats.linregress(np.arange(len(prices)), np.log(prices))
    return (np.exp(slope * CLENOW_BOOK_TRADING_DAYS) - 1) * 100 * r ** 2


def compute_clenow_book_scores(prices_df: pd.DataFrame,
                               stock_tickers: list) -> pd.Series:
    """
    Clenow book score per ticker: last CLENOW_BOOK_WINDOW valid closes
    (non-positive closes dropped, as in the tool). NaN when fewer than
    CLENOW_BOOK_WINDOW valid closes exist.
    """
    out = {}
    for t in stock_tickers:
        px = prices_df.loc[t].dropna().astype(float)
        px = px[px > 0]
        out[t] = (_clenow_book_score(px.iloc[-CLENOW_BOOK_WINDOW:].values)
                  if len(px) >= CLENOW_BOOK_WINDOW else np.nan)
    return pd.Series(out, name="CLENOW_SCORE")


_CLENOW_XLSX_CACHE: dict = {}


def load_clenow_scores_from_workbook(path):
    """
    CLENOW_SCORE per ticker, read from the CALCS sheet of Sharpe.py's
    `<UNIVERSE>_rankings.xlsx` (title row 1, header row 2).

    Returns (Series indexed by ticker, workbook modified-time as a datetime), or
    (None, None) when the file, the sheet or the column is missing/unreadable (e.g.
    a workbook from before the column existed, or one Excel has locked). The values
    are as of the last Sharpe.py run, not live. Cached per (path, mtime).
    """
    import datetime as _dt
    import os as _os
    try:
        mtime = _os.path.getmtime(path)
    except OSError:
        return None, None
    key = str(path)
    cached = _CLENOW_XLSX_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1], cached[2]
    try:
        df = pd.read_excel(path, sheet_name="CALCS", header=1,
                           usecols=["TICKER", "CLENOW_SCORE"])
    except Exception:
        return None, None
    df = df.dropna(subset=["TICKER"]).drop_duplicates("TICKER", keep="last")
    series = pd.to_numeric(df.set_index("TICKER")["CLENOW_SCORE"], errors="coerce")
    series.name = "CLENOW_SCORE"
    stamp = _dt.datetime.fromtimestamp(mtime)
    _CLENOW_XLSX_CACHE[key] = (mtime, series, stamp)
    return series, stamp


# ── ALL-TIME HIGH (closing basis) ─────────────────────────────────────────────
# The rankings workbook only holds ~1-2 years of closes, so the true all-time high needs the
# full price history. Sharpe.py backfills it once per ticker (from Dhan) into ATH_cache.json and
# afterwards only tops it up from the workbook's own closes. Closes are used as supplied by the
# data provider (not adjusted for splits/bonuses), by the user's choice.

ATH_CACHE_FILENAME = "ATH_cache.json"
ATH_HISTORY_START = "1990-01-01"   # earliest date requested when backfilling a ticker
ATH_RETRY_DAYS = 7                 # a ticker that returned nothing is not retried for this long
ATH_CHUNK = 200                    # tickers per fetch batch (the cache is saved after each)


def load_ath_cache(path) -> dict:
    """{TICKER: {"ath": float, "date": "YYYY-MM-DD", "full": True} | {"tried": "YYYY-MM-DD"}}.
    {} when the file is absent or unreadable."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def save_ath_cache(path, cache: dict) -> None:
    """Atomic write (temp file + replace) so an interrupted run never leaves a half-written cache."""
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def ath_from_closes(closes):
    """(highest positive close, its date) from a date-indexed series, or None if it has none."""
    s = pd.to_numeric(pd.Series(closes), errors="coerce").dropna()
    s = s[s > 0]
    if s.empty:
        return None
    return float(s.max()), pd.Timestamp(s.idxmax()).date()


def update_ath_cache(cache: dict, tickers, fetch_history, today=None, chunk: int = ATH_CHUNK,
                     on_chunk=None, log=print) -> dict:
    """
    Backfill the full-history ATH for every ticker that does not have one yet (mutates `cache`).

    fetch_history(symbols) -> (data {symbol: close Series indexed by date},
                               unmatched [symbol], failed {symbol: message})
    A ticker the provider returns nothing for is stamped {"tried": today} and left alone for
    ATH_RETRY_DAYS; one whose call failed is simply retried on the next run. A "skipped..." failure
    means the provider's rate-limit circuit breaker tripped: stop and keep what was fetched.
    `on_chunk(cache)` runs after each batch (used to save progress).
    Returns {"todo", "filled", "no_data", "failed", "aborted"}.
    """
    today = today or datetime.date.today()
    todo = []
    for t in tickers:
        e = cache.get(t) or {}
        if e.get("full"):
            continue
        if e.get("tried"):
            try:
                if (today - datetime.date.fromisoformat(e["tried"])).days < ATH_RETRY_DAYS:
                    continue
            except ValueError:
                pass
        todo.append(t)

    stats = {"todo": len(todo), "filled": 0, "no_data": 0, "failed": 0, "aborted": False}
    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        data, unmatched, failed = fetch_history(part)
        for t, series in data.items():
            hit = ath_from_closes(series)
            if hit:
                cache[t] = {"ath": round(hit[0], 4), "date": hit[1].isoformat(), "full": True}
                stats["filled"] += 1
            else:
                cache[t] = {"tried": today.isoformat()}
                stats["no_data"] += 1
        for t in unmatched:
            cache[t] = {"tried": today.isoformat()}
            stats["no_data"] += 1
        stats["failed"] += len(failed)
        if on_chunk:
            on_chunk(cache)
        log(f"  ATH backfill: {min(i + chunk, len(todo))}/{len(todo)} tickers "
            f"({stats['filled']} ok, {stats['no_data']} no data, {stats['failed']} failed)")
        if any(str(m).startswith("skipped") for m in failed.values()):
            stats["aborted"] = True
            break
    return stats


def compute_ath_table(prices_df: pd.DataFrame, tickers, cache: dict) -> pd.DataFrame:
    """
    ATH / ATH_DATE / PCT_FROM_ATH per ticker: the cached full-history ATH, raised to the
    workbook's own highest close if that is higher (a new high since the backfill; the cache entry
    is updated in place so the high survives the workbook's rolling window).
    PCT_FROM_ATH = (last close / ATH - 1) * 100, so it is <= 0 and exactly 0 at a new high.
    Tickers without a backfilled ATH are left blank rather than showing a partial-window high.
    """
    rows = {}
    for t in tickers:
        px = pd.to_numeric(prices_df.loc[t], errors="coerce").dropna()
        px = px[px > 0]
        last = float(px.iloc[-1]) if len(px) else np.nan
        ath, ath_date = np.nan, None
        e = cache.get(t) or {}
        if e.get("full"):
            ath, ath_date = float(e["ath"]), e["date"]
            hit = ath_from_closes(px)
            if hit and hit[0] > ath:
                ath, ath_date = hit[0], hit[1].isoformat()
                cache[t] = {"ath": round(ath, 4), "date": ath_date, "full": True}
        pct = (last / ath - 1) * 100 if (ath and ath > 0 and np.isfinite(last)) else np.nan
        rows[t] = (ath, ath_date, pct)
    return pd.DataFrame.from_dict(rows, orient="index", columns=["ATH", "ATH_DATE", "PCT_FROM_ATH"])


_ATH_XLSX_CACHE: dict = {}


def load_ath_from_workbook(path):
    """
    (DataFrame indexed by ticker with ATH, ATH_DATE, PCT_FROM_ATH ; workbook modified-time), read
    from the CALCS sheet of Sharpe.py's `<UNIVERSE>_rankings.xlsx`; (None, None) when the file, the
    sheet or the columns are missing/unreadable (e.g. a workbook from before the columns existed).
    Values are as of the last Sharpe.py run, not live. Cached per (path, mtime).
    """
    import os as _os
    try:
        mtime = _os.path.getmtime(path)
    except OSError:
        return None, None
    key = str(path)
    cached = _ATH_XLSX_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1], cached[2]
    try:
        df = pd.read_excel(path, sheet_name="CALCS", header=1,
                           usecols=["TICKER", "ATH", "ATH_DATE", "PCT_FROM_ATH"])
    except Exception:
        return None, None
    df = df.dropna(subset=["TICKER"]).drop_duplicates("TICKER", keep="last").set_index("TICKER")
    for c in ("ATH", "PCT_FROM_ATH"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    stamp = datetime.datetime.fromtimestamp(mtime)
    _ATH_XLSX_CACHE[key] = (mtime, df, stamp)
    return df, stamp


# ── 2-YEAR RETURN (display only) ──────────────────────────────────────────────
# 2Y Ret = (last close / close 2 years earlier - 1) * 100, shown as the CALCS column RET_2Y.
#   * "2 years earlier" = the same calendar date two years before the latest priced date; on a weekend
#     or trading holiday the last close BEFORE it is used.
#   * A ticker with less than 2 years of history uses its first close (the listing price); with less
#     than RET2Y_MIN_HISTORY_DAYS of history the value is left blank.
#   * The workbook only holds ~13 months of prices, so the 2-years-ago price comes from a small cache
#     (RET2Y_cache.json) filled once per ticker from Dhan, like the ATH cache. Dhan closes are NOT
#     adjusted for splits/bonuses, so a ticker with a one-day move of RET2Y_CA_DROP or worse (or
#     RET2Y_CA_JUMP or better) since the base date is flagged in RET_2Y_NOTE: its figure may be a
#     corporate action, not a real return. The figure itself is never adjusted.

RET2Y_CACHE_FILENAME   = "RET2Y_cache.json"
RET2Y_YEARS            = 2
RET2Y_PAD_DAYS         = 30     # closes are fetched from this many days before the anchor date
RET2Y_COVER_DAYS       = 30     # a fetch serves the anchor date for this long, then all tickers are re-fetched (monthly)
RET2Y_MIN_HISTORY_DAYS = 182    # ~6 months: shorter first-close history leaves the value blank
RET2Y_CA_DROP          = 0.75   # one-day close ratio at or below this -> possible split/bonus/crash
RET2Y_CA_JUMP          = 2.0    # ... at or above this -> possible reverse split / consolidation
RET2Y_RETRY_DAYS       = ATH_RETRY_DAYS
# Dhan answers a range before a symbol's listing with this error instead of an empty result.
RET2Y_NO_DATA_ERRORS   = ("DH-907",)


def ret2y_anchor_date(last_date):
    """The same calendar date RET2Y_YEARS years before `last_date` (29-Feb maps to 28-Feb)."""
    last_date = pd.Timestamp(last_date).date()
    try:
        return last_date.replace(year=last_date.year - RET2Y_YEARS)
    except ValueError:
        return last_date.replace(year=last_date.year - RET2Y_YEARS, day=28)


def load_ret2y_cache(path) -> dict:
    """{TICKER: {"from","cover","to","d":[day offsets],"c":[closes],"first":[date,close]|None,"ca":[[date,ratio]]}
    | {"tried": "YYYY-MM-DD"}}. {} when the file is absent or unreadable."""
    return load_ath_cache(path)


def save_ret2y_cache(path, cache: dict) -> None:
    """Atomic write, one ticker per line (keeps git diffs readable)."""
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    body = ",\n".join(f"{json.dumps(k)}:{json.dumps(cache[k], separators=(',', ':'))}" for k in sorted(cache))
    tmp.write_text("{\n" + body + "\n}\n", encoding="utf-8")
    tmp.replace(p)


def _clean_closes(closes) -> pd.Series:
    """Positive closes as a float Series indexed by normalised Timestamp, ascending."""
    s = pd.to_numeric(pd.Series(closes), errors="coerce").dropna()
    s = s[s > 0]
    if s.empty:
        return s
    s.index = pd.to_datetime(s.index).normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def _close_events(s: pd.Series) -> list:
    """[[date, ratio]] for every one-day close ratio <= RET2Y_CA_DROP or >= RET2Y_CA_JUMP."""
    if len(s) < 2:
        return []
    ratio = s / s.shift(1)
    hit = ratio[(ratio <= RET2Y_CA_DROP) | (ratio >= RET2Y_CA_JUMP)].dropna()
    return [[d.date().isoformat(), round(float(r), 4)] for d, r in hit.items()]


def update_ret2y_cache(cache: dict, tickers, fetch_history, anchor, wb_start, today=None,
                       chunk: int = ATH_CHUNK, on_chunk=None, log=print) -> dict:
    """
    Fill the cache for every ticker whose entry does not serve `anchor` (mutates `cache`).
    Nothing is needed when `anchor` is inside the workbook (wb_start <= anchor).

    fetch_history(symbols, from_date, to_date) -> (data {symbol: close Series (empty when the symbol is
    known but has no bar in the range)}, unmatched [symbol], failed {symbol: message}); to_date is passed as the day AFTER wb_start (Dhan's toDate is
    non-inclusive). Each entry keeps the closes in [anchor - PAD, anchor + COVER] (capped at the
    workbook start), the first close when the ticker lists after the fetch start, and every one-day
    split-like move in the whole fetched span. Same retry / circuit-break rules as update_ath_cache.
    Returns {"todo", "filled", "no_data", "failed", "aborted"}.
    """
    today = today or datetime.date.today()
    stats = {"todo": 0, "filled": 0, "no_data": 0, "failed": 0, "aborted": False}
    if anchor >= wb_start:
        return stats
    start = anchor - datetime.timedelta(days=RET2Y_PAD_DAYS)
    cover = min(anchor + datetime.timedelta(days=RET2Y_COVER_DAYS), wb_start)
    todo = []
    for t in tickers:
        e = cache.get(t) or {}
        if e.get("from"):
            # the cover in force is the stored one, capped by the current RET2Y_COVER_DAYS (so shortening
            # the setting also applies to entries fetched under a longer one)
            cap = (datetime.date.fromisoformat(e["from"])
                   + datetime.timedelta(days=RET2Y_PAD_DAYS + RET2Y_COVER_DAYS)).isoformat()
            if e["from"] <= anchor.isoformat() <= min(e.get("cover", ""), cap) and e.get("to", "") >= wb_start.isoformat():
                continue
        elif e.get("tried"):
            try:
                if (today - datetime.date.fromisoformat(e["tried"])).days < RET2Y_RETRY_DAYS:
                    continue
            except ValueError:
                pass
        todo.append(t)
    stats["todo"] = len(todo)
    to_fetch = wb_start + datetime.timedelta(days=1)
    for i in range(0, len(todo), chunk):
        part = todo[i:i + chunk]
        data, unmatched, failed = fetch_history(part, start.isoformat(), to_fetch.isoformat())
        no_data = [t for t, m in failed.items() if any(code in str(m) for code in RET2Y_NO_DATA_ERRORS)]
        failed = {t: m for t, m in failed.items() if t not in no_data}
        data = {**data, **{t: pd.Series(dtype=float) for t in no_data}}   # known symbol, nothing in the range
        for t, series in data.items():
            s = _clean_closes(series)
            s = s[s.index.date <= wb_start] if len(s) else s
            if s.empty:
                # Matched symbol, no bar up to the workbook start: it lists inside the workbook, whose
                # own closes then give its whole history. (An unmatched symbol is stamped 'tried' below.)
                cache[t] = {"from": start.isoformat(), "cover": cover.isoformat(), "to": wb_start.isoformat(),
                            "d": [], "c": [], "first": None, "ca": []}
                stats["filled"] += 1
                continue
            keep = s[(s.index.date >= start) & (s.index.date <= cover)]
            first = s.index[0].date()
            cache[t] = {
                "from": start.isoformat(), "cover": cover.isoformat(), "to": wb_start.isoformat(),
                "d": [(d.date() - start).days for d in keep.index],
                "c": [round(float(v), 4) for v in keep.values],
                "first": [first.isoformat(), round(float(s.iloc[0]), 4)] if first > start else None,
                "ca": _close_events(s),
            }
            stats["filled"] += 1
        for t in unmatched:
            cache[t] = {"tried": today.isoformat()}
            stats["no_data"] += 1
        stats["failed"] += len(failed)
        if on_chunk:
            on_chunk(cache)
        log(f"  2Y return backfill: {min(i + chunk, len(todo))}/{len(todo)} tickers "
            f"({stats['filled']} ok, {stats['no_data']} no data, {stats['failed']} failed)")
        if any(str(m).startswith("skipped") for m in failed.values()):
            stats["aborted"] = True
            break
    return stats


def compute_ret2y_table(prices_df: pd.DataFrame, tickers, cache: dict, anchor) -> pd.DataFrame:
    """
    RET_2Y (percent) and RET_2Y_NOTE per ticker, blank (NaN / "") where it cannot be computed.
    Base price = last close on or before `anchor` (workbook first, else the cache); a ticker with no
    close that early uses its first close, provided that is >= RET2Y_MIN_HISTORY_DAYS before its last
    close. The note is non-empty when a split-like one-day move lies between the base date and the
    last close (see the section comment).
    """
    anchor_ts = pd.Timestamp(anchor)
    wb_first = pd.to_datetime(prices_df.columns).min()
    rows = {}
    for t in tickers:
        rows[t] = (np.nan, "")
        px = _clean_closes(prices_df.loc[t])
        if px.empty:
            continue
        last_date, last = px.index[-1], float(px.iloc[-1])
        e = cache.get(t) or {}
        cache_pts = []
        if e.get("from"):
            d0 = pd.Timestamp(e["from"])
            cache_pts = [(d0 + pd.Timedelta(days=int(o)), float(c)) for o, c in zip(e.get("d", []), e.get("c", []))]

        before_wb = px[px.index <= anchor_ts]
        if len(before_wb):
            base_date, base, first_close = before_wb.index[-1], float(before_wb.iloc[-1]), False
        else:
            before_cache = [(d, c) for d, c in cache_pts if d <= anchor_ts]
            if before_cache:
                base_date, base = before_cache[-1]
                first_close = False
            elif e.get("from"):
                if not cache_pts and not e.get("first") and px.index[0] <= pd.Timestamp(e.get("to") or wb_first):
                    continue   # the provider had nothing up to the fetch end, yet the workbook has a close by then: inconsistent -> blank
                cands = [(px.index[0], float(px.iloc[0]))]
                if e.get("first"):
                    cands.append((pd.Timestamp(e["first"][0]), float(e["first"][1])))
                cands += cache_pts[:1]
                base_date, base = min(cands, key=lambda x: x[0])
                first_close = True
            else:
                continue                      # no history source for this ticker: leave blank
        if first_close and (last_date - base_date).days < RET2Y_MIN_HISTORY_DAYS:
            continue
        ret = (last / base - 1.0) * 100.0

        events = {d: r for d, r in (e.get("ca") or []) if pd.Timestamp(d) > base_date}
        seg = px[px.index >= base_date]
        if len(seg) > 1:
            ratio = seg / seg.shift(1)
            for d, r in ratio[(ratio <= RET2Y_CA_DROP) | (ratio >= RET2Y_CA_JUMP)].dropna().items():
                events[d.date().isoformat()] = round(float(r), 4)
        note = ""
        if events:
            d, r = max(events.items(), key=lambda kv: abs(np.log(kv[1])))
            when = pd.Timestamp(d)
            note = (f"possible split/bonus: {(r - 1) * 100:+.0f}% in one day on "
                    f"{when.day:02d}-{when.strftime('%b-%y')}")
            if len(events) > 1:
                note += f" (+{len(events) - 1} more)"
        rows[t] = (ret, note)
    return pd.DataFrame.from_dict(rows, orient="index", columns=["RET_2Y", "RET_2Y_NOTE"])


def extend_ret2y_cache_from_workbook(prices_df: pd.DataFrame, tickers, cache: dict, last_date) -> None:
    """
    After a run, record what the workbook knows so the cache stays continuous as the workbook's
    window rolls forward (mutates `cache`): split-like moves dated after the entry's "to", the first
    close of a ticker that listed after it, and "to" itself moved up to `last_date`. Without this, every
    day the window rolls would leave a gap and force a full re-fetch.
    """
    last_iso = pd.Timestamp(last_date).date().isoformat()
    for t in tickers:
        e = cache.get(t)
        if not e or not e.get("from") or t not in prices_df.index:
            continue
        px = _clean_closes(prices_df.loc[t])
        to = pd.Timestamp(e["to"])
        if not px.empty:
            known = {d for d, _ in e.get("ca") or []}
            e["ca"] = (e.get("ca") or []) + [ev for ev in _close_events(px)
                                             if pd.Timestamp(ev[0]) > to and ev[0] not in known]
            if not e.get("c") and not e.get("first") and px.index[0] > to:
                e["first"] = [px.index[0].date().isoformat(), round(float(px.iloc[0]), 4)]
        if last_iso > e["to"]:
            e["to"] = last_iso


_RET2Y_XLSX_CACHE: dict = {}


def load_ret2y_from_workbook(path):
    """
    (DataFrame indexed by ticker with RET_2Y and RET_2Y_NOTE ; workbook modified-time), read from the
    CALCS sheet of Sharpe.py's `<UNIVERSE>_rankings.xlsx`; (None, None) when the file, the sheet or
    the RET_2Y column is missing/unreadable. Values are as of the last Sharpe.py run. Cached per
    (path, mtime).
    """
    import os as _os
    try:
        mtime = _os.path.getmtime(path)
    except OSError:
        return None, None
    key = str(path)
    cached = _RET2Y_XLSX_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1], cached[2]
    try:
        df = pd.read_excel(path, sheet_name="CALCS", header=1,
                           usecols=lambda c: c in ("TICKER", "RET_2Y", "RET_2Y_NOTE"))
        if "RET_2Y" not in df.columns:
            return None, None
    except Exception:
        return None, None
    if "RET_2Y_NOTE" not in df.columns:
        df["RET_2Y_NOTE"] = ""
    df = df.dropna(subset=["TICKER"]).drop_duplicates("TICKER", keep="last").set_index("TICKER")
    df["RET_2Y"] = pd.to_numeric(df["RET_2Y"], errors="coerce")
    df["RET_2Y_NOTE"] = df["RET_2Y_NOTE"].fillna("").astype(str)
    stamp = datetime.datetime.fromtimestamp(mtime)
    _RET2Y_XLSX_CACHE[key] = (mtime, df, stamp)
    return df, stamp


# ── RESIDUAL MOMENTUM ─────────────────────────────────────────────────────────

def _residual_information_ratio(stock_series: pd.Series, mkt_rets: pd.Series,
                     window: int, trading_days: int,
                     rfr_daily: float = 0.0, skip_days: int = 21) -> float:
    """
    Date-aligned OLS regression of a stock's excess log-returns on NIFTY500's
    excess log-returns; return the annualised Information Ratio of the fit
    (alpha / residual volatility).

    skip_days drops the most recent `skip_days` trading days from both the
    regression fit and the score - the window covers [t-skip-window, t-skip)
    instead of [t-window, t). Same reversal-avoidance rationale as classic
    12-1 skip-month momentum, adapted to this IR-style signal (which has no
    separate formation sub-period to apply a skip to on its own). Backtested
    against a Blitz/Huij/Martens-style skip-month monthly residual-momentum
    signal on dhan_datahq's History_updated.xlsx universe: raised the
    long/short spread's Sharpe from 0.29 to 0.44 and its significance from
    p=0.099 (not significant) to p=0.040, with negligible effect on the
    long-only leg this signal is actually ranked by.
    """
    if stock_series.notna().sum() < 2:
        return np.nan
    # Diff BEFORE dropping NaN so a stock-specific gap (trading halt / no-print
    # day that isn't a shared market holiday) invalidates only the 1-2 return
    # observations adjacent to it, instead of silently splicing a multi-day
    # price move into a single "daily" return that then gets misaligned
    # against NIFTY500's genuine single-day return for that date.
    s_rets = np.log(stock_series).diff().dropna()

    aligned = pd.concat([s_rets, mkt_rets], axis=1, join="inner").dropna()
    needed = window + skip_days
    if len(aligned) < max(needed * 0.90, 10):
        return np.nan
    aligned = aligned.iloc[-needed:-skip_days] if skip_days > 0 else aligned.iloc[-window:]

    s = aligned.iloc[:, 0].values - rfr_daily
    m = aligned.iloc[:, 1].values - rfr_daily

    X = np.column_stack([np.ones(len(m)), m])
    try:
        coeffs, _, _, _ = np.linalg.lstsq(X, s, rcond=None)
    except np.linalg.LinAlgError:
        return np.nan
    residuals = s - X @ coeffs
    sd = residuals.std(ddof=2)   # 2 estimated params (alpha, beta)
    if sd < 1e-12:
        return np.nan
    alpha = coeffs[0]
    return (alpha / sd) * np.sqrt(trading_days)


def compute_residual_momentum(prices_df: pd.DataFrame,
                               stock_tickers: list,
                               nifty_series: pd.Series,
                               windows: dict,
                               trading_days: int = 252,
                               rfr_daily: float = 0.0,
                               skip_days: int = 21):
    """
    Compute residual Information Ratio (alpha / residual volatility) from a
    date-aligned OLS regression of each stock's excess returns against
    NIFTY500's excess returns.

    skip_days (default 21, ~1 trading month) excludes the most recent month
    from each window's fit and score - see _residual_information_ratio.

    Returns
    -------
    resmom_df : DataFrame  RS_<label>  residual Information Ratio per window
    rs_z_df   : DataFrame  RZ_<label>  Z-scored + RES_MOM composite
    """
    print("\nComputing residual momentum scores ...")
    # Diff BEFORE dropping NaN (see _residual_information_ratio) so any gap
    # invalidates only its adjacent return(s) instead of silently splicing.
    mkt_rets = np.log(nifty_series).diff().dropna()

    resmom_data = {}
    for label, window in windows.items():
        col = [_residual_information_ratio(prices_df.loc[t], mkt_rets,
                                window, trading_days, rfr_daily, skip_days)
               for t in stock_tickers]
        valid = sum(1 for v in col if not np.isnan(v))
        resmom_data[f"RS_{label}"] = col
        print(f"  {label} ({window}d): {valid}/{len(stock_tickers)} valid")

    resmom_df = pd.DataFrame(resmom_data, index=stock_tickers)

    rs_z_df = pd.DataFrame(index=stock_tickers)
    for label in windows:
        rs_z_df[f"RZ_{label}"] = _cross_section_z(resmom_df[f"RS_{label}"])

    rz_cols      = [f"RZ_{l}" for l in windows]
    missing_mask = rs_z_df[rz_cols].isna().any(axis=1)
    n_affected   = missing_mask.sum()
    if n_affected > 0:
        print(f"  Note: {n_affected} stock(s) missing one or more window(s); "
              f"those window Z-scores set to 0 for the RES_MOM composite")
        rs_z_df[rz_cols] = rs_z_df[rz_cols].fillna(0.0)

    rs_z_df["RES_MOM"] = rs_z_df[rz_cols].mean(axis=1)

    return resmom_df, rs_z_df


# ── ALPHA & VOLATILITY ────────────────────────────────────────────────────────

def compute_alpha_vol(prices_df: pd.DataFrame,
                             stock_tickers: list,
                             nifty_series: pd.Series,
                             window: int = 252,
                             rfr_daily: float = 0.07/252,
                             trading_days: int = 252):
    """
    Compute annualized Jensen's Alpha and Volatility over a specified window.

    Returns
    -------
    alpha_vol_df : DataFrame  ALPHA, VOL
    z_df         : DataFrame  Z_ALPHA, Z_VOL, COMPOSITE
    """
    print(f"\nComputing {window}d Alpha and Volatility ...")
    nifty_px = nifty_series.dropna()
    if len(nifty_px) < window * 0.90:
        print("Not enough NIFTY data.")
        return pd.DataFrame(), pd.DataFrame()

    nifty_px_w = nifty_px.iloc[-(window+1):] if len(nifty_px) > window else nifty_px
    mkt_rets = np.diff(np.log(nifty_px_w.values))
    mkt_excess = mkt_rets - rfr_daily

    alpha_data = []
    vol_data = []

    for t in stock_tickers:
        px = prices_df.loc[t].dropna()
        if len(px) < window * 0.90:
            alpha_data.append(np.nan)
            vol_data.append(np.nan)
            continue
            
        n = min(len(px) - 1, window)
        s_rets = np.diff(np.log(px.iloc[-n-1:].values))
        s_excess = s_rets - rfr_daily
        
        # Align with market
        m_exc = mkt_excess[-n:]
        s_exc = s_excess[-n:]
        
        if len(s_exc) != len(m_exc) or len(s_exc) < 10:
            alpha_data.append(np.nan)
            vol_data.append(np.nan)
            continue
            
        # Volatility: std of daily log returns * sqrt(252)
        vol = np.std(s_rets, ddof=1) * np.sqrt(trading_days)
        inv_vol = 1.0 / vol if vol > 1e-6 else np.nan
        
        # Alpha: regress stock excess return on market excess return
        X = np.column_stack([np.ones(len(m_exc)), m_exc])
        try:
            coeffs, _, _, _ = np.linalg.lstsq(X, s_exc, rcond=None)
            intercept = coeffs[0]
            # Annualize alpha
            annual_alpha = intercept * trading_days
        except np.linalg.LinAlgError:
            annual_alpha = np.nan
            
        alpha_data.append(annual_alpha)
        vol_data.append(inv_vol)

    df = pd.DataFrame({"ALPHA": alpha_data, "INV_VOL": vol_data}, index=stock_tickers)
    valid_alpha = df["ALPHA"].notna().sum()
    print(f"  {window}d window: {valid_alpha}/{len(stock_tickers)} valid")
    
    z_df = pd.DataFrame(index=stock_tickers)
    z_df["Z_ALPHA"]   = _cross_section_z(df["ALPHA"])
    z_df["Z_INV_VOL"] = _cross_section_z(df["INV_VOL"])
    
    # Missing handling
    missing_mask = df.isna().any(axis=1)
    n_affected = missing_mask.sum()
    if n_affected > 0:
        print(f"  Note: {n_affected} stock(s) missing Alpha/Vol; Z-scores set to 0")
        df = df.fillna(0.0)
        z_df = z_df.fillna(0.0)

    # Composite: equal weighted Z-scores
    z_df["COMPOSITE"] = 0.5 * (z_df["Z_ALPHA"] + z_df["Z_INV_VOL"])
    
    return df, z_df


def compute_beta(prices_df: pd.DataFrame,
                  stock_tickers: list,
                  nifty_series: pd.Series,
                  window: int = 252,
                  min_periods: int = 60) -> pd.Series:
    """
    Compute Beta vs NIFTY500 over a trailing window of daily log-returns.

    Beta = Cov(stock, market) / Var(market) on raw (non-excess) log-returns,
    date-aligned per ticker. Tickers with fewer than min_periods overlapping
    return observations get NaN.

    Returns
    -------
    pd.Series  BETA, indexed by ticker
    """
    nifty_px = nifty_series.dropna()
    mkt_rets = pd.Series(np.diff(np.log(nifty_px.values)), index=nifty_px.index[1:])

    beta_data = {}
    for t in stock_tickers:
        px = prices_df.loc[t].dropna()
        if len(px) < 2:
            beta_data[t] = np.nan
            continue
        s_rets = pd.Series(np.diff(np.log(px.values)), index=px.index[1:])

        aligned = pd.concat([s_rets, mkt_rets], axis=1, join="inner").dropna()
        if len(aligned) < min_periods:
            beta_data[t] = np.nan
            continue

        aligned = aligned.iloc[-window:]
        s, m = aligned.iloc[:, 0].values, aligned.iloc[:, 1].values
        mkt_var = np.var(m, ddof=1)
        beta_data[t] = (np.cov(s, m, ddof=1)[0, 1] / mkt_var) if mkt_var > 1e-12 else np.nan

    return pd.Series(beta_data, name="BETA")


# ── RETURN CONTEXT ────────────────────────────────────────────────────────────

def compute_returns(prices_df: pd.DataFrame,
                    stock_tickers: list) -> pd.DataFrame:
    """
    Compute 1M (22d), 3M (63d), 12M (245d) price returns for each stock.

    Returns DataFrame with columns 1M%, 3M%, 12M%.
    """
    def safe_ret(series, n):
        px = series.dropna()
        return (px.iloc[-1] / px.iloc[-n] - 1) * 100 if len(px) > n else np.nan

    ret_data = {t: {
        "1M%":  safe_ret(prices_df.loc[t], 22),
        "3M%":  safe_ret(prices_df.loc[t], 63),
        "12M%": safe_ret(prices_df.loc[t], 245),
    } for t in stock_tickers}

    return pd.DataFrame(ret_data).T


# ── 52-WEEK HIGH ──────────────────────────────────────────────────────────────

def _pct_from_52h(series: pd.Series, window: int = 252) -> float:
    """
    % distance of the last price from the trailing `window`-bar high.
    Negative = price is below its 52W high. Shared by compute_pct_from_52h()
    (per-stock) and compute_relative_52h_dd() (benchmark).
    """
    px = series.dropna()
    if len(px) < 2:
        return np.nan
    px_w     = px.iloc[-window:] if len(px) >= window else px
    high_52w = px_w.max()
    last_px  = px.iloc[-1]
    if high_52w <= 0:
        return np.nan
    return (last_px / high_52w - 1) * 100


def compute_pct_from_52h(prices_df: pd.DataFrame,
                          stock_tickers: list,
                          window: int = 252) -> pd.Series:
    """
    Compute % distance from 52-week high for each stock.
    Negative = price is below its 52W high.
    """
    return pd.Series(
        {t: _pct_from_52h(prices_df.loc[t], window) for t in stock_tickers},
        name="PCT_FROM_52H"
    )


def compute_relative_52h_dd(pct_from_52h: pd.Series,
                             nifty_series: pd.Series,
                             eligible_mask: pd.Series = None,
                             window: int = 252) -> pd.Series:
    """
    Additive Spread Approach — Relative 52H Gap.

      Rel_52H_DD = Stock_PCT52H - Bench_PCT52H

    Positive: the stock is holding up better than the benchmark relative
    to its own peak. Negative: the stock is drawing down worse than the
    benchmark relative to its own peak.

    Computed only where `eligible_mask` is True (i.e. stocks that passed
    the P/52H filter, PCT_FROM_52H >= -25); NaN elsewhere. If no mask is
    given, computed for every stock with a valid PCT_FROM_52H.
    """
    bench_pct_52h = _pct_from_52h(nifty_series, window)

    rel_dd = pct_from_52h - bench_pct_52h
    if eligible_mask is not None:
        rel_dd = rel_dd.where(eligible_mask)
    rel_dd.name = "REL_52H_DD"
    return rel_dd


# ── MARKET REGIME ─────────────────────────────────────────────────────────────

def compute_market_regime(nifty_series: pd.Series) -> str:
    """
    EMA-based regime check on NIFTY500. Two states:

    BUY     — price > EMA(50)
    NOT BUY — price <= EMA(50)

    Returns
    -------
    label : str
        Human-readable regime string with EMA value embedded.
    """
    px = nifty_series.dropna()
    if len(px) < 50:
        return "UNKNOWN (insufficient data for EMA50)"

    ema50 = px.ewm(span=50, adjust=False).mean().iloc[-1]
    last  = px.iloc[-1]

    if last > ema50:
        return f"BUY  |  price ({last:.0f}) > EMA50 ({ema50:.0f})"

    return f"NOT BUY  |  price ({last:.0f}) <= EMA50 ({ema50:.0f})"


# ── NORMALISATION ─────────────────────────────────────────────────────────────

def normalise_composite(v: float) -> float:
    """
    Non-linear rescale so all composite values are positive and spread out:
      v >= 0  →  v + 1
      v < 0   →  1 / (1 - v)   maps to (0, 1)
    Continuous at v=0 (both branches -> 1.0 as v -> 0).
    """
    if pd.isna(v):
        return np.nan
    if v >= 0:
        return v + 1.0
    return 1.0 / (1.0 - v)


# ── CIRCUIT CLOSE HIGHLIGHTER & COUNTER ─────────────────────────────────────────

def compute_circuit_hits(
    prices_df: pd.DataFrame,
    stock_tickers: list,
    stockdb_csv_path: str = "STOCKDB.csv",
    lookback_period: int = 252,
    default_circuit_percent: float = 5.0,
    upper_buffer: float = 0.998,
    lower_buffer: float = 1.002
) -> pd.DataFrame:
    """
    Python implementation of Pine Script 'Circuit Close Highlighter & Counter'.

    Calculates upper and lower circuit close counts over `lookback_period` (default 252 bars).
    Reads price band per stock from STOCKDB.csv if available.

    Formula (matches Pine Script v6):
      prev_close   = close[1]
      upper_limit  = prev_close * (1 + circuit_percent / 100)
      lower_limit  = prev_close * (1 - circuit_percent / 100)
      closed_upper = close >= upper_limit * 0.998
      closed_lower = close <= lower_limit * 1.002

    Returns
    -------
    pd.DataFrame with columns:
      ['UC_COUNT', 'LC_COUNT', 'TOTAL_CIRCUIT_HITS'] indexed by ticker.
    """
    from pathlib import Path

    band_map = {}
    if stockdb_csv_path and Path(stockdb_csv_path).exists():
        try:
            b_df = pd.read_csv(stockdb_csv_path)
            for _, row in b_df.iterrows():
                sym = str(row["SYMBOL"]).strip()
                try:
                    band_map[sym] = float(row["BAND"])
                except (ValueError, TypeError):
                    pass
        except Exception:
            pass

    records = []
    for ticker in stock_tickers:
        if ticker not in prices_df.index:
            records.append({
                "TICKER": ticker,
                "UC_COUNT": 0,
                "LC_COUNT": 0,
                "TOTAL_CIRCUIT_HITS": 0
            })
            continue

        px = prices_df.loc[ticker].dropna()
        if len(px) < 2:
            records.append({
                "TICKER": ticker,
                "UC_COUNT": 0,
                "LC_COUNT": 0,
                "TOTAL_CIRCUIT_HITS": 0
            })
            continue

        px_win = px.iloc[-lookback_period - 1:] if len(px) > lookback_period else px
        prev_close = px_win.shift(1)

        c_percent = band_map.get(ticker, default_circuit_percent) / 100.0
        upper_limit = prev_close * (1.0 + c_percent)
        lower_limit = prev_close * (1.0 - c_percent)

        closed_upper = (px_win >= upper_limit * upper_buffer) & (prev_close > 0)
        closed_lower = (px_win <= lower_limit * lower_buffer) & (prev_close > 0)

        closed_upper_lb = closed_upper.iloc[-lookback_period:]
        closed_lower_lb = closed_lower.iloc[-lookback_period:]

        uc_cnt = int(closed_upper_lb.sum())
        lc_cnt = int(closed_lower_lb.sum())

        records.append({
            "TICKER": ticker,
            "UC_COUNT": uc_cnt,
            "LC_COUNT": lc_cnt,
            "TOTAL_CIRCUIT_HITS": uc_cnt + lc_cnt
        })

    res_df = pd.DataFrame(records).set_index("TICKER")
    return res_df


def no_band_tickers(stockdb_csv_path: str = "STOCKDB.csv"):
    """Tickers STOCKDB.csv marks "No Band" (no daily circuit limit); None if the file cannot be read."""
    try:
        df = pd.read_csv(stockdb_csv_path)
        flag = df["BAND"].astype(str).str.strip().str.lower() == "no band"
        return frozenset(df.loc[flag, "SYMBOL"].astype(str).str.strip())
    except Exception:
        return None


def circuit_hits_keys(result: pd.DataFrame, no_band) -> pd.Series:
    """The Full Rankings "Circuit Hits (UC/LC)" column as one sortable number per ticker:
    total hits + upper hits / 1000, so it orders on the total and circuit_hits_text can recover
    both counts. NaN for a "No Band" ticker (compute_circuit_hits counts those against a 5% default,
    which is not a circuit they have)."""
    uc, lc = result["UC_COUNT"].astype(float), result["LC_COUNT"].astype(float)
    return (uc + lc + uc / 1000.0).mask(result.index.isin(list(no_band or ())))


def circuit_hits_text(key) -> str:
    """"7 / 1" (upper / lower) from a circuit_hits_keys value; "No band" when blank."""
    if pd.isna(key):
        return "No band"
    total = int(key)
    upper = int(round((key - total) * 1000))
    return f"{upper} / {total - upper}"


# ── REGIME SCORE ──────────────────────────────────────────────────────────────

# Default regime parameters (shared by Sharpe.py and sharpe_dashboard.py)
DEFAULT_SIGNAL_WEIGHTS = {
    "ema50_breadth":     0.35,
    "ema_trend_breadth": 0.25,
    "breadth":           0.25,
    "momentum":          0.15,
}
DEFAULT_MIN_N               = 5
DEFAULT_MAX_N               = 25
# DEFAULT_NEW_ENTRY_THRESHOLD / DEFAULT_DYN_N_FULL_SCORE (the regime-score band) are defined
# next to CONFIG_DEFAULTS near the top of this module, and are configurable via regime_band().


def compute_regime_score(
    nifty_s: pd.Series,
    pct52h_mask: pd.Series,
    composite_series: pd.Series,
    prices_df: pd.DataFrame = None,
    signal_weights: dict = None,
    min_n: int = None,
    max_n: int = None,
    new_entry_threshold: float = None,
    dyn_n_full_score: float = None,
) -> tuple:
    """
    Compute a continuous Regime Strength Score (0.0 to 1.0) from 4 signals.

    Regime score by default measures the WHOLE universe, not just the
    MDTV/EQ/circuit-tradable subset — it answers "how healthy is the market",
    a different question from "what can I actually buy" (that's what the
    ranking eligibility gate in compute_universe_rankings is for; it is
    untouched by this function and still governs RANK/entries/exits).
    Coupling regime score to the MDTV/EQ/circuit gates was tried and reverted — it
    only introduced inconsistencies between signals with no real benefit.
    The opt-in config `regime_on_filtered_universe` instead hands this function the
    MDTV + min-CMP + min-market-cap subset (see compute_universe_rankings); this
    function is agnostic to which population it is given.

      Signal 1: EMA50 breadth     — % of whole universe trading above their own EMA50
      Signal 2: EMA trend breadth — % of whole universe with their EMA50 > their EMA200
      Signal 3: 52H breadth       — % of whole universe within -25% of 52-week high
      Signal 4: Momentum breadth  — % of 52H-qualifying stocks with COMPOSITE > 1.5

    `pct52h_mask` : boolean Series indexed by ticker — PCT_FROM_52H >= -25 only
    (NOT the full ranking-eligibility gate). Drives Signals 3 & 4.

    Returns (regime_score: float, detail: dict)
    """
    if signal_weights is None:
        signal_weights = DEFAULT_SIGNAL_WEIGHTS
    if min_n is None:
        min_n = DEFAULT_MIN_N
    if max_n is None:
        max_n = DEFAULT_MAX_N
    if new_entry_threshold is None:
        new_entry_threshold = DEFAULT_NEW_ENTRY_THRESHOLD
    if dyn_n_full_score is None:
        dyn_n_full_score = DEFAULT_DYN_N_FULL_SCORE

    px = nifty_s.dropna()
    if len(px) < 200:
        dyn_n = int((min_n + max_n) / 2)
        return 0.5, {
            "regime_score": 0.5, "dynamic_n": dyn_n, "allow_new": True,
            "ema50_score": 0.5, "ema_trend_score": 0.5,
            "breadth_score": 0.5, "momentum_score": 0.5,
            "eligible": 0, "note": "insufficient data",
        }

    # Signal 1 & 2: Universe EMA breadth (whole universe, no eligibility gates)
    if prices_df is not None and len(prices_df.columns) >= 200:
        ema50_all   = prices_df.T.ewm(span=50,  adjust=False).mean().T
        ema200_all  = prices_df.T.ewm(span=200, adjust=False).mean().T

        # Use each stock's own last VALID close instead of blindly assuming
        # the most recent date column is populated for every ticker — a
        # freshly appended date column whose closes haven't been pulled in
        # yet would otherwise push every stock into the n_valid==0 fallback
        # below (silently reporting a neutral 0.5/0.5 instead of the real
        # breadth). Mirrors _pct_from_52h()'s per-ticker dropna() convention.
        col_pos        = {c: i for i, c in enumerate(prices_df.columns)}
        last_valid_col = prices_df.apply(lambda row: row.last_valid_index(), axis=1)
        valid_mask     = last_valid_col.notna()
        n_valid        = int(valid_mask.sum())
        if n_valid > 0:
            row_positions = np.where(valid_mask.values)[0]
            col_positions = last_valid_col[valid_mask].map(col_pos).values
            last_px     = prices_df.values[row_positions, col_positions]
            last_ema50  = ema50_all.values[row_positions, col_positions]
            last_ema200 = ema200_all.values[row_positions, col_positions]
            ema50_score     = float((last_px > last_ema50).sum()) / n_valid
            ema_trend_score = float((last_ema50 > last_ema200).sum()) / n_valid
        else:
            ema50_score = 0.5
            ema_trend_score = 0.5
    else:
        price  = px.iloc[-1]
        ema50  = px.ewm(span=50,  adjust=False).mean().iloc[-1]
        ema200 = px.ewm(span=200, adjust=False).mean().iloc[-1]
        ema50_score     = 1.0 if price > ema50 else 0.0
        ema_trend_score = 1.0 if ema50 > ema200 else 0.0

    # Signal 3: 52H breadth (whole universe)
    total_stocks = len(pct52h_mask)
    elig_count   = int(pct52h_mask.sum())
    breadth_score = elig_count / total_stocks if total_stocks > 0 else 0.5

    # Signal 4: Momentum breadth (within the 52H-qualifying population)
    elig_comp      = composite_series[pct52h_mask]
    pos_mom        = int((elig_comp > 1.5).sum())
    momentum_score = pos_mom / max(1, elig_count)

    score = (
        ema50_score     * signal_weights["ema50_breadth"]     +
        ema_trend_score * signal_weights["ema_trend_breadth"] +
        breadth_score   * signal_weights["breadth"]           +
        momentum_score  * signal_weights["momentum"]
    )
    dyn_n = int(min_n + min(score / dyn_n_full_score, 1.0) * (max_n - min_n))

    detail = {
        "ema50_score":     round(ema50_score, 3),
        "ema_trend_score": round(ema_trend_score, 3),
        "breadth_score":   round(breadth_score, 3),
        "momentum_score":  round(momentum_score, 3),
        "regime_score":    round(score, 3),
        "dynamic_n":       dyn_n,
        "eligible":        elig_count,
        "allow_new":       score >= new_entry_threshold,
    }
    return score, detail


def regime_universe_display(detail: dict, min_turnover_cr: float = 0.0, min_cmp: float = 0.0,
                            min_market_cap: float = 0.0) -> tuple:
    """
    (value, tooltip) for the Dashboard's "Regime Universe" tile. value is "A / B": A = stocks the
    regime score was measured on, B = all stocks in the universe. `detail` is the regime_detail
    returned by compute_universe_rankings(); the three filter settings only word the tooltip.
    """
    total = int(detail.get("whole_universe_n", 0))
    used = int(detail.get("regime_universe_n", total))
    mode = str(detail.get("regime_universe", "whole"))
    if mode == "filtered":
        parts = []
        if min_turnover_cr and min_turnover_cr > 0:
            parts.append(f"min turnover (Rs {min_turnover_cr:,g} Cr)")
        if min_cmp and min_cmp > 0:
            parts.append(f"min price (Rs {min_cmp:,.0f})")
        if min_market_cap and min_market_cap > 0:
            parts.append(f"min market cap (Rs {min_market_cap:,.0f} Cr)")
        if parts:
            joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
            why = f"those passing {joined}."
        else:
            why = "no turnover, price or market cap filter is switched on."
        tip = f"Regime score is measured on {used:,} of {total:,} stocks: {why}"
    elif "too small" in mode:
        tip = (f"Only {int(detail.get('filtered_universe_n', 0)):,} stocks pass the filters (minimum "
               f"{MIN_REGIME_UNIVERSE}), so the regime score is measured on the whole universe.")
    else:
        tip = f"Regime score is measured on all {total:,} stocks (Regime on filtered universe is off)."
    return f"{used:,} / {total:,}", tip


# ── UNIFIED UNIVERSE RANKING PIPELINE ─────────────────────────────────────────

def compute_universe_rankings(
    prices_df: pd.DataFrame,
    nifty_series: pd.Series,
    stock_tickers: list,
    volume_df: pd.DataFrame = None,
    min_turnover_cr: float = 1.0,
    min_cmp: float = 0.0,
    min_market_cap: float = 0.0,
    eq_series_filter: bool = True,
    circuit_filter_enabled: bool = True,
    circuit_threshold: int = 20,
    stockdb_csv_path: str = "STOCKDB.csv",
    windows: dict = None,
    trading_days: int = 252,
    rfr_annual: float = 0.07,
    signal_weights: dict = None,
    min_n: int = None,
    max_n: int = None,
    new_entry_threshold: float = None,
    dyn_n_full_score: float = None,
    regime_filtered_universe: bool = False,
) -> tuple:
    """
    Single source-of-truth ranking pipeline shared by Sharpe.py and
    sharpe_dashboard.py.

    Workflow:
      1. Compute Sharpe Ratios & Cross-sectional Z-Scores
      2. Compute PCT_FROM_52H, REL_52H_DD (vs benchmark) and Price Returns (1M, 3M, 12M)
      3. Compute Residual Momentum Z-Scores
      4. Apply MDTV Turnover filter (if volume data present)
      5. Flag Min CMP (current price) and Min Market Cap eligibility —
         informational only; neither gates RANK, they only exclude
         candidates from NEW entries
      6. Apply Series EQ filter (excludes non-EQ series) — sourced from
         STOCKDB.csv
      7. Apply Circuit Hit Frequency filter — band % also from STOCKDB.csv
      8. Master eligibility gate → rank eligible stocks by COMPOSITE
      9. Compute Dynamic Market Regime Score & dynamic N — over the whole universe, or
         (regime_filtered_universe=True) only over stocks passing MDTV + min CMP +
         min market cap. Both variants are always computed and reported in
         regime_detail (whole_* / filtered_* keys); the flag only picks which one is used.

    Returns
    -------
    (result_df: pd.DataFrame, regime_score: float, regime_detail: dict)
    """
    if windows is None:
        windows = {"12M": 252, "9M": 189, "6M": 126, "3M": 63}

    rfr_daily = rfr_annual / trading_days

    # 1. Sharpe & Composite
    sharpe_df, z_df = compute_sharpe(
        prices_df, stock_tickers, windows, rfr_daily, trading_days)
    ret_df  = compute_returns(prices_df, stock_tickers)
    pct_52h = compute_pct_from_52h(prices_df, stock_tickers)
    resmom_df, rs_z = compute_residual_momentum(
        prices_df, stock_tickers, nifty_series, windows, trading_days, rfr_daily)
    beta_series = compute_beta(
        prices_df, stock_tickers, nifty_series, window=trading_days)

    result = z_df.join(sharpe_df.rename(columns={l: f"S_{l}" for l in windows}))
    for col in ["COMPOSITE", "SHARPE_3"]:
        result[col] = result[col].map(normalise_composite)
    result["SHARPE_ALL"]   = result["COMPOSITE"]
    result["PCT_FROM_52H"] = pct_52h
    result["REL_52H_DD"]   = compute_relative_52h_dd(
        result["PCT_FROM_52H"], nifty_series,
        eligible_mask=result["PCT_FROM_52H"] >= -25)

    # 2. MDTV Turnover Filter
    if volume_df is not None:
        turnover_df = compute_turnover(prices_df, volume_df, stock_tickers)
        result = result.join(turnover_df)
        # 12-month median only; TURNOVER_6M is still computed (and kept in the result) but gates nothing
        adtv_ok = (result["TURNOVER_12M"] >= min_turnover_cr).fillna(False)
        result["ADTV_ELIGIBLE"] = adtv_ok
    else:
        adtv_ok = pd.Series(True, index=result.index)
        result["ADTV_ELIGIBLE"] = True

    # 2b. Min CMP (current market price) Filter — informational only. Unlike
    # MDTV/EQ/circuit, this does NOT feed the master `eligible` gate below, so
    # it never nulls RANK for a currently-held position and never triggers a
    # forced exit. It only marks candidates as ineligible for NEW entries
    # (see entry_candidates() in Sharpe.py / webapp/core/actions.py).
    if min_cmp and min_cmp > 0:
        latest_px = pd.Series({
            t: (prices_df.loc[t].dropna().iloc[-1]
                if not prices_df.loc[t].dropna().empty else np.nan)
            for t in stock_tickers
        })
        result["CMP_ELIGIBLE"] = (latest_px >= min_cmp).reindex(result.index).fillna(False)
    else:
        result["CMP_ELIGIBLE"] = True

    # 3. Series EQ Filter & Mapping (from STOCKDB.csv)
    series_map = {}
    mcap_raw_map = {}   # ticker -> raw Rs market cap (absolute, NOT Cr) from STOCKDB.csv
    csv_p = Path(stockdb_csv_path) if stockdb_csv_path else None
    if csv_p and csv_p.exists():
        try:
            b_df = pd.read_csv(csv_p)
            for _, r in b_df.iterrows():
                sym = str(r["SYMBOL"]).strip()
                series_map[sym] = str(r["SERIES"]).strip()
                try:
                    mcap_raw_map[sym] = float(r["MARKETCAP_CR"])
                except (ValueError, TypeError, KeyError):
                    pass
        except Exception:
            pass

    result["SERIES"] = [series_map.get(t, "EQ") for t in result.index]

    if eq_series_filter:
        eq_ok = pd.Series(
            [s == "EQ" for s in result["SERIES"]], index=result.index)
    else:
        eq_ok = pd.Series(True, index=result.index)

    # 3b. Min Market Cap Filter — informational only, same non-gating pattern as
    # Min CMP above. A missing STOCKDB.csv row fails the filter; a value of
    # exactly 0 is treated as "unknown data" and passes (STOCKDB.csv uses 0 as
    # a not-yet-populated placeholder, not a genuine zero market cap).
    # mcap_raw_map values are absolute Rs (despite the MARKETCAP_CR column
    # name) — divide by 1e7 to get Rs Cr before comparing to the threshold.
    if min_market_cap and min_market_cap > 0:
        def _mcap_ok(t):
            raw = mcap_raw_map.get(t)
            if raw is None:
                return False
            if raw == 0:
                return True
            return (raw / 1e7) >= min_market_cap
        result["MCAP_ELIGIBLE"] = [_mcap_ok(t) for t in result.index]
    else:
        result["MCAP_ELIGIBLE"] = True

    # 4. Circuit hit counts (always computed, Full Rankings shows them) and the optional frequency filter
    circuit_ok = pd.Series(True, index=result.index)
    result["UC_COUNT"]           = 0
    result["LC_COUNT"]           = 0
    result["TOTAL_CIRCUIT_HITS"] = 0
    if csv_p and csv_p.exists():
        try:
            c_df = compute_circuit_hits(
                prices_df, stock_tickers, str(csv_p), lookback_period=252)
            for col in ("UC_COUNT", "LC_COUNT", "TOTAL_CIRCUIT_HITS"):
                result[col] = c_df[col].reindex(result.index).fillna(0).astype(int)
            if circuit_filter_enabled:
                circuit_ok = result["TOTAL_CIRCUIT_HITS"] < circuit_threshold
        except Exception:
            pass

    # 5. Master Eligibility Gate & Cross-Sectional Ranking
    eligible = (result["PCT_FROM_52H"] >= -25) & adtv_ok & eq_ok & circuit_ok
    result["RANK"] = np.nan
    result.loc[eligible, "RANK"] = (
        result.loc[eligible, "COMPOSITE"]
        .rank(ascending=False, method="first", na_option="bottom")
    )
    result = result.sort_values(["RANK", "COMPOSITE"], ascending=[True, False])
    result = result.join(ret_df).join(resmom_df).join(rs_z)
    result["BETA"] = beta_series

    # 6. Dynamic Regime Score — by default measures the WHOLE universe (Signals 1-4 all
    # exclude the MDTV/EQ/circuit tradability gates), decoupled from the
    # `eligible`/RANK gate above, which still governs actual entries/exits.
    #
    # With regime_filtered_universe=True the four signals are instead measured only on the
    # stocks that pass MDTV, min CMP and min market cap (the three checks that exclude
    # illiquid / penny / micro-cap names). COMPOSITE stays the whole-universe Z-score (not
    # re-standardised) and RANK / entries / exits are untouched. Both variants are always
    # computed so the dashboards can show what the other setting would give.
    pct52h_mask = result["PCT_FROM_52H"] >= -25
    _regime_kw = dict(
        signal_weights=signal_weights,
        min_n=min_n,
        max_n=max_n,
        new_entry_threshold=new_entry_threshold,
        dyn_n_full_score=dyn_n_full_score,
    )

    def _regime(ix=None):
        """Regime score over the whole universe (ix=None) or only the tickers in ix."""
        if ix is None:
            return compute_regime_score(
                nifty_series, pct52h_mask, result["COMPOSITE"], prices_df=prices_df, **_regime_kw)
        return compute_regime_score(
            nifty_series, pct52h_mask.loc[ix], result.loc[ix, "COMPOSITE"],
            prices_df=prices_df.loc[ix], **_regime_kw)

    whole_score, whole_detail = _regime()
    # Disabled filters (min_cmp / min_market_cap = 0, no VOLUME sheet) pass everything, so the
    # filtered population then equals the whole universe.
    keep = (adtv_ok & result["CMP_ELIGIBLE"].astype(bool) & result["MCAP_ELIGIBLE"].astype(bool))
    f_ix = keep[keep].index
    f_too_small = len(f_ix) < MIN_REGIME_UNIVERSE
    if f_too_small:
        filt_score, filt_detail = whole_score, whole_detail
    else:
        filt_score, filt_detail = _regime(f_ix)

    use_filtered = bool(regime_filtered_universe) and not f_too_small
    regime_score, regime_detail = ((filt_score, filt_detail) if use_filtered
                                   else (whole_score, whole_detail))
    regime_detail = dict(regime_detail)
    regime_detail.update({
        "regime_universe":   ("filtered" if use_filtered else
                               "whole (filtered universe too small)" if regime_filtered_universe
                               else "whole"),
        "regime_universe_n": int(len(f_ix)) if use_filtered else int(len(pct52h_mask)),
        "whole_score":        round(float(whole_score), 4),
        "whole_dynamic_n":    whole_detail["dynamic_n"],
        "whole_allow_new":    bool(whole_detail["allow_new"]),
        "whole_universe_n":   int(len(pct52h_mask)),
        "filtered_score":     round(float(filt_score), 4),
        "filtered_dynamic_n": filt_detail["dynamic_n"],
        "filtered_allow_new": bool(filt_detail["allow_new"]),
        "filtered_universe_n": int(len(f_ix)),
    })

    return result, regime_score, regime_detail




# ── PURCHASE BLOCKS (display / entry gating under the CURRENT configuration) ──

def load_market_caps_raw(stockdb_csv_path: str = "STOCKDB.csv") -> dict:
    """{ticker: raw Rs market cap} from STOCKDB.csv's MARKETCAP_CR column. Despite the
    name the values are absolute Rs, not Rs Cr (divide by 1e7). {} if unavailable."""
    p = Path(stockdb_csv_path)
    if not p.exists():
        return {}
    try:
        df = pd.read_csv(p)
        out = {}
        for sym, val in zip(df["SYMBOL"], df["MARKETCAP_CR"]):
            try:
                out[str(sym).strip()] = float(val)
            except (ValueError, TypeError):
                pass
        return out
    except Exception:
        return {}


def compute_purchase_blocks(
    result: pd.DataFrame,
    prices_df: pd.DataFrame,
    *,
    min_turnover_cr: float = 0.0,
    min_cmp: float = 0.0,
    min_market_cap: float = 0.0,
    eq_series_filter: bool = False,
    circuit_filter_enabled: bool = False,
    circuit_threshold: int = 20,
    stockdb_csv_path: str = "STOCKDB.csv",
) -> pd.Series:
    """Why each ticker in `result` can't be bought under the given configuration.

    Returns a Series indexed like `result`: "" if nothing blocks it, else a "; "-joined
    list of reasons (Min CMP, Min Market Cap, MDTV, Series EQ, Circuit hits). Only
    configurable gates are reported -- the fixed 52H floor is not.

    Min CMP and Min Market Cap are evaluated fresh from prices_df / STOCKDB.csv here, using
    the same rules as compute_universe_rankings (missing STOCKDB row fails; a raw value of
    exactly 0 passes as "not yet populated"). MDTV, Series and Circuit read the columns
    compute_universe_rankings already put in `result`, so they reflect the configuration
    it was last computed with.
    """
    idx = result.index
    reasons = {t: [] for t in idx}

    if min_cmp and min_cmp > 0:
        last_px = prices_df.reindex(idx).ffill(axis=1).iloc[:, -1]
        for t, px in last_px.items():
            if pd.isna(px):
                reasons[t].append("Min CMP: no price")
            elif px < min_cmp:
                reasons[t].append(f"Min CMP: Rs {px:,.2f} < Rs {min_cmp:,.0f}")

    if min_market_cap and min_market_cap > 0:
        raw = load_market_caps_raw(stockdb_csv_path)
        for t in idx:
            r = raw.get(t)
            if r is None:
                reasons[t].append("Min Market Cap: not in STOCKDB.csv")
            elif r != 0 and (r / 1e7) < min_market_cap:
                reasons[t].append(
                    f"Min Market Cap: Rs {r / 1e7:,.0f} Cr < Rs {min_market_cap:,.0f} Cr")

    if "TURNOVER_12M" in result.columns:
        for t, v in result["TURNOVER_12M"].items():   # same rule as the ranking gate: 12M median only
            if pd.isna(v):
                reasons[t].append("MDTV: no turnover data")
            elif v < min_turnover_cr:
                reasons[t].append(f"MDTV: Rs {v:,.2f} Cr < Rs {min_turnover_cr:,.2f} Cr")

    if eq_series_filter and "SERIES" in result.columns:
        for t, s in result["SERIES"].items():
            if str(s).strip() != "EQ":
                reasons[t].append(f"Series {str(s).strip()} (EQ only)")

    if circuit_filter_enabled and "TOTAL_CIRCUIT_HITS" in result.columns:
        for t, h in result["TOTAL_CIRCUIT_HITS"].items():
            if pd.notna(h) and h >= circuit_threshold:
                reasons[t].append(f"Circuit hits {int(h)} >= {int(circuit_threshold)}")

    return pd.Series({t: "; ".join(r) for t, r in reasons.items()}, index=idx, dtype=object)


# ── PERFORMANCE METRICS ───────────────────────────────────────────────────────
# Shared by the Performance Tracker of the webapp and both dashboards.

PERF_RFR_ANNUAL        = 0.07   # risk-free rate for Sharpe / Sortino (same as the ranking's)
PERF_TRADING_DAYS      = 252
PERF_MIN_RETURNS       = 20     # fewer daily returns than this: the ratios are left blank
PERF_MIN_DAYS_FOR_CAGR = 365    # CAGR and Calmar stay blank until the history spans a year

PERF_METRICS_NOTE = (
    "Daily figures use one return per trading day, annualised over 252 days, with a 7% risk-free rate; "
    "compared with NIFTY 500. Capture = the portfolio's average return on the index's up (or down) days as a "
    "share of the index's. A few months of history is too little to judge these ratios reliably."
)


def performance_daily_returns(equity_data: list) -> pd.DataFrame:
    """One portfolio_nav / benchmark_nav return per price date, from the equity history (both NAVs start
    at 100). Runs on weekends or holidays repeat the previous price date, so their returns are compounded
    into it instead of counting as extra trading days."""
    if not equity_data:
        return pd.DataFrame(columns=["portfolio_nav", "benchmark_nav"], dtype=float)
    df = pd.DataFrame(sorted(equity_data, key=lambda r: r["date"]))
    nav = df[["portfolio_nav", "benchmark_nav"]].astype(float)
    growth = nav / nav.shift(1).fillna(100.0)
    key = df["price_date"] if "price_date" in df.columns else pd.Series(index=df.index, dtype=object)
    return growth.groupby(key.fillna(df["date"]), sort=False).prod() - 1.0


def performance_risk_metrics(equity_data: list) -> dict:
    """Risk and return figures from the equity history; a value is None when it cannot be computed.
    vol, tracking_error, cagr, up_capture and down_capture are percentages."""
    out = dict.fromkeys(["cagr", "calmar", "sharpe", "bench_sharpe", "sortino", "bench_sortino", "vol",
                         "bench_vol", "beta", "info_ratio", "tracking_error", "up_capture", "down_capture"])
    rows = sorted(equity_data, key=lambda r: r["date"])
    if not rows:
        return out

    span = (datetime.date.fromisoformat(rows[-1]["date"][:10])
            - datetime.date.fromisoformat(rows[0]["date"][:10])).days
    if span >= PERF_MIN_DAYS_FOR_CAGR:
        nav = pd.Series([100.0] + [float(r["portfolio_nav"]) for r in rows])
        out["cagr"] = ((nav.iloc[-1] / 100.0) ** (365.0 / span) - 1.0) * 100
        max_dd = float((nav / nav.cummax() - 1.0).min()) * 100
        if max_dd < 0:
            out["calmar"] = out["cagr"] / abs(max_dd)

    returns = performance_daily_returns(rows)
    if len(returns) < PERF_MIN_RETURNS:
        return out
    port, bench = returns["portfolio_nav"], returns["benchmark_nav"]
    rf, annual = PERF_RFR_ANNUAL / PERF_TRADING_DAYS, np.sqrt(PERF_TRADING_DAYS)
    for prefix, r in (("", port), ("bench_", bench)):
        sd = float(r.std())
        out[prefix + "vol"] = sd * annual * 100
        if sd > 1e-12:
            out[prefix + "sharpe"] = float((r.mean() - rf) / sd * annual)
        downside = float(np.sqrt(((r - rf).clip(upper=0) ** 2).mean()))
        if downside > 1e-12:
            out[prefix + "sortino"] = float((r.mean() - rf) / downside * annual)
    if bench.var() > 1e-16:
        out["beta"] = float(port.cov(bench) / bench.var())
    active = port - bench
    if active.std() > 1e-12:
        out["tracking_error"] = float(active.std() * annual * 100)
        out["info_ratio"] = float(active.mean() / active.std() * annual)
    for key, days in (("up_capture", bench > 0), ("down_capture", bench < 0)):
        if days.any():
            out[key] = float(port[days].mean() / bench[days].mean() * 100)
    return out


def performance_metric_rows(equity_data: list) -> list:
    """The metric boxes of the Performance Tracker, already formatted: two rows of four
    {label, value, sub, tone ("pos"/"neg"/""), help} dicts, so all three apps show the same thing."""
    m = performance_risk_metrics(equity_data)

    def f(value, spec="{:.2f}"):
        return "—" if value is None else spec.format(value)

    def sign(value):
        return "" if value is None else ("pos" if value >= 0 else "neg")

    def box(label, value, help_, sub="", tone=""):
        return {"label": label, "value": value, "sub": sub, "tone": tone, "help": help_}

    def vs_index(key, spec="{:.2f}"):
        return "" if m["bench_" + key] is None else "Nifty 500: " + spec.format(m["bench_" + key])

    waiting = "" if m["cagr"] is not None else "after 1 year"
    return [
        [box("CAGR", f(m["cagr"], "{:+.1f}%"), "Annualised growth of the portfolio NAV.",
             sub=waiting, tone=sign(m["cagr"])),
         box("Calmar Ratio", f(m["calmar"]), "CAGR divided by the maximum drawdown.",
             sub=waiting, tone=sign(m["calmar"])),
         box("Sharpe Ratio", f(m["sharpe"]), "Return above the risk-free rate per unit of volatility.",
             sub=vs_index("sharpe"), tone=sign(m["sharpe"])),
         box("Sortino Ratio", f(m["sortino"]), "Like Sharpe, but only downside swings count as risk.",
             sub=vs_index("sortino"), tone=sign(m["sortino"]))],
        [box("Volatility", f(m["vol"], "{:.1f}%"), "Annualised swing of the daily returns.",
             sub=vs_index("vol", "{:.1f}%")),
         box("Beta", f(m["beta"]), "Sensitivity to NIFTY 500 (1.0 moves with the index)."),
         box("Information Ratio", f(m["info_ratio"]), "Return above NIFTY 500 per unit of tracking error.",
             sub="" if m["tracking_error"] is None else f"tracking error {m['tracking_error']:.1f}%",
             tone=sign(m["info_ratio"])),
         box("Up | Down Capture", f"{f(m['up_capture'], '{:.0f}%')} | {f(m['down_capture'], '{:.0f}%')}",
             "Share of the index's average rise on its up days, and of its fall on its down days.",
             sub="vs Nifty 500")],
    ]


# ── PORTFOLIO NAV MOVING AVERAGE ──────────────────────────────────────────────

NAV_SMA_WINDOW = 50
NAV_SMA_KEY = "portfolio_nav_sma50"


def nav_sma(entries, window: int = NAV_SMA_WINDOW) -> list:
    """50-trading-day simple moving average of the portfolio NAV, one value per equity-history
    entry (aligned to `entries`' order; None until `window` trading days exist).

    Trading days, not log entries: weekend / holiday re-runs append an entry that repeats the
    previous `price_date` (the NAV only moves by cash yield), and counting those would stretch
    the window past 50 sessions. So each distinct `price_date` contributes one NAV -- the last
    one logged for it -- and the SMA at an entry is the mean over the latest `window` such days
    up to and including that entry. Entries without a `price_date` fall back to their `date`."""
    out = [None] * len(entries)
    nav_by_day = {}
    for i in sorted(range(len(entries)), key=lambda k: entries[k].get("date", "")):
        e = entries[i]
        nav_by_day[e.get("price_date") or e["date"]] = float(e["portfolio_nav"])
        if len(nav_by_day) >= window:
            latest = sorted(nav_by_day)[-window:]
            out[i] = round(sum(nav_by_day[d] for d in latest) / window, 4)
    return out


def nav_sma_resolved(entries, window: int = NAV_SMA_WINDOW) -> list:
    """The SMA saved on each entry (NAV_SMA_KEY; null = not enough history yet), computed with
    nav_sma() for any entry that predates the field. What the charts and tables plot."""
    computed = nav_sma(entries, window)
    return [e[NAV_SMA_KEY] if NAV_SMA_KEY in e else computed[i] for i, e in enumerate(entries)]


# ── TICKER SEARCH (Full Rankings) ─────────────────────────────────────────────

def ticker_search_terms(search) -> list:
    """Upper-cased ticker fragments from a free-text search box; commas and whitespace both
    separate terms. Shared by the Streamlit dashboards and the webapp so they match alike."""
    import re
    return [t for t in re.split(r"[,\s]+", (search or "").upper()) if t]


def filter_tickers_by_search(df, terms, ticker_col: str = "TICKER"):
    """Rows whose ticker CONTAINS any of `terms` (case-insensitive). No terms -> df unchanged."""
    if not terms:
        return df
    return df[df[ticker_col].astype(str).str.upper().map(lambda t: any(x in t for x in terms))]


# ── HOLDINGS ALLOCATION (Dashboard donut charts) ─────────────────────────────

CAP_TIER_LABELS = {"LARGECAP": "Large Cap", "MIDCAP": "Mid Cap", "SMALLCAP": "Small Cap",
                   "MICROCAP": "Micro Cap", "NANOCAP": "Nano Cap"}   # STOCKDB.csv MARKETCAP values
UNCLASSIFIED = "Unclassified"
DONUT_PALETTE = ["#4F46E5", "#067647", "#B54708", "#0E7490", "#9333EA", "#BE185D",
                 "#65A30D", "#CA8A04", "#0369A1", "#DC2626", "#0D9488", "#7C3AED"]
DONUT_UNCLASSIFIED_COLOR = "#98A1AE"


def load_sector_map(path) -> dict:
    """{TICKER: sector} from `SECTOR.csv` (columns Symbol, Industry; the older Sector Metadata.csv
    layout TICKER, SECTOR is accepted too). Keys are stripped and upper-cased so the join with a
    holding's ticker is exact. {} if the file is absent/unreadable. It only covers part of the
    universe, so callers must tolerate gaps (label them UNCLASSIFIED)."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        df = pd.read_csv(p, encoding="utf-8-sig")
    except Exception:
        return {}
    cols = {str(c).strip().upper(): c for c in df.columns}
    key, val = cols.get("SYMBOL") or cols.get("TICKER"), cols.get("INDUSTRY") or cols.get("SECTOR")
    if key is None or val is None:
        return {}
    df = df.dropna(subset=[key, val])
    return dict(zip(df[key].astype(str).str.strip().str.upper(), df[val].astype(str).str.strip()))


def allocation_breakdown(holdings_metrics: list, label_by_ticker: dict, order: list | None = None) -> list:
    """
    Share of the portfolio's current market value per label (market-cap tier or sector).

    holdings_metrics : rows with "Ticker" and "Market Value" (calculate_holdings_and_pnl output)
    label_by_ticker  : {ticker: label}; a ticker with no label goes to UNCLASSIFIED
    order            : label display order (e.g. Large -> Nano); default is largest slice first.
                       UNCLASSIFIED is always last.
    Returns [{"label", "value", "pct", "n"}], pct summing to 100; [] when there is no value.
    """
    values, counts = {}, {}
    for h in holdings_metrics:
        label = label_by_ticker.get(h["Ticker"]) or UNCLASSIFIED
        values[label] = values.get(label, 0.0) + float(h["Market Value"])
        counts[label] = counts.get(label, 0) + 1
    total = sum(values.values())
    if total <= 0:
        return []
    if order:
        labels = [l for l in order if l in values] + [l for l in values if l not in order and l != UNCLASSIFIED]
    else:
        labels = sorted((l for l in values if l != UNCLASSIFIED), key=lambda l: -values[l])
    if UNCLASSIFIED in values:
        labels.append(UNCLASSIFIED)
    return [{"label": l, "value": values[l], "pct": values[l] / total * 100.0, "n": counts[l]} for l in labels]


def donut_colors(labels: list) -> list:
    """One colour per label, in order; UNCLASSIFIED is always grey."""
    out, i = [], 0
    for l in labels:
        if l == UNCLASSIFIED:
            out.append(DONUT_UNCLASSIFIED_COLOR)
        else:
            out.append(DONUT_PALETTE[i % len(DONUT_PALETTE)])
            i += 1
    return out
