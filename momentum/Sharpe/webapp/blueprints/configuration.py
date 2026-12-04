"""
Configuration. Ported from sharpe_dashboard_dhan.py's tab_config block.

Routed at /config-page (not /config) to keep clear of the existing JSON API at
/api/config (blueprints/config.py) -- different purpose, same word.
"""
import datetime

from flask import Blueprint, render_template, request

from webapp import settings
from webapp.core import cap_tier, config_store, configuration, dhan_client, rankings

bp = Blueprint("configuration", __name__)


def _build_context(cfg: dict = None, *, error=None, success=None) -> dict:
    cfg = cfg or config_store.load_config()
    files = config_store.available_files()
    universe = config_store.universe_name(config_store.resolve_file(cfg))

    bundle = None
    try:
        bundle = rankings.get_bundle(cfg)
    except FileNotFoundError:
        pass

    adtv = configuration.adtv_pass_counts(bundle, float(cfg["min_turnover"])) if bundle else None
    cmp_pass = configuration.cmp_pass_count(bundle, float(cfg["min_cmp"])) if bundle else None
    mcap_pass = configuration.mcap_pass_count(bundle, float(cfg["min_market_cap"])) if bundle else None
    circuit_exceed = (configuration.circuit_hit_exceed_count(bundle, int(cfg["circuit_threshold"]))
                       if bundle and cfg["circuit_filter_enabled"] else None)

    cfg_path = configuration.config_path()
    last_saved = (datetime.datetime.fromtimestamp(cfg_path.stat().st_mtime).strftime("%d-%b-%Y %H:%M")
                  if cfg_path.exists() else None)

    return {
        "cfg": cfg, "files": files, "universe": universe,
        "adtv": adtv, "cmp_pass": cmp_pass, "mcap_pass": mcap_pass, "circuit_exceed": circuit_exceed,
        "regime_cmp": bundle.regime_detail if bundle else None,
        "params": configuration.strategy_params(cfg, universe),
        "last_saved": last_saved,
        "error": error, "success": success,
    }


@bp.route("/config-page")
def index():
    return render_template("configuration.html", **_build_context())


@bp.route("/config-page/refresh-rankings", methods=["POST"])
def refresh_rankings():
    """Equivalent of the Streamlit dashboards' Refresh Rankings button: clears the cached
    ranking, India VIX and Yahoo market-cap data, then re-renders this tab -- which recomputes
    the ranking from the data files and the current SAVED Configuration. Not gated by READ_ONLY:
    it only drops in-memory caches and writes no file."""
    rankings.clear_cache()
    dhan_client.clear_vix_cache()
    cap_tier.clear_yahoo_cache()
    ctx = _build_context(success="Rankings refreshed — the ranking was recomputed from the data "
                                  "files and the current saved Configuration.")
    return render_template("_configuration_content.html", **ctx)


@bp.route("/config-page/save", methods=["POST"])
def save():
    cfg = config_store.load_config()

    if settings.READ_ONLY:
        ctx = _build_context(cfg, error="This webapp is read-only right now — "
                              "configuration changes stay in the Streamlit dashboard for now.")
        return render_template("_configuration_content.html", **ctx)

    form = request.form

    def get_float(key, default):
        try:
            return float(form.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_int(key, default):
        try:
            return int(float(form.get(key, default)))
        except (TypeError, ValueError):
            return default

    files = config_store.available_files()
    selected_file = form.get("file", cfg["file"])

    new_cfg = dict(cfg)
    new_cfg["file"] = selected_file if selected_file in files else cfg["file"]
    new_cfg["capital"] = configuration.clamp("capital", get_float("capital", cfg["capital"]))
    new_cfg["min_n"] = int(configuration.clamp("min_n", get_int("min_n", cfg["min_n"])))
    new_cfg["max_n"] = int(configuration.clamp("max_n", get_int("max_n", cfg["max_n"])))
    if new_cfg["min_n"] > new_cfg["max_n"]:  # keep the pair sane regardless of what was posted
        new_cfg["min_n"], new_cfg["max_n"] = new_cfg["max_n"], new_cfg["min_n"]
    new_cfg["min_turnover"] = configuration.clamp("min_turnover", get_float("min_turnover", cfg["min_turnover"]))
    new_cfg["min_cmp"] = configuration.clamp("min_cmp", get_float("min_cmp", cfg["min_cmp"]))
    new_cfg["min_market_cap"] = configuration.clamp("min_market_cap", get_float("min_market_cap", cfg["min_market_cap"]))
    new_cfg["eq_series_filter"] = form.get("eq_series_filter") == "on"
    new_cfg["circuit_filter_enabled"] = form.get("circuit_filter_enabled") == "on"
    new_cfg["circuit_threshold"] = int(configuration.clamp("circuit_threshold",
                                        get_int("circuit_threshold", cfg["circuit_threshold"])))
    new_cfg["rel_dd_breach_threshold"] = int(configuration.clamp("rel_dd_breach_threshold",
                                              get_int("rel_dd_breach_threshold", cfg["rel_dd_breach_threshold"])))
    new_cfg["hold_rank_buffer"] = int(configuration.clamp("hold_rank_buffer",
                                       get_int("hold_rank_buffer", cfg["hold_rank_buffer"])))
    # Regime-score band: lower = entry gate, upper = score at which target N reaches max_n.
    new_cfg["regime_entry_threshold"] = round(configuration.clamp(
        "regime_entry_threshold", get_float("regime_entry_threshold", cfg["regime_entry_threshold"])), 4)
    new_cfg["regime_full_score"] = round(configuration.clamp(
        "regime_full_score", get_float("regime_full_score", cfg["regime_full_score"])), 4)
    if new_cfg["regime_entry_threshold"] > new_cfg["regime_full_score"]:  # keep the band ordered
        new_cfg["regime_entry_threshold"], new_cfg["regime_full_score"] = (
            new_cfg["regime_full_score"], new_cfg["regime_entry_threshold"])

    new_cfg["regime_on_filtered_universe"] = form.get("regime_on_filtered_universe") == "on"

    configuration.save(new_cfg)
    ctx = _build_context(new_cfg, success="Configuration saved.")
    return render_template("_configuration_content.html", **ctx)
