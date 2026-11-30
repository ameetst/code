"""
Regime-score band tests: the lower limit (entry gate) and upper limit (full-size score) are
configurable via dashboard_config.json ("regime_entry_threshold" / "regime_full_score") and
shared by Sharpe.py, both Streamlit dashboards and the webapp.

Nothing here touches the live dashboard_config.json: saves go to tmp_path, and the save-route
test monkeypatches the writer and the ranking compute.
"""
import json

import numpy as np
import pandas as pd
import pytest

import momentum_lib as ml
from webapp import settings
from webapp.app import create_app
from webapp.core import config_store, configuration, rankings


# ── momentum_lib.regime_band ──────────────────────────────────────────────────

def test_defaults_are_unchanged_behaviour():
    assert ml.DEFAULT_NEW_ENTRY_THRESHOLD == 0.40
    assert ml.DEFAULT_DYN_N_FULL_SCORE == 0.75
    assert ml.CONFIG_DEFAULTS["regime_entry_threshold"] == 0.40
    assert ml.CONFIG_DEFAULTS["regime_full_score"] == 0.75
    assert ml.regime_band({}) == (0.40, 0.75)
    assert ml.regime_band(None) == (0.40, 0.75)


def test_regime_band_reads_valid_values():
    assert ml.regime_band({"regime_entry_threshold": 0.35, "regime_full_score": 0.66}) == (0.35, 0.66)
    assert ml.regime_band({"regime_entry_threshold": 0.0, "regime_full_score": 1.0}) == (0.0, 1.0)
    assert ml.regime_band({"regime_entry_threshold": 0.5, "regime_full_score": 0.5}) == (0.5, 0.5)
    # strings from a hand-edited file still parse
    assert ml.regime_band({"regime_entry_threshold": "0.3", "regime_full_score": "0.8"}) == (0.3, 0.8)


@pytest.mark.parametrize("cfg", [
    {"regime_entry_threshold": 0.8, "regime_full_score": 0.7},    # lower above upper
    {"regime_entry_threshold": -0.1, "regime_full_score": 0.75},  # below 0
    {"regime_entry_threshold": 0.4, "regime_full_score": 1.5},    # above 1
    {"regime_entry_threshold": 0.4, "regime_full_score": 0.0},    # upper must be positive
    {"regime_entry_threshold": "abc", "regime_full_score": 0.75},
    {"regime_entry_threshold": None, "regime_full_score": 0.75},
])
def test_regime_band_falls_back_to_defaults_when_invalid(cfg):
    assert ml.regime_band(cfg) == (0.40, 0.75)


def test_missing_keys_in_saved_file_use_defaults(tmp_path):
    (tmp_path / "dashboard_config.json").write_text(json.dumps({"min_n": 7}))
    cfg = ml.load_config(str(tmp_path))
    assert cfg["min_n"] == 7
    assert ml.regime_band(cfg) == (0.40, 0.75)


def test_save_config_round_trips_the_band(tmp_path):
    cfg = {**ml.CONFIG_DEFAULTS, "regime_entry_threshold": 0.30, "regime_full_score": 0.65}
    ml.save_config(cfg, str(tmp_path))
    saved = json.loads((tmp_path / "dashboard_config.json").read_text())
    assert saved["regime_entry_threshold"] == 0.30 and saved["regime_full_score"] == 0.65
    assert ml.regime_band(ml.load_config(str(tmp_path))) == (0.30, 0.65)


# ── the band actually changes the regime outcome ──────────────────────────────

def _synthetic_inputs():
    nifty = pd.Series(np.linspace(100, 160, 260))                 # steady uptrend: EMA signals = 1
    tick = [f"T{i}" for i in range(100)]
    mask = pd.Series([i < 40 for i in range(100)], index=tick)    # 40% within 25% of 52H -> breadth 0.4
    comp = pd.Series([2.0 if i < 20 else 0.0 for i in range(100)], index=tick)  # half of those > 1.5
    return nifty, mask, comp


def test_score_is_independent_of_the_band_but_n_and_gate_follow_it():
    nifty, mask, comp = _synthetic_inputs()
    base_score, base = ml.compute_regime_score(nifty, mask, comp, min_n=5, max_n=25)
    assert base_score == pytest.approx(0.6 + 0.25 * 0.4 + 0.15 * 0.5)        # 0.775
    assert base["dynamic_n"] == 25 and base["allow_new"] is True              # 0.775 >= 0.75 full, >= 0.40

    # Raising the upper limit stretches the N mapping; the score itself does not move.
    s2, d2 = ml.compute_regime_score(nifty, mask, comp, min_n=5, max_n=25, dyn_n_full_score=1.0)
    assert s2 == pytest.approx(base_score)
    assert d2["dynamic_n"] == int(5 + 0.775 * 20)                              # 20

    # Raising the lower limit above the score closes the entry gate.
    _, d3 = ml.compute_regime_score(nifty, mask, comp, min_n=5, max_n=25, new_entry_threshold=0.80)
    assert d3["allow_new"] is False


