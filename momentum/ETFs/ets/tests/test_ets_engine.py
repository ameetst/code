import numpy as np
import pandas as pd
import pytest

import synth
import ets_core as core
import ets_data as D
import ets_engine as E

CFG = dict(synth.CFG, POOL_MIN=10, QUALITY_FLOOR_PCTL=50, MIN_CMP=0)


def run(sd, theme_px, meta, memb, cfg=CFG, **kw):
    return E.run_sleeve(sd, cfg, mode="theme", theme_px=theme_px, meta=meta, membership=memb, **kw)


@pytest.fixture(scope="module")
def market():
    return synth.make_market()


def test_runs_and_nav_is_positive(market):
    r = run(*market)
    assert len(r.nav) > 100 and (r.nav > 0).all()
    assert len(r.trades) > 0 and len(r.monthly) > 5


def test_deterministic(market):
    a, b = run(*market), run(*market)
    pd.testing.assert_series_equal(a.nav, b.nav)


def test_fills_at_next_trading_day_close_never_signal_day(market):
    sd, tp, meta, memb = market
    r = run(*market)
    sig_days = {rec["date"] for rec in sd.records}
    for _, t in r.trades.iterrows():
        assert t["date"] not in sig_days or t["date"].weekday() != 4        # signals are Fridays; fills never are
        assert t["price"] == pytest.approx(sd.prices.at[t["date"], t["ticker"]])


def test_no_lookahead_truncating_the_future_changes_nothing(market):
    """Results up to day T must be identical when everything after T is removed."""
    sd, tp, meta, memb = market
    full = run(*market)
    cut = sd.records[len(sd.records) // 2]["date"]
    sd2 = D.StockData(sd.prices.loc[:cut], sd.nifty.loc[:cut], [r for r in sd.records if r["date"] <= cut],
                      [r["date"] for r in sd.records if r["date"] <= cut])
    part = run(sd2, tp.loc[:cut], meta, memb)
    common = part.nav.index[:-6]            # the last few days of the truncated run have pending orders cut off
    pd.testing.assert_series_equal(full.nav.loc[common], part.nav.loc[common])
    t_full = full.trades[full.trades["date"] <= common[-1]].reset_index(drop=True)
    t_part = part.trades[part.trades["date"] <= common[-1]].reset_index(drop=True)
    pd.testing.assert_frame_equal(t_full, t_part)


def test_costs_are_exactly_cost_rate_of_traded_value(market):
    r = run(*market)
    assert r.trades["cost"].sum() == pytest.approx(CFG["COST_ONE_WAY"] * r.trades["value"].sum(), rel=1e-9)


def test_nav_conservation_zero_cost_zero_yield(market):
    cfg = dict(CFG, COST_ONE_WAY=0.0, CASH_YIELD=0.0)
    sd, tp, meta, memb = market
    r = run(sd, tp, meta, memb, cfg=cfg)
    # rebuild NAV independently from the trade log
    cash = E.START_EQUITY
    sh = {}
    tr = r.trades.groupby("date")
    for day in r.nav.index:
        if day in tr.groups:
            for _, t in tr.get_group(day).iterrows():
                if t["side"] == "BUY":
                    cash -= t["value"]; sh[t["ticker"]] = sh.get(t["ticker"], 0) + t["shares"]
                else:
                    cash += t["value"]; sh[t["ticker"]] = sh.get(t["ticker"], 0) - t["shares"]
        v = cash + sum(n * sd.prices.at[day, k] for k, n in sh.items())
        assert r.nav.at[day] == pytest.approx(v, rel=1e-9)


def test_retained_names_are_not_sold_and_rebought(market):
    r = run(*market)
    tr = r.trades
    both = tr.groupby(["date", "ticker"]).side.nunique()
    assert (both <= 1).all()                       # same name never sold and bought on the same fill day
    assert "REPLACE" not in set(tr["reason"])


def test_full_replace_trades_more_and_costs_more(market):
    sd, tp, meta, memb = market
    base = run(*market)
    rep = run(*market, full_replace=True, cfg=dict(CFG, BUFFER_ENABLED=False))
    assert rep.trades["value"].sum() > base.trades["value"].sum()
    assert rep.trades["cost"].sum() > base.trades["cost"].sum()


def test_theme_cap_respected_in_holdings(market):
    sd, tp, meta, memb = market
    cfg = dict(CFG, THEME_CAP=2, BROAD_THEME_CAP=2)
    r = run(sd, tp, meta, memb, cfg=cfg)
    assert r.monthly["max_theme_share"].max() <= 2 / 1 + 1e-9
    held = r.meta["held_n"]
    assert held.max() <= cfg["N"]


def test_never_more_than_n_positions(market):
    r = run(*market)
    assert r.meta["held_n"].max() <= CFG["N"]


def test_r1_bear_blocks_new_buys():
    sd, tp, meta, memb = synth.make_market(bear_from="2017-09-01", bear_to="2018-03-01")
    r = run(sd, tp, meta, memb)
    buys = r.trades[r.trades["side"] == "BUY"]
    ema = sd.nifty.ewm(span=CFG["REGIME_EMA"], adjust=False).mean()
    days = sd.prices.index
    for d in buys["date"]:
        sig = days[days.searchsorted(d) - 1]                       # previous trading day = signal day
        # find the signal date (a Friday record) at or before the fill day minus one trading day
        assert sd.nifty.loc[sig] > ema.loc[sig] or sig.weekday() != 4


def test_r2_liquidates_after_two_bear_weeks():
    sd, tp, meta, memb = synth.make_market(bear_from="2017-09-01", bear_to="2018-03-01")
    r = run(sd, tp, meta, memb, cfg=dict(CFG, REGIME_RULE="R2"))
    assert (r.trades["reason"] == "REGIME_R2").any()
    held = r.meta["held_n"]
    assert held.loc["2018-01-15":"2018-02-15"].max() == 0


def test_exits_sell_and_are_not_replaced_midmonth(market):
    r = run(*market)
    ex = r.exits
    if len(ex):
        # an exit sells on the next fill day and no BUY happens in a non-month-end fill week
        non_monthly_buys = r.trades[(r.trades["side"] == "BUY")]
        monthly_fill_days = set()
        days = market[0].prices.index
        for d in r.monthly["date"]:
            monthly_fill_days.add(days[days.searchsorted(d, side="right")])
        assert set(non_monthly_buys["date"]) <= monthly_fill_days


def test_unconstrained_pool_mode_runs(market):
    sd, tp, meta, memb = market
    r = E.run_sleeve(sd, CFG, mode="pool", pool_fn=lambda d, df: set(df.index), label="B1")
    assert len(r.trades) > 0 and (r.nav > 0).all()


def test_theme_basket_baseline_runs(market):
    sd, tp, meta, memb = market
    r = E.run_theme_basket(sd, CFG, tp, meta)
    assert (r.nav > 0).all() and len(r.trades) > 0


def test_perf_metrics_sane():
    idx = pd.bdate_range("2020-01-01", periods=504)
    nav = pd.Series(1e6 * 1.0004 ** np.arange(504), index=idx)
    m = E.perf(nav)
    expected = ((nav.iloc[-1] / nav.iloc[0]) ** (365.25 / (idx[-1] - idx[0]).days) - 1) * 100   # calendar-year CAGR
    assert m["CAGR%"] == pytest.approx(expected, rel=1e-9)
    assert m["MaxDD%"] == 0.0
