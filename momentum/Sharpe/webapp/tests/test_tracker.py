"""
Tracker tab: follow a stock without buying it. Logic tests use small fake data; the HTTP tests use the real
ranking but point the tracker file at tmp_path (core.tracker reads settings.DATA_DIR at call time), so the
live <UNIVERSE>_tracker.json and every portfolio file are left untouched -- which the tests also check.
"""
import datetime
import json
import re
from types import SimpleNamespace

import pandas as pd
import pytest

from webapp import settings
from webapp.app import create_app
from webapp.core import actions, config_store, dhan_client, rankings, tracker

D = [datetime.date(2026, 12, d) for d in (1, 2, 3, 4, 7)]


# ── pure logic ──────────────────────────────────────────────────────────────────────────────────────

def test_pct_handles_missing_and_bad_inputs():
    assert tracker.pct(110, 100) == pytest.approx(10.0)
    assert tracker.pct(None, 100) is None and tracker.pct(100, None) is None and tracker.pct(100, 0) is None


def test_path_stats_measure_from_the_start_price_after_the_start_date():
    prices = pd.DataFrame({D[0]: [100.0], D[1]: [110.0], D[2]: [99.0], D[3]: [120.0], D[4]: [90.0]}, index=["AAA"])
    s = tracker.path_stats(prices, "AAA", 100.0, D[0].isoformat(), D[4].isoformat())
    assert s["n_closes"] == 4                                           # D[0] (start day) excluded
    assert s["best"] == pytest.approx(20.0) and s["worst"] == pytest.approx(-10.0)
    assert s["max_drop"] == pytest.approx((90 / 120 - 1) * 100)         # peak 120 -> 90
    s = tracker.path_stats(prices, "AAA", 100.0, D[0].isoformat(), D[2].isoformat())
    assert s["n_closes"] == 2 and s["best"] == pytest.approx(10.0)
    assert tracker.path_stats(prices, "AAA", 100.0, D[4].isoformat(), D[4].isoformat())["best"] is None
    assert tracker.path_stats(prices, "ZZZ", 100.0, D[0].isoformat(), D[4].isoformat())["best"] is None


def _fake_bundle(prices, nifty, ranks):
    result = pd.DataFrame({"RANK": ranks})
    return SimpleNamespace(prices_df=prices, nifty=nifty, result=result, dates=list(prices.columns),
                           latest_prices={t: float(prices.loc[t].dropna().iloc[-1]) for t in prices.index},
                           regime_score=0.55, regime_detail={"dynamic_n": 20})


def test_weakest_holding_prefers_unranked_then_the_highest_rank(monkeypatch):
    prices = pd.DataFrame({D[0]: [10.0, 20.0, 30.0, 40.0]}, index=["A", "B", "C", "T"])
    b = _fake_bundle(prices, None, {"A": 5.0, "B": 40.0, "C": float("nan"), "T": 3.0})
    monkeypatch.setattr(actions, "current_holdings", lambda u: {"A": {}, "B": {}, "T": {}})
    assert tracker.weakest_holding(b, "U", exclude="T") == {"ticker": "B", "rank": 40, "start_close": 20.0}
    monkeypatch.setattr(actions, "current_holdings", lambda u: {"A": {}, "B": {}, "C": {}})
    assert tracker.weakest_holding(b, "U")["ticker"] == "C"            # fails a filter: counts as lowest
    monkeypatch.setattr(actions, "current_holdings", lambda u: {"T": {}})
    assert tracker.weakest_holding(b, "U", exclude="T") is None


