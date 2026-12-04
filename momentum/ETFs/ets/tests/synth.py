"""Synthetic fixtures for ETS tests: a tiny deterministic market with themes, stocks and weekly rankings."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ets_core as core          # noqa: E402
import ets_data as D             # noqa: E402

CFG = core.load_config()


def make_market(n_days=700, n_stocks=60, seed=1, bear_from=None, bear_to=None):
    """Business-day market. Stock i drifts with rate rising in i; weekly (Friday) ranking records.
    Returns StockData, theme_px, meta, membership."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2016-01-04", periods=n_days)
    names = [f"S{i:02d}" for i in range(n_stocks)]
    drift = np.linspace(-0.0002, 0.0012, n_stocks)
    rets = rng.normal(drift, 0.01, size=(n_days, n_stocks))
    px = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=days, columns=names)
    nif = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0.0004, 0.006, n_days))), index=days)
    if bear_from is not None:
        i0, i1 = days.searchsorted(pd.Timestamp(bear_from)), days.searchsorted(pd.Timestamp(bear_to))
        nif.iloc[i0:i1] = nif.iloc[i0] * np.exp(-0.002 * np.arange(1, i1 - i0 + 1))
        nif.iloc[i1:] = nif.iloc[i1 - 1] * np.exp(0.0015 * np.arange(1, n_days - i1 + 1))

    fridays = [d for d in days if d.weekday() == 4]
    recs = []
    for k, d in enumerate(fridays):
        pos = days.get_loc(d)
        if pos < 300:
            continue
        look = px.iloc[pos - 126:pos + 1]
        mom = (look.iloc[-1] / look.iloc[0] - 1)
        comp = (mom - mom.mean()) / mom.std() * 0.6 + 1.0
        hi = px.iloc[max(0, pos - 251):pos + 1].max()
        pct52 = (px.iloc[pos] / hi - 1) * 100
        rank = comp.rank(ascending=False, method="first")
        df = pd.DataFrame({"RANK": rank, "COMPOSITE": comp, "PCT_FROM_52H": pct52,
                           "REL_52H_DD": pct52 - 0.0, "MCAP_ELIGIBLE": True,
                           "RES_MOM": (comp - 1.0) * 2.0, "VOL": 0.3}, index=names)
        recs.append({"i": k, "date": d, "regime_score": 0.6, "df": df})
    sd = D.StockData(px, nif, recs, [r["date"] for r in recs])

    # themes: A (sector) = S00..S29, B (sector, other family) = S20..S44, M (broad) = S00..S59, C (sector) = S45..S59
    memb = {"THEME_A": names[0:30], "THEME_B": names[20:45], "THEME_C": names[45:60], "BROAD_X": names}
    meta = pd.DataFrame({"index_type": ["SECTOR", "SECTOR", "SECTOR", "BROAD"],
                         "family": ["FA", "FB", "FC", "BROAD_LARGE"]},
                        index=["THEME_A", "THEME_B", "THEME_C", "BROAD_X"])
    tdays = pd.bdate_range("2015-01-05", periods=n_days + 250)
    tp = {}
    for j, th in enumerate(meta.index):
        r = np.random.default_rng(100 + j).normal(0.0003 * (j + 1), 0.008, len(tdays))
        tp[th] = pd.Series(100 * np.exp(np.cumsum(r)), index=tdays)
    theme_px = pd.DataFrame(tp)
    return sd, theme_px, meta, D.DictMembership(memb)
