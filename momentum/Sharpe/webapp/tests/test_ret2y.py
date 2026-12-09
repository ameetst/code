"""
2-year return (display only): Sharpe.py fills a small price cache (RET2Y_cache.json) once per ticker
and writes RET_2Y / RET_2Y_NOTE to the CALCS sheet; the dashboards only read that sheet and show
"2Y Ret" after Beta (before the Blocked column).
"""
import datetime
import re

import numpy as np
import openpyxl
import pandas as pd
import pytest

import momentum_lib as ml

D = datetime.date
WB_START = D(2025, 10, 31)
LAST = D(2026, 12, 4)                       # a Friday
ANCHOR = ml.ret2y_anchor_date(LAST)         # 2024-12-04, a Wednesday


def _series(*pairs):
    return pd.Series({D.fromisoformat(d): v for d, v in pairs})


def _fetcher(history, calls=None):
    """Mimics Dhan: only bars inside [from, to) come back; unknown symbols are 'unmatched'."""
    def fetch(symbols, from_date, to_date):
        if calls is not None:
            calls.append((list(symbols), from_date, to_date))
        lo, hi = D.fromisoformat(from_date), D.fromisoformat(to_date)
        data = {s: history[s][[lo <= d < hi for d in history[s].index]] for s in symbols if s in history}
        return data, [s for s in symbols if s not in history], {}
    return fetch


COLS = (WB_START, D(2026, 11, 30), LAST)


def _prices(rows, cols=COLS):
    return pd.DataFrame({t: dict(zip(cols, v)) for t, v in rows.items()}).T


def _table(history, rows, last=LAST, cols=COLS):
    cache = {}
    anchor = ml.ret2y_anchor_date(last)
    ml.update_ret2y_cache(cache, list(rows), _fetcher(history), anchor, WB_START,
                          today=D(2026, 12, 7), log=lambda *_: None)
    return ml.compute_ret2y_table(_prices(rows, cols), list(rows), cache, anchor), cache


def test_anchor_is_the_same_calendar_date_two_years_back_and_handles_29_feb():
    assert ml.ret2y_anchor_date(D(2026, 12, 4)) == D(2024, 12, 4)
    assert ml.ret2y_anchor_date(pd.Timestamp("2028-02-29")) == D(2026, 2, 28)


def test_return_uses_the_close_on_the_anchor_date_and_the_last_close():
    hist = {"AAA": _series(("2024-12-03", 90.0), ("2024-12-04", 100.0), ("2024-12-05", 105.0), ("2025-06-02", 120.0))}
    t, _ = _table(hist, {"AAA": [110.0, 190.0, 200.0]})
    assert t.loc["AAA", "RET_2Y"] == pytest.approx(100.0)          # 200 / 100 - 1
    assert t.loc["AAA", "RET_2Y_NOTE"] == ""


def test_a_holiday_or_weekend_anchor_takes_the_previous_close():
    last = D(2026, 12, 7)                                           # anchor = Sat 2024-12-07 -> Fri 2024-12-06
    hist = {"AAA": _series(("2024-12-05", 90.0), ("2024-12-06", 100.0), ("2024-12-09", 150.0))}
    t, _ = _table(hist, {"AAA": [110.0, 190.0, 200.0]}, last=last)
    assert ml.ret2y_anchor_date(last) == D(2024, 12, 7)
    assert t.loc["AAA", "RET_2Y"] == pytest.approx(100.0)          # base 100 (Fri), not the later 150


def test_short_history_uses_the_first_close_listed_before_the_workbook():
    hist = {"IPO1": _series(("2025-03-03", 50.0), ("2025-03-04", 52.0), ("2025-09-01", 70.0))}     # listed ~21 months ago
    t, cache = _table(hist, {"IPO1": [70.0, 95.0, 100.0]})
    assert t.loc["IPO1", "RET_2Y"] == pytest.approx(100.0)         # 100 / 50 (first close) - 1
    assert cache["IPO1"]["first"] == ["2025-03-03", 50.0]


