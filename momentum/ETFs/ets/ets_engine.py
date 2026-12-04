"""
ets_engine.py -- monthly-signal / delta-trade simulator for the ETF-Theme Stock Sleeve (spec v1.0).

Timing (spec A5)
  * Signals use the weekly ranking records (last weekly record of a month = the monthly signal;
    this is the closest the cache gets to "last trading day of the month").
  * Orders fill at the NEXT trading day's close.  No signal ever uses a price after its own date.
Risk (spec A6)
  * Weekly: exits from the existing Sharpe-engine rules; stocks sold mid-month are not replaced
    until the next monthly rebalance.
  * Regime = NIFTY 500 vs its 50-day EMA, checked every signal week.
      R1: BEAR -> no new buys / no monthly rebalance; incumbents run until an exit rule fires.
      R2: two consecutive BEAR weeks -> liquidate; re-enter at the next monthly rebalance when BULL.
Costs: COST_ONE_WAY of traded notional (+ FEE_PER_LEG), drift trades < DRIFT_SKIP of NAV skipped,
cash earns CASH_YIELD p.a. compounded on calendar days.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

import ets_core as core

START_EQUITY = 1_000_000.0


@dataclass
class RunResult:
    label: str
    nav: pd.Series
    trades: pd.DataFrame
    monthly: pd.DataFrame
    exits: pd.DataFrame
    meta: dict = field(default_factory=dict)


class Book:
    """Cash + holdings with next-close execution, cost model and daily marking."""

    def __init__(self, cfg, start_equity=START_EQUITY):
        self.cfg = cfg
        self.cash = float(start_equity)
        self.shares: dict[str, float] = {}
        self.entry: dict[str, pd.Timestamp] = {}
        self.trades: list[dict] = []

    def value(self, P: pd.Series) -> float:
        v = self.cash
        for t, n in self.shares.items():
            p = P.get(t, np.nan)
            if p == p:
                v += n * p
        return v

    def accrue(self, d0, d1):
        if d0 is not None:
            self.cash *= (1.0 + self.cfg["CASH_YIELD"]) ** ((d1 - d0).days / 365.0)

    def _sell(self, day, t, P, n, reason, theme=None):
        p = P.get(t, np.nan)
        if not (p == p) or p <= 0 or n <= 0:
            return 0.0
        n = min(n, self.shares.get(t, 0.0))
        val = n * p
        cost = self.cfg["COST_ONE_WAY"] * val + self.cfg["FEE_PER_LEG"]
        self.cash += val - cost
        left = self.shares.get(t, 0.0) - n
        if left <= 1e-9:
            self.shares.pop(t, None)
            self.entry.pop(t, None)
        else:
            self.shares[t] = left
        self.trades.append(dict(date=day, ticker=t, side="SELL", shares=n, price=p, value=val, cost=cost,
                                reason=reason, theme=theme))
        return val

    def _buy(self, day, t, P, val, reason, theme=None):
        p = P.get(t, np.nan)
        if not (p == p) or p <= 0 or val <= 0:
            return 0.0
        cost = self.cfg["COST_ONE_WAY"] * val + self.cfg["FEE_PER_LEG"]
        self.cash -= val + cost
        new = t not in self.shares
        self.shares[t] = self.shares.get(t, 0.0) + val / p
        if new:
            self.entry[t] = day
        self.trades.append(dict(date=day, ticker=t, side="BUY", shares=val / p, price=p, value=val, cost=cost,
                                reason=reason, theme=theme))
        return val

    def execute(self, day, P: pd.Series, order: dict, n_slots: int):
        """order: {'sell': {ticker: reason}, 'targets': list|None, 'theme_of': dict, 'full_replace': bool}"""
        cfg = self.cfg
        nav0 = self.value(P)
        for t, reason in order.get("sell", {}).items():
            if t in self.shares:
                self._sell(day, t, P, self.shares[t], reason)
        targets = order.get("targets")
        if targets is None:
            return
        theme_of = order.get("theme_of", {})
        tv = nav0 / n_slots
        if order.get("full_replace"):
            for t in list(self.shares):
                self._sell(day, t, P, self.shares[t], "REPLACE")
        buys = {}
        for t in targets:
            p = P.get(t, np.nan)
            if not (p == p) or p <= 0:
                continue
            cur = self.shares.get(t, 0.0) * p
            delta = tv - cur
            if t in self.shares and abs(delta) < cfg["DRIFT_SKIP"] * nav0:
                continue
            if delta < 0:
                self._sell(day, t, P, -delta / p, "TRIM", theme_of.get(t))
            else:
                buys[t] = delta
        need = sum(buys.values()) * (1 + cfg["COST_ONE_WAY"]) + cfg["FEE_PER_LEG"] * len(buys)
        scale = min(1.0, self.cash / need) if need > 0 else 1.0
        for t, v in buys.items():
            self._buy(day, t, P, v * scale, "ENTRY" if t not in self.shares else "ADD", theme_of.get(t))


def _month_flags(dates):
    return [(i == len(dates) - 1) or (dates[i].year, dates[i].month) != (dates[i + 1].year, dates[i + 1].month)
            for i in range(len(dates))]


def run_sleeve(sd, cfg, mode="theme", theme_px=None, meta=None, membership=None, pool_fn=None,
               start=None, end=None, full_replace=False, label="ETS", n_slots=None, progress=False):
    """
    mode 'theme'  : the ETS strategy (theme_px, meta, membership required)
    mode 'pool'   : unconstrained baselines; pool_fn(date, stock_df) -> set of stocks (B1: all, B1b: Nifty 500)
    """
    px = sd.prices
    days = px.index
    ema = sd.nifty.ewm(span=cfg["REGIME_EMA"], adjust=False).mean()
    recs = [r for r in sd.records if (start is None or r["date"] >= pd.Timestamp(start))
            and (end is None or r["date"] <= pd.Timestamp(end))]
    flags = _month_flags([r["date"] for r in recs])
    month_flag = {r["date"]: f for r, f in zip(recs, flags)}
    rec_by = {r["date"]: r for r in recs}
    n_slots = n_slots or cfg["N"]

    first_sig = next(r["date"] for r, f in zip(recs, flags) if f)
    book = Book(cfg)
    pending: dict[pd.Timestamp, dict] = {}
    nav_rows, monthly_rows, exit_rows = [], [], []
    bear_streak = 0
    prev_day = None
    last_day = days[-1] if end is None else days[days <= pd.Timestamp(end) + pd.Timedelta(days=10)][-1]
    start_pos = days.searchsorted(first_sig)

    for day in days[start_pos:]:
        if day > last_day:
            break
        P = px.loc[day]
        book.accrue(prev_day, day)
        if day in pending:
            book.execute(day, P, pending.pop(day), n_slots)
        nav_rows.append((day, book.value(P), len(book.shares)))
        prev_day = day

        if day not in rec_by:
            continue
        rec = rec_by[day]
        df = rec["df"]
        risk_on = bool(sd.nifty.loc[day] > ema.loc[day])
        bear_streak = 0 if risk_on else bear_streak + 1

        # ---- weekly exits (existing engine rules) ----
        sells = {}
        for t in list(book.shares):
            row = df.loc[t] if t in df.index else None
            reason = core.exit_reason(row, (day - book.entry[t]).days, cfg)
            if reason:
                sells[t] = reason
                exit_rows.append(dict(date=day, ticker=t, reason=reason))
        order = {"sell": dict(sells), "targets": None}
        liquidate = cfg["REGIME_RULE"] == "R2" and bear_streak >= 2 and bool(book.shares)
        if liquidate:
            for t in book.shares:
                sells.setdefault(t, "REGIME_R2")
            order["sell"] = dict(sells)

        mrow = None
        if month_flag[day]:
            mrow = dict(date=day, regime="BULL" if risk_on else "BEAR", held_before=len(book.shares))
            if risk_on and not liquidate:
                held = {t: book.entry[t] for t in book.shares if t not in sells}
                if mode == "theme":
                    scores = core.theme_scores(theme_px.loc[:day], cfg)
                    ranked = core.ranked_themes(scores, meta)
                    sel = core.select_portfolio(df, px.loc[day], held, cfg, ranked=ranked, meta=meta,
                                                members_fn=lambda th: membership.members(th, day),
                                                exclude=set(sells))
                    mrow["themes"] = "|".join(sel.diag.get("themes_new", []))
                else:
                    sel = core.select_portfolio(df, px.loc[day], held, cfg, fixed_pool=pool_fn(day, df),
                                                exclude=set(sells))
                order["targets"] = sel.targets
                order["theme_of"] = sel.theme_of
                order["full_replace"] = full_replace
                for t in held:
                    if t not in sel.targets:
                        order["sell"][t] = f"DROP:{sel.dropped.get(t, 'not_selected')}"
                mrow.update(n_targets=len(sel.targets), n_new=len(sel.new), n_kept=len(sel.kept),
                            pool_new=sel.diag.get("pool_new"), pool_keep=sel.diag.get("pool_keep"),
                            eligible_total=sel.diag.get("eligible_total"), flag=sel.diag.get("flag", ""),
                            widened=sel.diag.get("widened", False),
                            max_theme_share=(max(sel.diag.get("theme_counts", {}).values(), default=0)
                                             / max(1, len(sel.targets))))
            monthly_rows.append(mrow)

        if order["sell"] or order["targets"] is not None:
            pos = days.searchsorted(day, side="right")
            if pos < len(days) and days[pos] <= last_day:
                pending[days[pos]] = order

    nav = pd.Series({d: v for d, v, _ in nav_rows}, name=label)
    held_n = pd.Series({d: n for d, _, n in nav_rows}, name="n_held")
    trades = pd.DataFrame(book.trades)
    return RunResult(label=label, nav=nav, trades=trades, monthly=pd.DataFrame(monthly_rows),
                     exits=pd.DataFrame(exit_rows),
                     meta={"held_n": held_n, "final_holdings": dict(book.shares), "mode": mode})


def run_theme_basket(sd, cfg, theme_px, meta, start=None, end=None, label="B3_theme_basket"):
    """B3: equal-weight the K selected themes, rebalanced monthly (same timing, regime R1, same costs)."""
    days = theme_px.dropna(how="all").index
    px = theme_px.reindex(days).ffill()
    nifty = sd.nifty
    ema = nifty.ewm(span=cfg["REGIME_EMA"], adjust=False).mean()
    recs = [r["date"] for r in sd.records if (start is None or r["date"] >= pd.Timestamp(start))
            and (end is None or r["date"] <= pd.Timestamp(end))]
    flags = _month_flags(recs)
    first_sig = next(d for d, f in zip(recs, flags) if f)
    book = Book(cfg)
    pending = {}
    rows = []
    prev = None
    month_flag = dict(zip(recs, flags))
    for day in days[days.searchsorted(first_sig):]:
        P = px.loc[day]
        book.accrue(prev, day)
        if day in pending:
            book.execute(day, P, pending.pop(day), cfg["K_THEMES"])
        rows.append((day, book.value(P)))
        prev = day
        if day in month_flag and month_flag[day] and nifty.loc[day] > ema.loc[day]:
            scores = core.theme_scores(theme_px.loc[:day], cfg)
            top = core.ranked_themes(scores, meta)[:cfg["K_THEMES"]]
            pos = days.searchsorted(day, side="right")
            if pos < len(days):
                pending[days[pos]] = {"sell": {t: "DROP" for t in book.shares if t not in top},
                                      "targets": top, "theme_of": {}}
    return RunResult(label, pd.Series(dict(rows), name=label), pd.DataFrame(book.trades), pd.DataFrame(),
                     pd.DataFrame())


def buy_hold_index(series: pd.Series, start, end, label="B0_NIFTY500") -> pd.Series:
    s = series.loc[pd.Timestamp(start):pd.Timestamp(end)].dropna()
    return (s / s.iloc[0] * START_EQUITY).rename(label)


# --------------------------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------------------------
def perf(nav: pd.Series, bench: pd.Series | None = None, rf_annual=0.06, trades: pd.DataFrame | None = None) -> dict:
    nav = nav.dropna()
    r = nav.pct_change().dropna()
    yrs = max((nav.index[-1] - nav.index[0]).days / 365.25, 1e-9)
    cagr = (nav.iloc[-1] / nav.iloc[0]) ** (1 / yrs) - 1
    vol = r.std() * np.sqrt(252)
    rf_d = (1 + rf_annual) ** (1 / 252) - 1
    sharpe = (r.mean() - rf_d) / r.std() * np.sqrt(252) if r.std() > 0 else np.nan
    dn = r[r < rf_d] - rf_d
    sortino = (r.mean() - rf_d) / np.sqrt((dn ** 2).mean()) * np.sqrt(252) if len(dn) else np.nan
    dd = (nav / nav.cummax() - 1).min()
    out = {"CAGR%": cagr * 100, "Vol%": vol * 100, "Sharpe": sharpe, "Sortino": sortino, "MaxDD%": dd * 100,
           "Calmar": cagr / abs(dd) if dd < 0 else np.nan, "Years": yrs, "Final": nav.iloc[-1]}
    if bench is not None:
        b = bench.reindex(nav.index).ffill().pct_change().dropna()
        ex = (r - b).dropna()
        out["IR_vs_bench"] = ex.mean() / ex.std() * np.sqrt(252) if ex.std() > 0 else np.nan
    if trades is not None and len(trades):
        avg_nav = nav.mean()
        out["AnnTurnover(x)"] = trades["value"].sum() / yrs / avg_nav
        out["CostDrag%/yr"] = trades["cost"].sum() / yrs / avg_nav * 100
        out["Trades"] = len(trades)
    return out
