"""
fully_invested_test.py - what if the portfolio is fully invested whenever the regime score >= entry
threshold (0.40), with no new buys below it? Replays the ranking cache (RANK_CACHE env var picks it).
Read-only with respect to live files.
"""
import os
import numpy as np
import pandas as pd
import sweep_replay as sr

VARIANTS = [
    ("Live (holdings scale with score)",        dict()),
    ("All slots filled, live sizing",            dict(all_slots=True)),
    ("100% invested, all slots (cap 1/max_n)",   dict(all_slots=True, full_cap=sr.MAX_WT)),
    ("100% invested, live name count (no cap)",  dict(full_cap=1.0)),
]

cache = sr.load_cache()
assert len(cache["prepared"]) == cache["total"], "cache incomplete"
years_idx = pd.DatetimeIndex(cache["dates"][1:len(cache["prepared"]) + 1])
rows, curves = [], {}
for label, kw in VARIANTS:
    sim = sr.simulate(cache, sr.LIVE_BUFFER, sr.LIVE_LOCK, **kw)
    m = sr.metrics(cache, sim)
    on = sim["allowed"]
    rows.append({"variant": label, "CAGR %": m["cagr"] * 100, "MaxDD %": m["mdd"] * 100, "Vol %": m["vol"] * 100,
                 "Sharpe": m["sharpe"], "NAV (100=start)": m["nav"], "avg invested %": sim["invested"].mean() * 100,
                 "invested % when >=thr": sim["invested"][on].mean() * 100,
                 "avg names": m["avg_held"], "turnover %/wk": m["avg_turnover_pct"]})
    curves[label] = pd.Series(np.concatenate([[sr.START_EQUITY], sim["equity"]]),
                              index=pd.DatetimeIndex([cache["dates"][0]]).append(years_idx))
curves["NIFTY500"] = pd.Series(np.concatenate([[sr.START_EQUITY], sim["nifty"]]), index=curves[VARIANTS[0][0]].index)

res = pd.DataFrame(rows)
pd.set_option("display.width", 220)
print(f"cache: {os.path.basename(sr.CACHE_DIR)} | max_n {sr.MAX_N}, buffer {sr.LIVE_BUFFER}, rel_dd {sr.LIVE_RELDD}"
      f" | weeks with new buys allowed: {on.sum()}/{len(on)}")
print(res.round(2).to_string(index=False))

yr = pd.DataFrame({k: v.resample("YE").last() for k, v in curves.items()})
first = pd.DataFrame({k: [sr.START_EQUITY] for k in curves}, index=[curves["NIFTY500"].index[0]])
yr = (pd.concat([first, yr]).pct_change().dropna() * 100)
yr.index = yr.index.year
print("\nCalendar-year returns % (first and last years are partial)")
print(yr.round(1).T.to_string())

out = os.path.join(sr.HERE, "fully_invested_" + os.path.basename(sr.CACHE_DIR).replace("ranking_cache_", ""))
os.makedirs(out, exist_ok=True)
res.to_csv(os.path.join(out, "summary.csv"), index=False)
yr.to_csv(os.path.join(out, "yearly_returns.csv"))
pd.DataFrame(curves).to_csv(os.path.join(out, "equity_curves.csv"))
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
fig, (a1, a2) = plt.subplots(2, 1, figsize=(12, 8), sharex=True, gridspec_kw={"height_ratios": [2, 1]})
for k, v in curves.items():
    a1.plot(v.index, v / v.iloc[0] * 100, label=k, lw=1.5, ls="--" if k == "NIFTY500" else "-")
    a2.plot(v.index, (v / v.cummax() - 1) * 100, lw=1, ls="--" if k == "NIFTY500" else "-")
a1.set_yscale("log"); a1.set_ylabel("NAV (log)"); a1.legend(); a1.grid(alpha=0.3)
a2.set_ylabel("Drawdown %"); a2.grid(alpha=0.3)
a1.set_title("Fully invested above regime 0.40 vs live")
fig.tight_layout(); fig.savefig(os.path.join(out, "equity_drawdown.png"), dpi=150)
print("\nsaved ->", out)