def test_listing_inside_the_workbook_uses_its_first_workbook_close_and_needs_six_months():
    cols = (WB_START, D(2026, 3, 2), D(2026, 5, 1), D(2026, 8, 3), LAST)
    rows = {"OLDIPO": [np.nan, 20.0, 25.0, 28.0, 30.0],            # listed 277 days before the last close
            "MID": [np.nan, np.nan, 40.0, 50.0, 60.0],             # 217 days: just over six months
            "NEW": [np.nan, np.nan, np.nan, 10.0, 12.0]}           # 123 days: too short
    hist = {t: pd.Series(dtype=float) for t in rows}               # known symbols, no bar before the workbook
    t, cache = _table(hist, rows, cols=cols)
    assert t.loc["OLDIPO", "RET_2Y"] == pytest.approx(50.0)
    assert t.loc["MID", "RET_2Y"] == pytest.approx(50.0) and (LAST - D(2026, 5, 1)).days >= ml.RET2Y_MIN_HISTORY_DAYS
    assert np.isnan(t.loc["NEW", "RET_2Y"])
    assert cache["OLDIPO"]["c"] == [] and "tried" not in cache["OLDIPO"]


def test_dhan_no_data_error_means_listed_later_not_a_failure():
    cols = (WB_START, D(2025, 11, 3), LAST)                         # listed on the workbook's second trading day
    def fetch(symbols, f, t):
        msg = ('historical fetch failed [securityId=759605] (400): {"errorType":"Data_Error","errorCode":"DH-907",'
               '"errorMessage":"System is unable to fetch data due to incorrect parameters or no data present"}')
        return {}, [], {s: msg for s in symbols} | {"RATE": "rate limited"}
    cache = {}
    stats = ml.update_ret2y_cache(cache, ["LENSKART"], fetch, ANCHOR, WB_START, today=D(2026, 12, 7), log=lambda *_: None)
    assert cache["LENSKART"]["c"] == [] and stats["failed"] == 1 and stats["filled"] == 1   # only the rate-limit counts as failed
    out = ml.compute_ret2y_table(_prices({"LENSKART": [np.nan, 400.0, 500.0]}, cols), ["LENSKART"], cache, ANCHOR)
    assert out.loc["LENSKART", "RET_2Y"] == pytest.approx(25.0)    # first workbook close (03-Nov-25) -> last


def test_unmatched_symbol_and_a_full_workbook_with_no_earlier_data_stay_blank():
    hist = {"FULL": pd.Series(dtype=float)}                        # provider has nothing, yet the workbook starts full
    t, cache = _table(hist, {"FULL": [20.0, 25.0, 30.0], "GONE": [20.0, 25.0, 30.0]})
    assert np.isnan(t.loc["FULL", "RET_2Y"]) and np.isnan(t.loc["GONE", "RET_2Y"])
    assert cache["GONE"] == {"tried": "2026-12-07"}


def test_split_like_move_is_flagged_but_the_figure_is_not_adjusted():
    hist = {"SPLIT": _series(("2024-12-04", 1000.0), ("2025-02-03", 1010.0), ("2025-02-04", 505.0), ("2025-06-02", 520.0)),
            "CRASH": _series(("2024-12-04", 100.0), ("2025-02-03", 105.0))}
    rows = {"SPLIT": [530.0, 540.0, 550.0],                        # 1:1 bonus in the fetched gap, not in the workbook
            "CRASH": [105.0, 105.0, 70.0]}                         # -33% one-day move inside the workbook window
    t, _ = _table(hist, rows)
    assert t.loc["SPLIT", "RET_2Y"] == pytest.approx(-45.0)        # raw 550/1000 - 1: left as is
    assert t.loc["SPLIT", "RET_2Y_NOTE"] == "possible split/bonus: -50% in one day on 04-Feb-25"
    assert t.loc["CRASH", "RET_2Y_NOTE"].startswith("possible split/bonus: -33% in one day on 04-Dec-26")


def test_a_move_before_the_base_date_is_not_flagged_and_the_worst_of_several_is_reported():
    hist = {"OLD": _series(("2024-11-20", 400.0), ("2024-11-21", 200.0), ("2024-12-04", 205.0), ("2025-05-01", 210.0)),
            "TWO": _series(("2024-12-04", 100.0), ("2025-01-02", 100.0), ("2025-01-03", 50.0),
                           ("2025-03-03", 50.0), ("2025-03-04", 30.0))}
    t, _ = _table(hist, {"OLD": [210.0, 220.0, 230.0], "TWO": [31.0, 32.0, 33.0]})
    assert t.loc["OLD", "RET_2Y_NOTE"] == ""                        # the halving is before the base close
    assert t.loc["TWO", "RET_2Y_NOTE"] == "possible split/bonus: -50% in one day on 03-Jan-25 (+1 more)"


