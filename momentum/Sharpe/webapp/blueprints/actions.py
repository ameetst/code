import datetime

from flask import Blueprint, abort, redirect, render_template, url_for

import momentum_lib as ml

from webapp.core import actions, config_store, dhan_client, rankings, tradelog

bp = Blueprint("actions", __name__)


def _entries_section(bundle, cfg, ledger, holdings_metrics, exit_triggers,
                      dynamic_n: int, allow_new: bool, n_current_holdings: int, n_exits: int):
    n_new_positions = dynamic_n - (n_current_holdings - n_exits)
    if n_new_positions > 0 and allow_new:
        exit_tickers = {r["ticker"] for r in exit_triggers}
        section = actions.entry_candidates(bundle, cfg, ledger, holdings_metrics, exit_tickers, n_new_positions)
    elif not allow_new:
        section = {"status": "regime_blocked"}
    else:
        section = None  # portfolio full, regime otherwise open -- nothing to show, matches the dashboard
    return n_new_positions, section


def _evaluate(cfg, bundle, universe):
    """Everything the Actions Monitor shows (exits, regime, entry candidates), shared by the page and by
    the Buy button's route so both always work from the same entry list. None if nothing is held."""
    ledger = actions.current_holdings(universe)
    if not ledger:
        return None
    tl = tradelog.load_tradelog(universe)
    pnl = tradelog.calculate_holdings_and_pnl(tl, bundle.latest_prices)
    holdings_metrics = pnl["holdings_metrics"]

    evaluation = actions.evaluate_exits(bundle, cfg, ledger, holdings_metrics, datetime.date.today())
    exit_rows, exit_triggers, n_exits = evaluation["rows"], evaluation["exit_triggers"], evaluation["n_exits"]

    detail = bundle.regime_detail
    dynamic_n, allow_new = int(detail["dynamic_n"]), bool(detail["allow_new"])
    n_current_holdings = len(ledger)
    n_new_positions, entries_section = _entries_section(
        bundle, cfg, ledger, holdings_metrics, exit_triggers,
        dynamic_n, allow_new, n_current_holdings, n_exits)
    return {"exit_rows": exit_rows, "exit_triggers": exit_triggers, "n_exits": n_exits,
            "dynamic_n": dynamic_n, "allow_new": allow_new, "n_current_holdings": n_current_holdings,
            "n_new_positions": n_new_positions, "entries_section": entries_section}


@bp.route("/actions")
def index():
    cfg = config_store.load_config()
    try:
        bundle = rankings.get_bundle(cfg)
    except FileNotFoundError as e:
        abort(404, description=str(e))

    universe = config_store.universe_name(config_store.resolve_file(cfg))
    ev = _evaluate(cfg, bundle, universe)
    view = {"has_ledger": ev is not None}

    if ev:
        exit_rows, exit_triggers, n_exits = ev["exit_rows"], ev["exit_triggers"], ev["n_exits"]
        dynamic_n, allow_new = ev["dynamic_n"], ev["allow_new"]
        n_current_holdings, n_new_positions = ev["n_current_holdings"], ev["n_new_positions"]
        entries_section = ev["entries_section"]

        view.update({
            "n_exits": n_exits, "exit_triggers": exit_triggers, "exit_rows": exit_rows,
            "dynamic_n": dynamic_n, "allow_new": allow_new,
            "regime_score": bundle.regime_score, "entry_threshold": ml.regime_band(cfg)[0],
            "n_current_holdings": n_current_holdings, "n_new_positions": n_new_positions,
            "entries_section": entries_section,
            "summary": {
                "positions": len(exit_rows),
                "n_52h_exits": sum(1 for r in exit_rows if r["trigger"] == "52H_BREACH"),
                "n_reldd_exits": sum(1 for r in exit_rows if r["trigger"] == "REL_DD_BREACH"),
                "n_rank_exits": sum(1 for r in exit_rows if r["trigger"] == "RANK_EXIT"),
                "n_hold_locked": sum(1 for r in exit_rows if r["trigger"] in ("HOLD_LOCK", "REL_DD_LOCK")),
                "n_healthy": sum(1 for r in exit_rows if r["trigger"] == "HEALTHY"),
            },
        })

    return render_template("actions.html", view=view)


@bp.route("/actions/sell/<ticker>")
def sell(ticker):
    """Sell button on All Positions: fetch the position's LIVE price (Dhan, Yahoo Finance fallback) and
    redirect to /tradelog with SELL, the full quantity and that price prefilled. If no live price can be
    fetched, the last known price is used and the Tradelog form says so (price_src=close). Writes nothing
    and is not gated by READ_ONLY -- it is only a live read, like the Refresh Live Market Prices button."""
    cfg = config_store.load_config()
    try:
        bundle = rankings.get_bundle(cfg)
    except FileNotFoundError as e:
        abort(404, description=str(e))
    universe = config_store.universe_name(config_store.resolve_file(cfg))
    tl = tradelog.load_tradelog(universe)
    held = tradelog.calculate_holdings_and_pnl(tl, rankings.effective_prices(bundle))["holdings_metrics"]
    pos = next((h for h in held if h["Ticker"] == ticker), None)
    if pos is None:
        abort(404, description=f"{ticker} is not an open position.")

    live = dhan_client.refresh_one_live_price(ticker)
    price, src = (live["price"], live["source"]) if live["price"] else (float(pos["Current Price"]), "close")
    return redirect(url_for("tradelog.index", ticker=ticker, action="SELL", qty=int(pos["Qty"]),
                            price=round(price, 2), price_src=src))


@bp.route("/actions/buy/<ticker>")
def buy(ticker):
    """Buy button on New Entry Candidates: fetch the candidate's LIVE price (Dhan, Yahoo Finance fallback) and
    redirect to /tradelog with BUY, the suggested quantity and that price prefilled. The quantity is the
    suggested investment amount divided by the live price (rounded down), so it follows the price you will
    actually pay; with no live price it is the table's quantity at the last known price (price_src=close).
    The ticker must be on the current entry list, otherwise 404. Writes nothing; not gated by READ_ONLY."""
    cfg = config_store.load_config()
    try:
        bundle = rankings.get_bundle(cfg)
    except FileNotFoundError as e:
        abort(404, description=str(e))
    universe = config_store.universe_name(config_store.resolve_file(cfg))
    ev = _evaluate(cfg, bundle, universe)
    section = ev["entries_section"] if ev else None
    row = next((r for r in section["rows"] if r["ticker"] == ticker), None) if section and section.get("status") == "ok" else None
    if row is None:
        abort(404, description=f"{ticker} is not a current entry candidate.")

    live = dhan_client.refresh_one_live_price(ticker)
    if live["price"]:
        price, src = live["price"], live["source"]
        qty = int(row["inv_amount"] // price)
    else:
        price, src = bundle.latest_prices.get(ticker) or 0.0, "close"
        qty = row["qty"]
    return redirect(url_for("tradelog.index", ticker=ticker, action="BUY", qty=qty,
                            price=round(float(price), 2), price_src=src))
