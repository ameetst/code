"""
Fills the daily NAV entries missing from <UNIVERSE>_equity_history.json after a stretch of days
on which Sharpe.py was not run, using the same return formula Sharpe.py uses for one entry.

    python backfill_nav_gap.py NSEAll --dry-run   # show the rows it would add, write nothing
    python backfill_nav_gap.py NSEAll             # back the file up, add the rows, verify
    python backfill_nav_gap.py NSEAll --replay 2026-11-17   # check the formula against stored rows

For every price column newer than the last entry's `price_date` (and with real prices) it appends
one entry dated that trading day: the quantity-weighted return of the ledger's positions from the
previous price date, plus the idle-cash yield prorated by calendar days since the previous entry,
compounded onto the previous NAV; the benchmark is NIFTY500 over the same window.

It assumes the ledger did not change during the gap and refuses to run if it did (a position
entered after the last stored price date). Run it BEFORE the next Sharpe.py run: that run then
starts from the last backfilled price date instead of recording the whole gap as one step.

Safety: the existing file is copied to <file>.pre_gap_<stamp>.bak first, the new content is written
to a temp file and swapped in atomically, then re-read and checked.
"""
import argparse
import datetime
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

import momentum_lib as ml

HERE = Path(__file__).resolve().parent
LIQUID_YIELD_PA = 0.06        # must match Sharpe.py


def load_ledger(path):
    raw = json.load(open(path))
    ledger = {}
    for t, rec in raw.items():
        ledger[t] = {"entry_date": datetime.date.fromisoformat(rec["entry_date"]),
                     "entry_price": float(rec["entry_price"]),
                     "qty": float(rec["qty"]) if rec.get("qty") is not None else None}
    return ledger


