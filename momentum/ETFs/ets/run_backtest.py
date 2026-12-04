"""
run_backtest.py -- runs the ETS sleeve and baselines B0, B1, B1b, B3, B4 with one command.

    python run_backtest.py --theme-source etf-proxy --tag smoke
    python run_backtest.py --theme-source file --theme-file themes_index.parquet --tag tierA

Output goes to ets/results/<timestamp>_<tag>/ (never to any live file).

IMPORTANT: --theme-source etf-proxy builds theme prices from ETFs. Early years then have very few
themes (14 at Jan-2018 vs 60 today), so that run exercises the harness only and is NOT evidence.
Evidence needs index price series (Phase 3/4) and point-in-time membership (Tier B/C).
"""
import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ets_core as core           # noqa: E402
import ets_data as D              # noqa: E402
import ets_engine as E            # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme-source", choices=["etf-proxy", "file"], default="etf-proxy")
    ap.add_argument("--theme-file", default=None)
    ap.add_argument("--tag", default="run")
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--regime", choices=["R1", "R2"], default=None)
    a = ap.parse_args()

    cfg = core.load_config()
    if a.regime:
        cfg["REGIME_RULE"] = a.regime
    sd = D.StockData.from_cache()
    meta = D.theme_meta()
    snap = D.SnapshotMembership(meta)
    memb = D.CompositeMembership(snap, D.PeriodMembership())
    if a.theme_source == "file":
        tp = D.load_theme_prices(a.theme_file)
    else:
        tp = D.clean_theme_prices(D.etf_proxy_theme_prices(meta), cfg["HYGIENE_MAX_LOGRET"])
    meta = meta.loc[[t for t in meta.index if t in tp.columns and t in snap.themes()]]
    print(f"themes with prices+members: {len(meta)}; stock records {len(sd.records)}; "
          f"{sd.records[0]['date'].date()} .. {sd.records[-1]['date'].date()}")

    nifty500_pit = D.PeriodMembership(indices=("Nifty 500",))
    runs = {}
    runs["ETS"] = E.run_sleeve(sd, cfg, "theme", tp, meta, memb, start=a.start, end=a.end, label="ETS")
    runs["B1_unconstrained"] = E.run_sleeve(sd, cfg, "pool", pool_fn=lambda d, df: set(df.index),
                                            start=a.start, end=a.end, label="B1_unconstrained")
    runs["B1b_nifty500_pit"] = E.run_sleeve(sd, cfg, "pool", pool_fn=lambda d, df: nifty500_pit.members("Nifty 500", d),
                                            start=a.start, end=a.end, label="B1b_nifty500_pit")
    runs["B4_full_replace"] = E.run_sleeve(sd, dict(cfg, BUFFER_ENABLED=False), "theme", tp, meta, memb,
                                           start=a.start, end=a.end, full_replace=True, label="B4_full_replace")
    runs["B3_theme_basket"] = E.run_theme_basket(sd, cfg, tp, meta, start=a.start, end=a.end)

    t0 = max(r.nav.index[0] for r in runs.values())
    t1 = min(r.nav.index[-1] for r in runs.values())
    b0 = E.buy_hold_index(sd.nifty, t0, t1)
    rows = {}
    for k, r in runs.items():
        nav = r.nav.loc[t0:t1]
        rows[k] = E.perf(nav / nav.iloc[0] * E.START_EQUITY, bench=b0, trades=r.trades)
    rows["B0_NIFTY500"] = E.perf(b0)
    summary = pd.DataFrame(rows).T
    pd.set_option("display.width", 220, "display.float_format", lambda v: f"{v:,.2f}")
    print(f"\nWindow {t0.date()} .. {t1.date()}  (costs {cfg['COST_ONE_WAY']*100:.2f}% one-way, regime {cfg['REGIME_RULE']})")
    print(summary.to_string())

    out = HERE / "results" / f"{dt.datetime.now():%Y-%m-%d_%H-%M-%S}_{a.tag}"
    out.mkdir(parents=True, exist_ok=True)
    summary.to_csv(out / "summary.csv")
    pd.DataFrame({k: r.nav for k, r in runs.items()} | {"B0_NIFTY500": b0}).to_csv(out / "nav.csv")
    for k, r in runs.items():
        if len(r.trades):
            r.trades.to_csv(out / f"trades_{k}.csv", index=False)
        if len(r.monthly):
            r.monthly.to_csv(out / f"monthly_{k}.csv", index=False)
    (out / "config_used.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    (out / "README.txt").write_text(
        f"theme-source={a.theme_source}; membership tiers: PIT for Nifty 500 / Smallcap 250, current snapshot "
        f"(Tier A, biased) for all other themes.\nSMOKE/TIER-A RUNS ARE NOT EVIDENCE (see run_backtest.py docstring).\n",
        encoding="utf-8")
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