def test_fetch_is_skipped_while_the_cache_covers_the_anchor_and_repeats_after_it_expires():
    hist = {"AAA": _series(("2024-12-04", 100.0))}
    calls, cache = [], {}
    kw = dict(wb_start=WB_START, today=D(2026, 12, 7), log=lambda *_: None)
    ml.update_ret2y_cache(cache, ["AAA"], _fetcher(hist, calls), ANCHOR, **kw)
    assert len(calls) == 1 and calls[0][1:] == ("2024-11-04", "2025-11-01")   # anchor - 30d .. workbook start (+1: toDate is exclusive)
    ml.update_ret2y_cache(cache, ["AAA"], _fetcher(hist, calls), ANCHOR + datetime.timedelta(days=20), **kw)
    assert len(calls) == 1                                                    # still inside the 30-day cover
    ml.update_ret2y_cache(cache, ["AAA"], _fetcher(hist, calls), ANCHOR + datetime.timedelta(days=40), **kw)
    assert len(calls) == 2                                                    # expired -> refetched


def test_rolling_workbook_window_does_not_force_a_refetch_and_keeps_what_rolled_off():
    calls, cache = [], {}
    hist = {"AAA": _series(("2024-12-04", 100.0)), "IPO": pd.Series(dtype=float)}
    kw = dict(today=D(2026, 12, 7), log=lambda *_: None)
    # run 1: workbook 31-Oct-25 .. 04-Dec-26, IPO lists 03-Nov-25, AAA halves on 10-Nov-25
    cols1 = (WB_START, D(2025, 11, 3), D(2025, 11, 7), D(2025, 11, 10), LAST)
    p1 = _prices({"AAA": [200.0, 200.0, 200.0, 100.0, 150.0], "IPO": [np.nan, 50.0, 55.0, 60.0, 80.0]}, cols1)
    ml.update_ret2y_cache(cache, ["AAA", "IPO"], _fetcher(hist, calls), ANCHOR, WB_START, **kw)
    ml.extend_ret2y_cache_from_workbook(p1, ["AAA", "IPO"], cache, LAST)
    assert len(calls) == 1 and cache["AAA"]["to"] == "2026-12-04" and cache["IPO"]["first"] == ["2025-11-03", 50.0]
    # run 2, two weeks later (inside the 30-day cover): the window has rolled past the IPO date and the halving
    last2 = D(2026, 12, 21)
    wb2 = D(2025, 11, 17)
    p2 = _prices({"AAA": [150.0, 160.0], "IPO": [82.0, 90.0]}, (wb2, last2))
    a2 = ml.ret2y_anchor_date(last2)
    ml.update_ret2y_cache(cache, ["AAA", "IPO"], _fetcher(hist, calls), a2, wb2, **kw)
    assert len(calls) == 1                                                     # no re-fetch
    t = ml.compute_ret2y_table(p2, ["AAA", "IPO"], cache, a2)
    ml.update_ret2y_cache(cache, ["AAA", "IPO"], _fetcher(hist, calls), ml.ret2y_anchor_date(D(2027, 1, 8)), D(2025, 12, 1), **kw)
    assert len(calls) == 2                                                     # a month on: the monthly re-fetch
    assert t.loc["AAA", "RET_2Y"] == pytest.approx(60.0)                       # 160 / 100
    assert t.loc["AAA", "RET_2Y_NOTE"].startswith("possible split/bonus: -50% in one day on 10-Nov-25")
    assert t.loc["IPO", "RET_2Y"] == pytest.approx(80.0)                       # 90 / 50: the real listing close, not 82


def test_an_entry_fetched_under_the_old_180_day_cover_expires_on_the_monthly_schedule():
    calls = []
    cache = {"AAA": {"from": "2024-11-04", "cover": "2025-06-02", "to": "2026-12-04", "d": [30], "c": [100.0], "first": None, "ca": []}}
    kw = dict(today=D(2026, 12, 7), log=lambda *_: None)
    hist = {"AAA": _series(("2025-01-06", 101.0))}
    ml.update_ret2y_cache(cache, ["AAA"], _fetcher(hist, calls), D(2025, 1, 3), D(2025, 11, 3), **kw)
    assert calls == []                                                        # 2025-01-03 = from + 30 + 30: still covered
    ml.update_ret2y_cache(cache, ["AAA"], _fetcher(hist, calls), D(2025, 1, 4), D(2025, 11, 3), **kw)
    assert len(calls) == 1                                                    # past the monthly cap, although the old cover ran to June