def test_open_and_closed_metrics(monkeypatch):
    prices = pd.DataFrame({D[0]: [100.0, 50.0], D[1]: [105.0, 50.0], D[2]: [112.0, 55.0]}, index=["T", "H"])
    nifty = pd.Series({D[0]: 1000.0, D[1]: 1010.0, D[2]: 1020.0})
    b = _fake_bundle(prices.loc[:, [D[0]]], nifty.loc[[D[0]]], {"T": 8.0, "H": 25.0})
    monkeypatch.setattr(actions, "current_holdings", lambda u: {"H": {}})
    monkeypatch.setattr(tracker, "snapshot", lambda bundle, cfg, t: [["Rank", "8"]])
    e = tracker.new_entry(b, {}, "U", "T", 101.0, "Dhan", note=" slot full ", today=D[0])
    assert e["status"] == "open" and e["note"] == "slot full" and e["start"]["data_date"] == D[0].isoformat()
    assert e["start"]["nifty_close"] == 1000.0 and e["held"] == {"ticker": "H", "rank": 25, "start_close": 50.0}

    later = _fake_bundle(prices, nifty, {"T": 4.0, "H": 30.0})       # two more closes arrive
    m = tracker.metrics(e, later, {"T": 115.0}, today=D[2])
    assert m["end_price"] == 115.0 and m["ret"] == pytest.approx((115 / 101 - 1) * 100)
    assert m["nifty_ret"] == pytest.approx(2.0) and m["held_ret"] == pytest.approx(10.0)
    assert m["nifty_gap"] == pytest.approx(m["ret"] - 2.0) and m["held_gap"] == pytest.approx(m["ret"] - 10.0)
    assert m["end_rank"] == 4 and m["days"] == 2 and m["best"] == pytest.approx((112 / 101 - 1) * 100)

    tracker.stop_entry(e, later, {}, 112.0, "close", today=D[2])
    assert e["status"] == "closed" and e["stop"]["held_close"] == 55.0 and e["stop"]["nifty_close"] == 1020.0
    frozen = tracker.metrics(e, _fake_bundle(prices * 2, nifty * 2, {"T": 1.0, "H": 1.0}), {"T": 999.0})
    assert frozen["end_price"] == 112.0 and frozen["held_ret"] == pytest.approx(10.0)   # later data ignored
    assert frozen["end_rank"] == 4 and frozen["days"] == 2


def test_unreadable_tracker_file_is_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    tracker.tracker_path("U").write_text("{not json")
    with pytest.raises(tracker.TrackerFileError):
        tracker.load("U")


# ── HTTP, real ranking, tracker file in tmp_path ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def app_ctx():
    cfg = config_store.load_config()
    bundle = rankings.get_bundle(cfg)
    universe = config_store.universe_name(config_store.resolve_file(cfg))
    return {"cfg": cfg, "bundle": bundle, "universe": universe, "client": create_app().test_client()}


@pytest.fixture
def writable(app_ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "READ_ONLY", False)
    monkeypatch.setattr(dhan_client, "refresh_one_live_price", lambda t: {"price": 123.45, "source": "Dhan"})
    return app_ctx


def _live_files_state(universe):
    names = [f"{universe}_{n}.json" for n in ("tradelog", "positions_ledger", "equity_history", "cash_ledger",
                                              "tracker")]
    return {n: ((rankings.DATA_DIR / n).stat().st_mtime if (rankings.DATA_DIR / n).exists() else None) for n in names}


def _a_ranked_ticker(ctx, not_held=True):
    held = set(actions.current_holdings(ctx["universe"]))
    r = ctx["bundle"].result
    return next(t for t in r.index if r.at[t, "RANK"] == r.at[t, "RANK"] and (t not in held or not not_held))


def test_full_rankings_rows_have_a_track_link(app_ctx):
    html = app_ctx["client"].get("/rankings/full/table?top_n=20").data.decode()
    assert len(re.findall(r'class="btn-track" href="/tracker/new/[^"]+"', html)) == 20


def test_nav_has_the_tracker_tab(app_ctx):
    assert re.search(r'<a href="/tracker" class="">Tracker</a>', app_ctx["client"].get("/description").data.decode())


