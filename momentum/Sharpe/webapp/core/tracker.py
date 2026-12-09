"""
Tracker: follow a stock from a given day WITHOUT buying it, to judge afterwards whether buying it would have
been a good idea (typically a top-N name there was no free slot for).

Stored in `<UNIVERSE>_tracker.json` and read by nothing but this module and the Tracker tab. NAV, allocation,
Active Holdings, the Actions Monitor, the cash ledger and the correlation matrix read only the tradelog and
positions ledger, so a tracked stock can never reach a live figure.

One entry per tracking episode (a stock may be tracked again after it is stopped):

  {"id", "ticker", "status": "open" | "closed", "note",
   "start": {"date", "data_date", "price", "price_src", "rank", "regime_score", "dynamic_n",
             "nifty_close", "snapshot": [[label, value], ...]},
   "held":  {"ticker", "rank", "start_close"} | None,       # lowest-ranked holding when tracking started
   "stop":  None | {"date", "data_date", "price", "price_src", "rank", "nifty_close", "held_close",
                    "path": {...}, "snapshot": [...]}}

`date` is the calendar day of the click; `data_date` is the latest close in the price workbook at that moment.
The tracked stock is measured from the price at the click (live when available) to the price at Stop (or the
current price while open). NIFTY 500 and the held stock are measured close to close over the same data dates,
because the workbook only has closing prices for them.
"""
import datetime
import json
import uuid

from webapp import settings
from webapp.core import actions, rankings
from webapp.core.storage import safe_write_json


class TrackerFileError(Exception):
    """The tracker file exists but cannot be read; never overwrite it in that state."""


def tracker_path(universe: str):
    return settings.DATA_DIR / f"{universe}_tracker.json"


def load(universe: str) -> list[dict]:
    path = tracker_path(universe)
    if not path.exists():
        return []
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise TrackerFileError(f"{path.name} could not be read ({e}); fix or move it before tracking.") from e
    if not isinstance(data, list):
        raise TrackerFileError(f"{path.name} is not a list of entries; fix or move it before tracking.")
    return data


def save(universe: str, entries: list[dict]) -> None:
    safe_write_json(tracker_path(universe), entries)


# ── building blocks ───────────────────────────────────────────────────────────────────────────────

def pct(end, start):
    """% change, None when either side is missing or the start is not positive."""
    end, start = rankings.finite(end), rankings.finite(start)
    if end is None or start is None or start <= 0:
        return None
    return (end / start - 1.0) * 100.0


def _last_close(series):
    if series is None:
        return None
    s = series.dropna()
    return rankings.finite(s.iloc[-1]) if not s.empty else None


def current_rank(bundle, ticker):
    if ticker not in bundle.result.index:
        return None
    r = rankings.finite(bundle.result.at[ticker, "RANK"])
    return int(r) if r is not None else None


def snapshot(bundle, cfg: dict, ticker: str):
    """The ticker's Full Rankings row as [[label, displayed value], ...] plus Blocked, or None if not ranked."""
    clenow, _ = rankings.load_clenow(cfg)
    ath, _ = rankings.load_ath(cfg)
    ret2y, _ = rankings.load_ret2y(cfg)
    rows = rankings.full_rankings_rows(bundle, "All", "RANK", len(bundle.result),
                                       float(cfg["rel_dd_breach_threshold"]), search=ticker,
                                       clenow=clenow, ath=ath, ret2y=ret2y)
    row = next((r for r in rows if r["ticker"] == ticker), None)
    if row is None:
        return None
    labels = [rankings.FULL_COLUMN_LABELS.get(c, c) for c in rankings.full_display_columns(bundle, clenow, ath, ret2y)]
    cols = [[label, value] for label, value in zip(labels, row["cells"])]
    cols.append(["Blocked", row["blocked"] or "—"])
    return cols


def weakest_holding(bundle, universe: str, exclude: str = None):
    """The lowest-ranked current holding (the one a new buy would have replaced): an unranked holding (fails a
    filter) counts as the lowest. None when nothing else is held."""
    held = [t for t in actions.current_holdings(universe) if t != exclude]
    if not held:
        return None

    def badness(t):
        r = current_rank(bundle, t)
        return (r is None, r or 0)

    worst = max(held, key=badness)
    return {"ticker": worst, "rank": current_rank(bundle, worst),
            "start_close": rankings.finite(bundle.latest_prices.get(worst))}