def test_nothing_is_fetched_once_the_anchor_is_inside_the_workbook_and_no_data_is_retried_weekly():
    calls, cache = [], {}
    stats = ml.update_ret2y_cache(cache, ["AAA"], _fetcher({}, calls), D(2025, 12, 1), WB_START,
                                  today=D(2026, 12, 7), log=lambda *_: None)
    assert calls == [] and stats["todo"] == 0
    kw = dict(wb_start=WB_START, today=D(2026, 12, 7), log=lambda *_: None)
    ml.update_ret2y_cache(cache, ["GONE"], _fetcher({}, calls), ANCHOR, **kw)
    assert cache["GONE"] == {"tried": "2026-12-07"} and len(calls) == 1
    ml.update_ret2y_cache(cache, ["GONE"], _fetcher({}, calls), ANCHOR, **{**kw, "today": D(2026, 12, 10)})
    assert len(calls) == 1                                                    # not retried inside a week
    ml.update_ret2y_cache(cache, ["GONE"], _fetcher({}, calls), ANCHOR, **{**kw, "today": D(2026, 12, 15)})
    assert len(calls) == 2


def test_anchor_inside_the_workbook_uses_the_workbook_alone():
    cols = (D(2024, 12, 3), D(2024, 12, 5), LAST)
    prices = pd.DataFrame({"AAA": dict(zip(cols, [80.0, 100.0, 150.0]))}).T
    out = ml.compute_ret2y_table(prices, ["AAA"], {}, ANCHOR)
    assert out.loc["AAA", "RET_2Y"] == pytest.approx(87.5)                    # base = 12-03 close (80): last close <= 12-04


def test_no_cache_entry_means_blank_not_a_one_year_return():
    out = ml.compute_ret2y_table(_prices({"AAA": [20.0, 25.0, 30.0]}), ["AAA"], {}, ANCHOR)
    assert np.isnan(out.loc["AAA", "RET_2Y"]) and out.loc["AAA", "RET_2Y_NOTE"] == ""


def test_cache_round_trip_is_atomic_one_ticker_per_line_and_tolerates_junk(tmp_path):
    p = tmp_path / "RET2Y_cache.json"
    assert ml.load_ret2y_cache(p) == {}
    cache = {"B": {"tried": "2026-12-01"}, "A": {"from": "2024-11-04", "d": [0, 1], "c": [1.5, 2.5], "first": None, "ca": []}}
    ml.save_ret2y_cache(p, cache)
    assert ml.load_ret2y_cache(p) == cache and not (tmp_path / "RET2Y_cache.json.tmp").exists()
    assert len(p.read_text().splitlines()) == 4                               # { / A / B / }
    p.write_text("not json")
    assert ml.load_ret2y_cache(p) == {}


