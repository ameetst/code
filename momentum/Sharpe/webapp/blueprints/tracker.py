"""
Tracker tab: follow a stock from today without buying it (see core/tracker.py). Track is started from the
Full Rankings table (/tracker/new/<ticker> -> confirm -> POST /tracker/start) and stopped from the Tracker
tab. Start and Stop write only <UNIVERSE>_tracker.json and, like trades, need write mode (SHARPE_READ_ONLY=0);
when blocked they re-render the page with an explanation instead of a 403.
"""
from flask import Blueprint, abort, redirect, render_template, request, url_for

from webapp import settings
from webapp.core import config_store, dhan_client, rankings, tracker

bp = Blueprint("tracker", __name__)

_READ_ONLY_MSG = ("This webapp is read-only right now (SHARPE_READ_ONLY=1): start it with run_webapp_write.bat "
                  "to start or stop tracking.")
_MESSAGES = {"started": "Tracking started for {t}.", "stopped": "Tracking stopped for {t}."}


def _context():
    cfg = config_store.load_config()
    try:
        bundle = rankings.get_bundle(cfg)
    except FileNotFoundError as e:
        abort(404, description=str(e))
    return cfg, bundle, config_store.universe_name(config_store.resolve_file(cfg))


def _price_now(bundle, ticker):
    """(price, source): live (Dhan, Yahoo Finance fallback), else the workbook's last close."""
    live = dhan_client.refresh_one_live_price(ticker)
    if live["price"]:
        return live["price"], live["source"]
    return bundle.latest_prices.get(ticker), "close"


def _render_index(bundle, universe, error=None, success=None, status=200):
    entries, file_error = [], None
    try:
        entries = tracker.load(universe)
    except tracker.TrackerFileError as e:
        file_error = str(e)
    prices = rankings.effective_prices(bundle)
    rows = [tracker.metrics(e, bundle, prices) for e in entries]
    open_rows = sorted((r for r in rows if r["status"] == "open"), key=lambda r: r["start_date"], reverse=True)
    closed_rows = sorted((r for r in rows if r["status"] == "closed"), key=lambda r: r["end_date"], reverse=True)
    return render_template("tracker.html", active_tab="tracker", open_rows=open_rows, closed_rows=closed_rows,
                           error=error or file_error, success=success, universe=universe,
                           data_date=rankings.fmt_date(bundle.dates[-1])), status


@bp.route("/tracker")
def index():
    _, bundle, universe = _context()
    msg = _MESSAGES.get(request.args.get("msg", ""))
    success = msg.format(t=request.args.get("t", "")) if msg else None
    return _render_index(bundle, universe, success=success)


@bp.route("/tracker/new/<ticker>")
def new(ticker):
    """Confirm page: what would be recorded (snapshot, comparison holding) plus an optional note."""
    cfg, bundle, universe = _context()
    if ticker not in bundle.result.index:
        abort(404, description=f"{ticker} is not in the current ranking.")
    try:
        already = tracker.open_entry_for(tracker.load(universe), ticker)
    except tracker.TrackerFileError as e:
        return _render_index(bundle, universe, error=str(e))
    return render_template("tracker_new.html", active_tab="tracker", ticker=ticker,
                           snapshot=tracker.snapshot(bundle, cfg, ticker),
                           held=tracker.weakest_holding(bundle, universe, exclude=ticker),
                           rank=tracker.current_rank(bundle, ticker), close=bundle.latest_prices.get(ticker),
                           data_date=rankings.fmt_date(bundle.dates[-1]), already=already)


@bp.route("/tracker/start", methods=["POST"])
def start():
    cfg, bundle, universe = _context()
    if settings.READ_ONLY:
        return _render_index(bundle, universe, error=_READ_ONLY_MSG)
    ticker = request.form.get("ticker", "")
    if ticker not in bundle.result.index:
        return _render_index(bundle, universe, error=f"{ticker} is not in the current ranking; nothing was tracked.")
    try:
        entries = tracker.load(universe)
    except tracker.TrackerFileError as e:
        return _render_index(bundle, universe, error=str(e))
    if tracker.open_entry_for(entries, ticker):
        return _render_index(bundle, universe, error=f"{ticker} is already being tracked; stop it first to start again.")
    price, src = _price_now(bundle, ticker)
    if not price:
        return _render_index(bundle, universe, error=f"No price available for {ticker}; nothing was tracked.")
    entries.append(tracker.new_entry(bundle, cfg, universe, ticker, price, src, request.form.get("note", "")))
    tracker.save(universe, entries)
    return redirect(url_for("tracker.index", msg="started", t=ticker))


@bp.route("/tracker/<entry_id>/stop", methods=["POST"])
def stop(entry_id):
    cfg, bundle, universe = _context()
    if settings.READ_ONLY:
        return _render_index(bundle, universe, error=_READ_ONLY_MSG)
    try:
        entries = tracker.load(universe)
    except tracker.TrackerFileError as e:
        return _render_index(bundle, universe, error=str(e))
    entry = next((e for e in entries if e["id"] == entry_id), None)
    if entry is None or entry["status"] != "open":
        return _render_index(bundle, universe, error="That tracking entry is not open (already stopped or not found).")
    price, src = _price_now(bundle, entry["ticker"])
    if not price:
        return _render_index(bundle, universe, error=f"No price available for {entry['ticker']}; tracking not stopped.")
    tracker.stop_entry(entry, bundle, cfg, price, src)
    tracker.save(universe, entries)
    return redirect(url_for("tracker.index", msg="stopped", t=entry["ticker"]))


@bp.route("/tracker/<entry_id>")
def detail(entry_id):
    """Start snapshot side by side with the Stop snapshot (closed) or the current Full Rankings row (open)."""
    cfg, bundle, universe = _context()
    try:
        entry = next((e for e in tracker.load(universe) if e["id"] == entry_id), None)
    except tracker.TrackerFileError as e:
        return _render_index(bundle, universe, error=str(e))
    if entry is None:
        abort(404, description="Tracking entry not found.")
    m = tracker.metrics(entry, bundle, rankings.effective_prices(bundle))
    start_snap = entry["start"].get("snapshot") or []
    end_snap = (entry["stop"] or {}).get("snapshot") if entry["status"] == "closed" else tracker.snapshot(bundle, cfg, entry["ticker"])
    end_map = dict(end_snap or [])
    labels = [label for label, _ in start_snap] + [label for label, _ in (end_snap or []) if label not in dict(start_snap)]
    start_map = dict(start_snap)
    compare = [(label, start_map.get(label, "—"), end_map.get(label, "—")) for label in labels]
    return render_template("tracker_detail.html", active_tab="tracker", e=entry, m=m, compare=compare)