def path_stats(prices_df, ticker: str, start_price, after_iso: str, upto_iso: str) -> dict:
    """Best, worst and largest peak-to-trough drop of the ticker's closes after `after_iso` up to `upto_iso`,
    measured from `start_price` (%). Values are None until there is at least one close after the start."""
    out = {"best": None, "worst": None, "max_drop": None, "n_closes": 0}
    start = rankings.finite(start_price)
    if start is None or start <= 0 or ticker not in prices_df.index:
        return out
    row = prices_df.loc[ticker]
    closes = [rankings.finite(v) for c, v in row.items() if after_iso < rankings.iso(c) <= upto_iso]
    closes = [c for c in closes if c is not None and c > 0]
    if not closes:
        return out
    peak, max_drop = start, 0.0
    for c in closes:
        peak = max(peak, c)
        max_drop = min(max_drop, (c / peak - 1.0) * 100.0)
    return {"best": (max(closes) / start - 1.0) * 100.0, "worst": (min(closes) / start - 1.0) * 100.0,
            "max_drop": max_drop, "n_closes": len(closes)}


# ── start / stop ──────────────────────────────────────────────────────────────────────────────────

def open_entry_for(entries: list[dict], ticker: str):
    return next((e for e in entries if e["ticker"] == ticker and e["status"] == "open"), None)


def new_entry(bundle, cfg: dict, universe: str, ticker: str, price: float, price_src: str,
              note: str = "", today: datetime.date = None) -> dict:
    today = today or datetime.date.today()
    return {
        "id": uuid.uuid4().hex[:12],
        "ticker": ticker,
        "status": "open",
        "note": (note or "").strip()[:200],
        "start": {
            "date": today.isoformat(),
            "data_date": rankings.iso(bundle.dates[-1]),
            "price": round(float(price), 2),
            "price_src": price_src,
            "rank": current_rank(bundle, ticker),
            "regime_score": round(float(bundle.regime_score), 4),
            "dynamic_n": int(bundle.regime_detail["dynamic_n"]),
            "nifty_close": _last_close(getattr(bundle, "nifty", None)),
            "snapshot": snapshot(bundle, cfg, ticker),
        },
        "held": weakest_holding(bundle, universe, exclude=ticker),
        "stop": None,
    }


def stop_entry(entry: dict, bundle, cfg: dict, price: float, price_src: str,
               today: datetime.date = None) -> dict:
    today = today or datetime.date.today()
    data_date = rankings.iso(bundle.dates[-1])
    held = entry.get("held")
    entry["status"] = "closed"
    entry["stop"] = {
        "date": today.isoformat(),
        "data_date": data_date,
        "price": round(float(price), 2),
        "price_src": price_src,
        "rank": current_rank(bundle, entry["ticker"]),
        "nifty_close": _last_close(getattr(bundle, "nifty", None)),
        "held_close": rankings.finite(bundle.latest_prices.get(held["ticker"])) if held else None,
        "path": path_stats(bundle.prices_df, entry["ticker"], entry["start"]["price"],
                           entry["start"]["data_date"], data_date),
        "snapshot": snapshot(bundle, cfg, entry["ticker"]),
    }
    return entry


# ── what the Tracker tab shows ────────────────────────────────────────────────────────────────────

def metrics(entry: dict, bundle, prices: dict, today: datetime.date = None) -> dict:
    """Display figures for one entry. Open entries are measured to now (`prices`: effective prices, i.e. the
    last close or a refreshed live price); closed entries are frozen at Stop."""
    today = today or datetime.date.today()
    s, held, t = entry["start"], entry.get("held"), entry["ticker"]
    if entry["status"] == "closed":
        st = entry["stop"]
        end_price, end_nifty, held_end = st["price"], st["nifty_close"], st.get("held_close")
        end_date, end_rank, path = st["date"], st.get("rank"), st.get("path") or {}
    else:
        end_price = prices.get(t) or bundle.latest_prices.get(t)
        end_nifty = _last_close(getattr(bundle, "nifty", None))
        held_end = bundle.latest_prices.get(held["ticker"]) if held else None
        end_date, end_rank = today.isoformat(), current_rank(bundle, t)
        path = path_stats(bundle.prices_df, t, s["price"], s["data_date"], rankings.iso(bundle.dates[-1]))
    ret = pct(end_price, s["price"])
    nifty_ret = pct(end_nifty, s.get("nifty_close"))
    held_ret = pct(held_end, held.get("start_close")) if held else None
    return {
        "id": entry["id"], "ticker": t, "status": entry["status"], "note": entry.get("note", ""),
        "start_date": s["date"], "start_price": s["price"], "start_src": s.get("price_src"),
        "start_rank": s.get("rank"), "end_date": end_date, "end_price": rankings.finite(end_price),
        "end_rank": end_rank,
        "days": (datetime.date.fromisoformat(end_date) - datetime.date.fromisoformat(s["date"])).days,
        "ret": ret, "nifty_ret": nifty_ret,
        "nifty_gap": ret - nifty_ret if ret is not None and nifty_ret is not None else None,
        "held_ticker": held["ticker"] if held else None, "held_ret": held_ret,
        "held_gap": ret - held_ret if ret is not None and held_ret is not None else None,
        "best": path.get("best"), "worst": path.get("worst"), "max_drop": path.get("max_drop"),
    }
