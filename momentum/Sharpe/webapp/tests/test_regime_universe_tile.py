"""Dashboard "Regime Universe" tile: stocks the regime score is measured on / stocks in the universe."""
import html
from pathlib import Path

import pytest

import momentum_lib as ml
import strategy_description as sd
from webapp.app import create_app
from webapp.core import config_store, rankings

SHARPE_DIR = Path(__file__).resolve().parents[2]


def _detail(mode, used, total=2633, filtered=None):
    return {"regime_universe": mode, "regime_universe_n": used, "whole_universe_n": total,
            "filtered_universe_n": used if filtered is None else filtered}


def test_filtered_universe_value_and_tooltip():
    value, tip = ml.regime_universe_display(_detail("filtered", 1344), 1.0, 50.0, 1000.0)
    assert value == "1,344 / 2,633"
    assert tip == ("Regime score is measured on 1,344 of 2,633 stocks: those passing min turnover (Rs 1 Cr), "
                   "min price (Rs 50) and min market cap (Rs 1,000 Cr).")


def test_disabled_filters_are_left_out_of_the_tooltip():
    _, tip = ml.regime_universe_display(_detail("filtered", 2000), 1.0, 0.0, 0.0)
    assert tip.endswith("those passing min turnover (Rs 1 Cr).") and "price" not in tip
    _, tip = ml.regime_universe_display(_detail("filtered", 2633), 0, 0, 0)
    assert "no turnover, price or market cap filter is switched on" in tip


def test_setting_off_shows_the_whole_universe():
    value, tip = ml.regime_universe_display(_detail("whole", 2633, filtered=1344), 1.0, 50.0, 1000.0)
    assert value == "2,633 / 2,633" and "filtered universe is off" in tip


def test_too_few_stocks_falls_back_and_says_why():
    value, tip = ml.regime_universe_display(
        _detail("whole (filtered universe too small)", 2633, filtered=12), 1.0, 50.0, 1000.0)
    assert value == "2,633 / 2,633"
    assert "Only 12 stocks pass the filters (minimum 50)" in tip


def test_webapp_dashboard_shows_the_tile_instead_of_eligible_52h():
    cfg = config_store.load_config()
    bundle = rankings.get_bundle(cfg)
    value, tip = ml.regime_universe_display(
        bundle.regime_detail, float(cfg["min_turnover"]), float(cfg["min_cmp"]), float(cfg["min_market_cap"]))
    page = create_app().test_client().get("/").data.decode()
    assert "Regime Universe" in page and value in page and "Eligible (52H)" not in page
    assert tip in html.unescape(page)


@pytest.mark.parametrize("name", ["sharpe_dashboard.py", "sharpe_dashboard_dhan.py"])
def test_streamlit_dashboards_use_the_shared_tile(name):
    src = (SHARPE_DIR / name).read_text(encoding="utf-8")
    assert "ml.regime_universe_display(" in src and ">Regime Universe</p>" in src and "Eligible (52H)" not in src
    assert '"regime_on_filtered_universe": regime_filtered_universe' in src


def test_description_follows_the_filtered_universe_setting():
    def regime_text(flag):
        s = next(x for x in sd.build_sections({"regime_on_filtered_universe": flag}) if x["id"] == "regime")
        return s["blocks"][0]["text"]
    assert "only on the stocks that pass" in regime_text(True) and "fewer than 50" in regime_text(True)
    assert "entire universe" in regime_text(False)
    assert "Regime Universe" in regime_text(True) and "Regime Universe" in regime_text(False)