def _calcs_workbook(path, with_ret=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CALCS"
    ws.append(["title row"])
    ws.append(["RANK", "TICKER"] + (["RET_2Y", "RET_2Y_NOTE"] if with_ret else []))
    ws.append([1, "AAA"] + ([123.4, None] if with_ret else []))
    ws.append([2, "BBB"] + ([-45.0, "possible split/bonus: -50% in one day on 04-Feb-25"] if with_ret else []))
    ws.append([3, "CCC"] + ([None, None] if with_ret else []))
    wb.save(path)


def test_workbook_reader_returns_value_and_note_with_blanks(tmp_path):
    p = tmp_path / "X_rankings.xlsx"
    _calcs_workbook(p)
    df, stamp = ml.load_ret2y_from_workbook(p)
    assert stamp is not None
    assert df.loc["AAA", "RET_2Y"] == pytest.approx(123.4) and df.loc["AAA", "RET_2Y_NOTE"] == ""
    assert df.loc["BBB", "RET_2Y_NOTE"].startswith("possible split/bonus")
    assert np.isnan(df.loc["CCC", "RET_2Y"])


def test_workbook_reader_returns_none_without_the_column_or_the_file(tmp_path):
    p = tmp_path / "old_rankings.xlsx"
    _calcs_workbook(p, with_ret=False)
    assert ml.load_ret2y_from_workbook(p) == (None, None)
    assert ml.load_ret2y_from_workbook(tmp_path / "missing.xlsx") == (None, None)


# ── webapp display (the dashboards only read the CALCS columns) ───────────────
from webapp.app import create_app
from webapp.core import config_store, rankings


@pytest.fixture(scope="module")
def bundle_cfg():
    cfg = config_store.load_config()
    return rankings.get_bundle(cfg), cfg


def _frame(values, notes=None):
    notes = notes or {}
    return pd.DataFrame({"RET_2Y": list(values.values()), "RET_2Y_NOTE": [notes.get(t, "") for t in values]},
                        index=list(values))


def test_column_is_last_after_beta_and_only_when_available(bundle_cfg):
    bundle, _ = bundle_cfg
    base = rankings.full_display_columns(bundle)
    assert "RET_2Y" not in base and "RET_2Y" not in rankings.sort_options()
    cols = rankings.full_display_columns(bundle, ret2y=_frame({"X": 1.0}))
    assert cols[-1] == "RET_2Y" and cols[-2] == "BETA" and cols[:-1] == base
    assert rankings.sort_options(ret2y=_frame({"X": 1.0}))[-1] == "RET_2Y"


def test_rows_show_one_decimal_flag_dash_and_sort_highest_return_first(bundle_cfg):
    bundle, cfg = bundle_cfg
    t = list(bundle.result.index[:3])
    note = "possible split/bonus: -50% in one day on 04-Feb-25"
    frame = _frame({t[0]: 85.34, t[1]: -45.0, t[2]: float("nan")}, {t[1]: note})
    i = rankings.full_display_columns(bundle, ret2y=frame).index("RET_2Y")
    thr = float(cfg["rel_dd_breach_threshold"])
    kw = dict(search=",".join(t), ret2y=frame)
    rows = {r["ticker"]: r for r in rankings.full_rankings_rows(bundle, "All", "RANK", 10, thr, **kw)}
    assert [rows[x]["cells"][i] for x in t] == ["1.85x", "0.55x ⚠", "—"]      # price multiple: 1 + % / 100
    assert rows[t[1]]["titles"][i] == note and rows[t[0]]["titles"][i] == ""
    ordered = rankings.full_rankings_rows(bundle, "All", "RET_2Y", 10, thr, **kw)
    assert [r["ticker"] for r in ordered][:2] == [t[0], t[1]]               # highest return first; blank last


def test_http_table_header_order_and_note(monkeypatch):
    frame = _frame({"ZZZ": 12.0}, {"ZZZ": "possible split/bonus: -50% in one day on 04-Feb-25"})
    monkeypatch.setattr(rankings, "load_ret2y", lambda cfg: (frame, pd.Timestamp("2026-12-07 09:45")))
    html = create_app().test_client().get("/rankings/full/table?top_n=10").data.decode()
    heads = re.findall(r"<th[^>]*>(.*?)</th>", html)
    assert heads.index("2Y Ret") == heads.index("Beta") + 1
    assert heads.index("2Y Ret") == len(heads) - 1 or heads[heads.index("2Y Ret") + 1] in ("Blocked", "")   # "" = the Track column
    assert "2Y Ret = last close &divide; the close 2 years earlier, as a multiple" in html


def test_http_table_explains_when_2y_ret_is_unavailable(monkeypatch):
    monkeypatch.setattr(rankings, "load_ret2y", lambda cfg: (None, None))
    html = create_app().test_client().get("/rankings/full/table?top_n=10").data.decode()
    assert "2Y Ret" not in re.findall(r"<th[^>]*>(.*?)</th>", html)
    assert "2Y Ret is not shown" in html


def test_http_sort_dropdown_lists_2y_ret_only_when_available(monkeypatch):
    frame = _frame({"ZZZ": 1.0})
    client = create_app().test_client()
    monkeypatch.setattr(rankings, "load_ret2y", lambda cfg: (frame, pd.Timestamp("2026-12-07")))
    assert '<option value="RET_2Y">' in client.get("/rankings/full").data.decode()
    monkeypatch.setattr(rankings, "load_ret2y", lambda cfg: (None, None))
    assert "RET_2Y" not in client.get("/rankings/full").data.decode()