def test_compute_universe_rankings_accepts_dyn_n_full_score():
    import inspect
    assert "dyn_n_full_score" in inspect.signature(ml.compute_universe_rankings).parameters


# ── webapp ────────────────────────────────────────────────────────────────────

def test_clamp_bounds():
    assert configuration.clamp("regime_entry_threshold", -1) == 0.0
    assert configuration.clamp("regime_entry_threshold", 2) == 1.0
    assert configuration.clamp("regime_entry_threshold", 0.35) == 0.35
    assert configuration.clamp("regime_full_score", 0.0) == 0.05
    assert configuration.clamp("regime_full_score", 3) == 1.0


def test_strategy_params_shows_the_configured_band():
    cfg = dict(min_n=5, max_n=20, capital=1_000_000, rel_dd_breach_threshold=-15, min_turnover=2.0,
               min_cmp=15.0, min_market_cap=500.0, eq_series_filter=True, circuit_filter_enabled=False,
               circuit_threshold=30, hold_rank_buffer=40, file="N750_updated.xlsx",
               regime_entry_threshold=0.35, regime_full_score=0.66)
    params = configuration.strategy_params(cfg, config_store.universe_name(cfg["file"]))
    assert params["Entry Gate"] == "Regime score >= 0.35"
    assert "0.66" in params["Full-Size Score"]
    cfg.pop("regime_entry_threshold"); cfg.pop("regime_full_score")
    params = configuration.strategy_params(cfg, config_store.universe_name(cfg["file"]))
    assert params["Entry Gate"] == "Regime score >= 0.4" and "0.75" in params["Full-Size Score"]


def test_regime_badge_follows_the_entry_gate():
    assert rankings.regime_badge(0.50) == "mid"                     # default gate 0.40
    assert rankings.regime_badge(0.50, 0.55) == "low"               # gate raised above the score
    assert rankings.regime_badge(0.50, 0.45) == "mid"
    assert rankings.regime_badge(0.70, 0.45) == "high"
    assert rankings.regime_badge(0.70, 0.80) == "low"               # never green while buys are blocked


def test_bundle_cache_key_changes_with_the_band(monkeypatch):
    """Changing the band must not serve a stale cached ranking: the band is part of the cache key."""
    import inspect
    src = inspect.getsource(rankings.get_bundle)
    assert "regime_band(cfg)" in src


@pytest.fixture(scope="module")
def client():
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        yield c


def test_config_page_renders_band_inputs(client):
    html = client.get("/config-page").data.decode()
    assert 'name="regime_entry_threshold"' in html and 'name="regime_full_score"' in html
    assert "Regime Score Band" in html
    entry, full = ml.regime_band(config_store.load_config())
    assert f'value="{entry:.2f}"' in html and f'value="{full:.2f}"' in html


def test_save_route_clamps_and_orders_the_band(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(settings, "READ_ONLY", False)
    monkeypatch.setattr(configuration, "save", lambda cfg: saved.update(cfg))
    # no ranking recompute / no live data in this test
    monkeypatch.setattr(rankings, "get_bundle", lambda cfg: (_ for _ in ()).throw(FileNotFoundError("skip")))
    cfg = config_store.load_config()
    base = {"file": cfg["file"], "capital": str(int(cfg["capital"])), "min_n": str(cfg["min_n"]),
            "max_n": str(cfg["max_n"]), "min_turnover": str(cfg["min_turnover"]), "min_cmp": str(cfg["min_cmp"]),
            "min_market_cap": str(int(cfg["min_market_cap"])), "circuit_threshold": str(cfg["circuit_threshold"]),
            "rel_dd_breach_threshold": str(cfg["rel_dd_breach_threshold"]),
            "hold_rank_buffer": str(cfg["hold_rank_buffer"])}

    client.post("/config-page/save", data={**base, "regime_entry_threshold": "0.35", "regime_full_score": "0.66"})
    assert (saved["regime_entry_threshold"], saved["regime_full_score"]) == (0.35, 0.66)

    saved.clear()   # entered the wrong way round -> swapped
    client.post("/config-page/save", data={**base, "regime_entry_threshold": "0.8", "regime_full_score": "0.6"})
    assert (saved["regime_entry_threshold"], saved["regime_full_score"]) == (0.6, 0.8)

    saved.clear()   # out of range -> clamped
    client.post("/config-page/save", data={**base, "regime_entry_threshold": "-3", "regime_full_score": "9"})
    assert (saved["regime_entry_threshold"], saved["regime_full_score"]) == (0.0, 1.0)

    saved.clear()   # fields omitted -> existing saved values kept
    client.post("/config-page/save", data=base)
    assert (saved["regime_entry_threshold"], saved["regime_full_score"]) == (
        round(float(cfg["regime_entry_threshold"]), 4), round(float(cfg["regime_full_score"]), 4))
