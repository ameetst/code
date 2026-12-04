"""
pull_index_history.py -- Phase 3 data step: download daily index history from Dhan for every selectable theme.

Read-only API use (daily history endpoint only) through the existing `dhandata` package, which handles
authentication and rate limiting. No credential file is read or printed by this script.

Writes
  data/index_prices/<dhan index name>.csv     raw OHLCV per index
  data/theme_index_close.csv                  close prices, date x theme (theme = tracked_index name)
  data/index_coverage.csv                     coverage and hygiene report per theme
"""
import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from dhandata.historical import get_index_history_df    # noqa: E402

FROM, TO = "2016-08-29", (dt.date.today() + dt.timedelta(days=1)).isoformat()
OUT = HERE / "data"
(OUT / "index_prices").mkdir(parents=True, exist_ok=True)

fam = pd.read_csv(HERE / "index_family.csv")
need = fam[fam["constituent_status"].astype(str).str.startswith("READY")
           & (fam["dhan_index_found"] == "YES")].copy()
names = sorted(set(need["dhan_index_name"]) | {"NIFTY 500"})      # NIFTY 500 also used as a consistency check
print(f"{len(names)} Dhan index series to pull, {FROM} .. {TO}")

raw, errors = {}, {}
for i, n in enumerate(names, 1):
    try:
        df = get_index_history_df(n, FROM, TO)
        if df.empty:
            errors[n] = "empty"
        else:
            raw[n] = df
            df.to_csv(OUT / "index_prices" / (n.replace("/", "_").replace(" ", "_") + ".csv"))
    except Exception as e:                                         # report the type + short text only
        errors[n] = f"{type(e).__name__}: {str(e)[:120]}"
    if i % 10 == 0:
        print(f"  {i}/{len(names)} done")

close = pd.DataFrame({n: df["close"] for n, df in raw.items()})
close.index = pd.to_datetime(close.index)
close = close.sort_index()
# theme-name columns: one theme can map to one Dhan series (several themes never share a series here)
col = {}
for _, r in need.iterrows():
    if r["dhan_index_name"] in close.columns:
        col[r["tracked_index"]] = r["dhan_index_name"]
theme_close = pd.DataFrame({t: close[d] for t, d in col.items()})
theme_close.to_csv(OUT / "theme_index_close.csv")

rows = []
for t, d in col.items():
    s = theme_close[t].dropna()
    lr = np.log(s.where(s > 0)).diff().abs()
    gaps = s.index.to_series().diff().dt.days
    rows.append({"theme": t, "dhan_name": d, "first": s.index[0].date(), "last": s.index[-1].date(),
                 "rows": len(s), "max_gap_days": int(gaps.max()) if len(gaps) > 1 else 0,
                 "max_abs_logret": float(lr.max()), "nonpositive": int((s <= 0).sum()),
                 "dup_dates": int(raw[d].index.duplicated().sum())})
cov = pd.DataFrame(rows).sort_values("first")
cov.to_csv(OUT / "index_coverage.csv", index=False)
print(f"\npulled {len(raw)}/{len(names)}; errors: {len(errors)}")
for k, v in errors.items():
    print("  ERR", k, v)
pd.set_option("display.width", 200, "display.max_rows", 200)
print(cov.to_string(index=False))