def build_entry(prev, entry_date, price_date, ref_date, ledger, prices_df, col_dates,
                nifty_px, max_n):
    """One equity-history entry, mirroring Sharpe.py's calculation."""
    now_idx = col_dates.index(price_date)
    ref_idx = col_dates.index(ref_date)
    held = list(ledger.keys())
    n_held = len(held)

    def ref_px(t):
        rec = ledger[t]
        if rec["entry_date"] > ref_date and rec["entry_price"] > 0:
            return rec["entry_price"]
        return prices_df.loc[t].iloc[ref_idx]

    qty_known = all(ledger[t]["qty"] is not None for t in held)
    used_qty = False
    avg_stock_ret = 0.0
    if n_held > 0:
        if qty_known:
            v_ref = v_now = 0.0
            for t in held:
                if t in prices_df.index:
                    px_now, px_ref = prices_df.loc[t].iloc[now_idx], ref_px(t)
                    if pd.notna(px_now) and pd.notna(px_ref) and px_ref > 0:
                        v_ref += ledger[t]["qty"] * px_ref
                        v_now += ledger[t]["qty"] * px_now
            avg_stock_ret = (v_now / v_ref - 1.0) if v_ref > 0 else 0.0
            used_qty = bool(v_ref > 0)
        else:
            rets = []
            for t in held:
                if t in prices_df.index:
                    px_now, px_ref = prices_df.loc[t].iloc[now_idx], ref_px(t)
                    if pd.notna(px_now) and pd.notna(px_ref) and px_ref > 0:
                        rets.append(px_now / px_ref - 1.0)
            avg_stock_ret = float(sum(rets) / len(rets)) if rets else 0.0

    prev_date = datetime.date.fromisoformat(prev["date"])
    gap_days = max((entry_date - prev_date).days, 1)
    invested_frac = min(n_held / max_n, 1.0)
    cash_ret = (1.0 - invested_frac) * (LIQUID_YIELD_PA / 365.0) * gap_days
    portfolio_ret = invested_frac * avg_stock_ret + cash_ret

    nd = [d.date() if hasattr(d, "date") else d for d in nifty_px.index]
    def idx_at(dt):
        out = None
        for k, x in enumerate(nd):
            if x <= dt:
                out = k
        return out
    n_now, n_ref = idx_at(price_date), idx_at(ref_date)
    bench_ret = 0.0
    if n_now is not None and n_ref is not None and n_now > n_ref:
        bench_ret = float(nifty_px.iloc[n_now] / nifty_px.iloc[n_ref] - 1.0)

    return {
        "date": entry_date.isoformat(),
        "portfolio_nav": round(prev["portfolio_nav"] * (1.0 + portfolio_ret), 4),
        "benchmark_nav": round(prev["benchmark_nav"] * (1.0 + bench_ret), 4),
        "portfolio_ret": round(portfolio_ret, 6),
        "benchmark_ret": round(bench_ret, 6),
        "n_held": n_held,
        "invested_frac": round(invested_frac, 3),
        "qty_weighted": used_qty,
        "price_date": price_date.isoformat(),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("universe", nargs="?", default="NSEAll")
    ap.add_argument("--dry-run", action="store_true", help="show the new rows, write nothing")
    ap.add_argument("--prices", help="price workbook (default <UNIVERSE>_updated.xlsx here)")
    ap.add_argument("--equity-file", help="equity history json (default <UNIVERSE>_equity_history.json here)")
    ap.add_argument("--ledger", help="positions ledger json (default <UNIVERSE>_positions_ledger.json here)")
    ap.add_argument("--replay", metavar="YYYY-MM-DD",
                    help="read-only check: rebuild every stored entry dated on/after this day from its "
                         "predecessor and compare with the stored values")
    a = ap.parse_args()

    eq_path = Path(a.equity_file) if a.equity_file else HERE / f"{a.universe}_equity_history.json"
    led_path = Path(a.ledger) if a.ledger else HERE / f"{a.universe}_positions_ledger.json"
    px_path = a.prices or str(HERE / f"{a.universe}_updated.xlsx")

    entries = json.load(open(eq_path))
    ledger = load_ledger(led_path)
    cfg = ml.load_config(str(HERE))
    max_n = cfg["max_n"]
    prices_df, nifty_series, _, _ = ml.load_prices(px_path)
    col_dates = [d.date() if hasattr(d, "date") else d for d in prices_df.columns]
    coverage = prices_df.notna().mean().values
    valid = [col_dates[i] for i, c in enumerate(coverage) if c > 0.5]
    nifty_px = nifty_series.dropna()
    print(f"{eq_path.name}: {len(entries)} entries, last date {entries[-1]['date']} "
          f"(price_date {entries[-1].get('price_date')})")
    print(f"ledger: {len(ledger)} positions, qty known for all: "
          f"{all(r['qty'] is not None for r in ledger.values())} | MAX_N {max_n} | "
          f"prices {px_path} through {valid[-1]}")

    # ---- replay mode: formula check against stored rows -------------------------------------
    if a.replay:
        start = a.replay
        worst = 0.0
        print(f"\nreplaying stored entries dated >= {start} (each from its stored predecessor)")
        print(f"{'date':>10} {'price_date':>10} | {'ret stored':>10} {'ret rebuilt':>11} | "
              f"{'bench stored':>12} {'bench rebuilt':>13} | {'NAV stored':>10} {'NAV rebuilt':>11}")
        for i in range(1, len(entries)):
            e, p = entries[i], entries[i - 1]
            if e["date"] < start or not e.get("price_date") or not p.get("price_date"):
                continue
            pdte = datetime.date.fromisoformat(e["price_date"])
            rdte = datetime.date.fromisoformat(p["price_date"])
            if pdte not in col_dates or rdte not in col_dates:
                continue
            r = build_entry(p, datetime.date.fromisoformat(e["date"]), pdte, rdte, ledger,
                            prices_df, col_dates, nifty_px, max_n)
            dret = abs(r["portfolio_ret"] - e["portfolio_ret"]); dben = abs(r["benchmark_ret"] - e["benchmark_ret"])
            worst = max(worst, dret, dben)
            print(f"{e['date']:>10} {e['price_date']:>10} | {e['portfolio_ret']:>10.6f} {r['portfolio_ret']:>11.6f} | "
                  f"{e['benchmark_ret']:>12.6f} {r['benchmark_ret']:>13.6f} | {e['portfolio_nav']:>10.4f} {r['portfolio_nav']:>11.4f}")
        print(f"\nlargest return difference: {worst:.6f}  ({'MATCH' if worst < 5e-5 else 'DOES NOT MATCH'})")
        return 0 if worst < 5e-5 else 1

    # ---- backfill mode -------------------------------------------------------------------------
    last = entries[-1]
    last_pd = datetime.date.fromisoformat(last.get("price_date") or last["date"])
    new_days = [d for d in valid if d > last_pd]
    if not new_days:
        print("\nNo price column newer than the last entry's price_date -- nothing to backfill.")
        return 0
    late = {t: r["entry_date"] for t, r in ledger.items() if r["entry_date"] > last_pd}
    if late:
        print(f"\nREFUSING: ledger positions were entered after {last_pd}: {late}\n"
              f"The ledger changed during the gap, so a constant-holdings backfill would be wrong.")
        return 2
    if any(r["qty"] is None for r in ledger.values()):
        print("\nREFUSING: some ledger positions have no qty, so the return can't be quantity-weighted.")
        return 2
    have_pd = {e.get("price_date") for e in entries}

    rows, prev, ref = [], last, last_pd
    for d in new_days:
        if d.isoformat() in have_pd:
            continue
        row = build_entry(prev, d, d, ref, ledger, prices_df, col_dates, nifty_px, max_n)
        row[ml.NAV_SMA_KEY] = ml.nav_sma(entries + rows + [row])[-1]
        rows.append(row)
        prev, ref = row, d

    print(f"\n{len(rows)} row(s) to add after {last['date']} (NAV {last['portfolio_nav']}, bench {last['benchmark_nav']}):")
    print(f"{'date':>10} {'port_ret':>9} {'bench_ret':>9} {'NAV':>9} {'bench NAV':>9} {'held':>4} {'invested':>8} {'SMA50':>9}")
    for r in rows:
        print(f"{r['date']:>10} {r['portfolio_ret']:>9.6f} {r['benchmark_ret']:>9.6f} {r['portfolio_nav']:>9.4f} "
              f"{r['benchmark_nav']:>9.4f} {r['n_held']:>4} {r['invested_frac']:>8.3f} {str(r[ml.NAV_SMA_KEY]):>9}")
    if a.dry_run:
        print("\n--dry-run: nothing written.")
        return 0

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = eq_path.with_name(f"{eq_path.stem}.pre_gap_{stamp}.bak")
    shutil.copy2(eq_path, bak)
    tmp = eq_path.with_suffix(".tmp")
    new_entries = entries + rows
    with open(tmp, "w") as f:
        json.dump(new_entries, f, indent=2)
    shutil.move(str(tmp), str(eq_path))
    back = json.load(open(eq_path))
    ok = (len(back) == len(entries) + len(rows) and back[:len(entries)] == entries
          and [e["date"] for e in back] == sorted(e["date"] for e in back))
    print(f"\nbackup: {bak.name}\nwrote {len(rows)} row(s); re-read check: {'OK' if ok else 'FAILED -- restore the backup'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
