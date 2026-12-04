"""
ets_data.py -- read-only data loaders for the ETS backtest harness.

Nothing here writes to any live file. Sources (all existing, see PHASE0_DATA_QUALITY_LOG.md):
  * Stock rankings : Sharpe/backtest results/ranking_cache_nseall/  (point-in-time weekly output of the
                     live momentum_lib.compute_universe_rankings pipeline, 2017-08 .. 2026-08)
  * Theme prices   : an index (or ETF-proxy) price file, date x theme
  * Membership     : constituents/<month>/*.csv snapshots (current only) and the Dhan
                     index_membership_periods.csv (point-in-time for Nifty 500 / Smallcap 250)
"""
from __future__ import annotations

import glob
import os
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
MOMENTUM = HERE.parent.parent                                    # .../momentum
CACHE_DIR = MOMENTUM / "Sharpe" / "backtest results" / "ranking_cache_nseall"
PERIODS_CSV = Path(r"C:/Users/ameet/Documents/Github/dhan_datahq/nifty_index_membership/index_membership_periods.csv")
HISTORY_ETFS = Path(r"C:/Users/ameet/Documents/Github/dhan_datahq/base files/History_ETFs.xlsx")


class StockData:
    """Daily prices (dates x tickers, forward-filled), NIFTY 500 series and the weekly ranking records."""

    def __init__(self, prices: pd.DataFrame, nifty: pd.Series, records: list, valid_dates=None):
        self.prices = prices
        self.nifty = nifty
        self.records = records
        self.dates = prices.index
        self.valid_dates = valid_dates or []      # weekly rebalance dates incl. the final "next date"

    @classmethod
    def from_cache(cls, cache_dir=CACHE_DIR, max_records=None):
        cache_dir = str(cache_dir)
        with open(os.path.join(cache_dir, "_data.pkl"), "rb") as f:
            d = pickle.load(f)
        px = d["prices_df"].T.copy()                           # dates x tickers
        px.index = pd.DatetimeIndex(pd.to_datetime(px.index))
        px = px.astype(float).ffill()
        nifty = d["nifty_series"].copy()
        nifty.index = pd.DatetimeIndex(pd.to_datetime(nifty.index))
        nifty = nifty.astype(float).ffill()
        recs = []
        files = sorted(glob.glob(os.path.join(cache_dir, "rank_*.pkl")))
        if max_records:
            files = files[:max_records]
        for fp in files:
            with open(fp, "rb") as f:
                r = pickle.load(f)
            recs.append({"i": r["i"], "date": pd.Timestamp(r["date"]), "regime_score": float(r["regime_score"]),
                         "df": r["df"]})
        recs.sort(key=lambda x: x["date"])
        vd = [pd.Timestamp(x) for x in d["valid_dates"]]
        return cls(px, nifty, recs, vd)


def theme_meta(index_family_csv=HERE / "index_family.csv") -> pd.DataFrame:
    """Selectable themes: NSE constituent file present (status READY*), equity index types only."""
    f = pd.read_csv(index_family_csv)
    f = f[f["constituent_status"].astype(str).str.startswith("READY")]
    f = f[f["index_type"].isin(["SECTOR", "THEMATIC", "STYLE", "SIZE", "BROAD"])]
    return f.set_index("tracked_index")[["index_type", "family", "constituents_file", "dhan_index_name",
                                         "constituent_source"]]


def etf_proxy_theme_prices(meta: pd.DataFrame, etf_map_csv=HERE / "etf_to_index.csv",
                           history_xlsx=HISTORY_ETFS) -> pd.DataFrame:
    """Build theme price series from ETFs (representative fund = most valid rows). PROXY ONLY: the
    ETF universe is far thinner in early years than today, so this is not evidence (see Phase 0 log)."""
    h = pd.read_excel(history_xlsx, "DATA").set_index("TICKER")
    h.columns = pd.to_datetime(h.columns)
    h = h.replace(0, np.nan).T
    em = pd.read_csv(etf_map_csv)
    out = {}
    for th in meta.index:
        funds = [t for t in em.loc[em["tracked_index"] == th, "ticker"] if t in h.columns]
        if not funds:
            continue
        best = max(funds, key=lambda t: h[t].notna().sum())
        out[th] = h[best]
    return pd.DataFrame(out).sort_index()


