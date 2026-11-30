from flask import Blueprint, render_template

import strategy_description as sd

from webapp.core import config_store, rankings

bp = Blueprint("description", __name__)


@bp.route("/description")
def index():
    """Strategy description. The text is the shared strategy_description module (the same one the
    Streamlit dashboards render); the figures that depend on Configuration are filled in from the
    saved config, and the regime line from the current ranking bundle."""
    cfg = config_store.load_config()
    live = None
    try:
        bundle = rankings.get_bundle(cfg)
        live = {"regime_score": bundle.regime_score,
                "dynamic_n": bundle.regime_detail["dynamic_n"],
                "allow_new": bundle.regime_detail["allow_new"]}
    except Exception:
        pass   # the explanation does not depend on the price file being loadable
    return render_template("description.html", sections=sd.build_sections(cfg, live=live),
                           inline=sd.inline_html)