def test_confirm_page_shows_the_snapshot_and_the_held_comparison(writable):
    t = _a_ranked_ticker(writable)
    html = writable["client"].get(f"/tracker/new/{t}").data.decode()
    assert f"Track {t}" in html and "Start tracking" in html
    for label in ("Rank", "Composite", "Blocked"):
        assert f"<td>{label}</td>" in html
    held = tracker.weakest_holding(writable["bundle"], writable["universe"], exclude=t)
    assert (held["ticker"] in html) if held else ("no held-stock comparison" in html)
    assert not tracker.tracker_path(writable["universe"]).exists()      # viewing writes nothing


def test_start_stop_and_repeat_never_touch_the_portfolio_files(writable):
    c, u = writable["client"], writable["universe"]
    before = _live_files_state(u)
    t = _a_ranked_ticker(writable)

    r = c.post("/tracker/start", data={"ticker": t, "note": "no slot"})
    assert r.status_code == 302 and "msg=started" in r.headers["Location"]
    entries = json.loads(tracker.tracker_path(u).read_text())
    assert len(entries) == 1 and entries[0]["ticker"] == t and entries[0]["start"]["price"] == 123.45
    snap = dict(entries[0]["start"]["snapshot"])
    assert snap["Rank"] == str(tracker.current_rank(writable["bundle"], t)) and "Blocked" in snap

    page = c.get(r.headers["Location"]).data.decode()           # the redirect target carries the message
    assert f"Tracking started for {t}" in page and ">Stop</button>" in page

    dup = c.post("/tracker/start", data={"ticker": t}).data.decode()
    assert "already being tracked" in dup and len(json.loads(tracker.tracker_path(u).read_text())) == 1

    eid = entries[0]["id"]
    assert c.post(f"/tracker/{eid}/stop").status_code == 302
    entries = json.loads(tracker.tracker_path(u).read_text())
    assert entries[0]["status"] == "closed" and entries[0]["stop"]["snapshot"]
    detail = c.get(f"/tracker/{eid}").data.decode()
    assert "start vs stop" in detail and "At stop" in detail

    assert c.post("/tracker/start", data={"ticker": t}).status_code == 302      # repeat after stop
    entries = json.loads(tracker.tracker_path(u).read_text())
    assert [e["status"] for e in entries] == ["closed", "open"]
    assert "Stopped" in c.get("/tracker").data.decode()

    assert _live_files_state(u) == before                               # portfolio files untouched


def test_start_falls_back_to_the_last_close(writable, monkeypatch):
    monkeypatch.setattr(dhan_client, "refresh_one_live_price", lambda t: {"price": None, "source": None})
    t = _a_ranked_ticker(writable)
    writable["client"].post("/tracker/start", data={"ticker": t})
    e = json.loads(tracker.tracker_path(writable["universe"]).read_text())[0]
    assert e["start"]["price_src"] == "close"
    assert e["start"]["price"] == pytest.approx(writable["bundle"].latest_prices[t], abs=0.01)


def test_read_only_blocks_start_and_stop(writable, monkeypatch):
    monkeypatch.setattr(settings, "READ_ONLY", True)
    t = _a_ranked_ticker(writable)
    html = writable["client"].post("/tracker/start", data={"ticker": t}).data.decode()
    assert "read-only" in html and not tracker.tracker_path(writable["universe"]).exists()
    html = writable["client"].post("/tracker/abc/stop").data.decode()
    assert "read-only" in html


def test_unknown_ticker_and_entry(writable):
    c = writable["client"]
    assert c.get("/tracker/new/NOSUCHTICKER1").status_code == 404
    assert "not in the current ranking" in c.post("/tracker/start", data={"ticker": "NOSUCHTICKER1"}).data.decode()
    assert c.get("/tracker/doesnotexist").status_code == 404


def test_tracked_stocks_are_invisible_to_the_portfolio(writable):
    """A tracked stock must not show up as a holding anywhere."""
    t = _a_ranked_ticker(writable)
    writable["client"].post("/tracker/start", data={"ticker": t})
    assert t not in actions.current_holdings(writable["universe"])
    all_positions = writable["client"].get("/actions").data.decode().split("<h3>All Positions</h3>")[-1]
    assert f"<td>{t}</td>" not in all_positions