def clean_theme_prices(df: pd.DataFrame, max_logret: float = 1.2) -> pd.DataFrame:
    """Remove one-day vendor spikes (a >|max_logret| move that reverses next day) and forward-fill.
    Glitches that do NOT revert are left in place; ets_core.theme_scores refuses to score those windows."""
    out = df.copy()
    for c in out.columns:
        s = out[c].where(out[c] > 0)
        lr = np.log(s.ffill()).diff()
        spike = (lr.abs() > max_logret) & (lr.shift(-1).abs() > max_logret) & (np.sign(lr) != np.sign(lr.shift(-1)))
        out[c] = s.mask(spike)
    return out.ffill()


def load_theme_prices(path) -> pd.DataFrame:
    p = Path(path)
    df = pd.read_parquet(p) if p.suffix == ".parquet" else pd.read_csv(p, index_col=0)
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index))
    return df.sort_index().astype(float)


# ------------------------------------------------------------------------------------------------
# Membership providers: members(theme, date) -> set of symbols
# ------------------------------------------------------------------------------------------------
def _read_constituent_file(path) -> set:
    d = pd.read_csv(path)
    d.columns = [c.strip() for c in d.columns]
    d = d[d["Series"].isin(["EQ", "BE"])]                      # drops REIT/InvIT (RR) rows
    d = d[~d["Symbol"].str.contains("DUMMY", na=False)]
    return set(d["Symbol"])


class SnapshotMembership:
    """Current constituents applied to every date. Tier A only: look-ahead / survivorship biased."""
    tier = "A"

    def __init__(self, meta: pd.DataFrame, base_dir=HERE):
        self._m = {}
        for th, r in meta.iterrows():
            p = Path(base_dir) / str(r["constituents_file"])
            if p.exists():
                self._m[th] = _read_constituent_file(p)

    def themes(self):
        return list(self._m)

    def members(self, theme, date=None) -> set:
        return self._m.get(theme, set())

    def tier_of(self, theme):
        return "A"


class PeriodMembership:
    """Point-in-time membership from inclusion/exclusion periods (Dhan index_membership_periods.csv)."""

    def __init__(self, periods_csv=PERIODS_CSV, indices=("Nifty 500", "Nifty Smallcap 250")):
        p = pd.read_csv(periods_csv)
        p["in_date"] = pd.to_datetime(p["in_date"])
        p["out_date"] = pd.to_datetime(p["out_date"])
        self._p = {i: g[["symbol", "in_date", "out_date"]].reset_index(drop=True)
                   for i, g in p.groupby("index") if i in indices}

    def themes(self):
        return list(self._p)

    def members(self, theme, date) -> set:
        g = self._p.get(theme)
        if g is None:
            return set()
        d = pd.Timestamp(date)
        m = (g["in_date"] <= d) & (g["out_date"].isna() | (d < g["out_date"]))
        return set(g.loc[m, "symbol"])

    def tier_of(self, theme):
        return "B-PIT"


class CompositeMembership:
    """Point-in-time where available, otherwise current snapshot (tier recorded per theme)."""

    def __init__(self, snapshot: SnapshotMembership, pit: PeriodMembership | None = None):
        self.snapshot, self.pit = snapshot, pit

    def members(self, theme, date) -> set:
        if self.pit is not None and theme in self.pit.themes():
            return self.pit.members(theme, date)
        return self.snapshot.members(theme, date)

    def tier_of(self, theme):
        return "B-PIT" if (self.pit is not None and theme in self.pit.themes()) else "A"


class DictMembership:
    """Explicit membership (used in tests): {theme: set(symbols)}."""
    tier = "T"

    def __init__(self, d):
        self._d = {k: set(v) for k, v in d.items()}

    def members(self, theme, date=None):
        return self._d.get(theme, set())

    def tier_of(self, theme):
        return "T"
