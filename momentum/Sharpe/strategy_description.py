"""
Description tab content -- one source for the Streamlit dashboards (sharpe_dashboard.py,
sharpe_dashboard_dhan.py) and the Flask webapp, so the three can never disagree.

The text explains the strategy as it is actually implemented (momentum_lib.py / Sharpe.py), and the
numbers that come from Configuration (capital, positions, thresholds ...) are filled in from the
live config rather than typed in, so the page stays right when a setting changes.

Usage
-----
    import strategy_description as sd
    sections = sd.build_sections(cfg, live=None)
        cfg  : a dict with the keys of momentum_lib.CONFIG_DEFAULTS (load_config() output, or the
               dashboard's active session values)
        live : optional {"regime_score": float, "dynamic_n": int, "allow_new": bool} -> adds a
               "right now" line to the regime section

    Streamlit :  for s in sections:
                     with st.expander(s["title"], expanded=True):
                         st.markdown(sd.section_markdown(s))
    Flask     :  render the same `sections` with sd.inline_html() for text (see description.html)

A section is {"id", "title", "blocks"}; a block is one of
    {"type": "p",       "text": str}
    {"type": "ul"/"ol", "items": [str]}
    {"type": "table",   "header": [str], "rows": [[str]]}
    {"type": "formula", "text": str}          (monospace, multi-line)
    {"type": "note",    "text": str}
Inline text may use **bold** and `code` only. Avoid "$" and "|" in text (Markdown math / tables).
"""
from __future__ import annotations

import html as _html
import re

import momentum_lib as ml

# ── formatting helpers ───────────────────────────────────────────────────────


def inr(x) -> str:
    """Rs 30,00,000 -- Indian digit grouping."""
    try:
        n = int(round(float(x)))
    except (TypeError, ValueError):
        return "n/a"
    s, sign = str(abs(n)), "-" if n < 0 else ""
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return f"{sign}Rs {s}"


def _g(x) -> str:
    return f"{float(x):g}"


def target_n(score: float, min_n: int, max_n: int, full_score: float) -> int:
    """The same mapping as momentum_lib.compute_regime_score: linear from min_n at score 0 up to
    max_n at `full_score`, flat above it (rounded down)."""
    return int(min_n + min(score / full_score, 1.0) * (max_n - min_n))


def _on_off(flag) -> str:
    return "On" if flag else "Off"


# ── content ──────────────────────────────────────────────────────────────────


def build_sections(cfg: dict, live: dict | None = None) -> list[dict]:
    c = dict(ml.CONFIG_DEFAULTS)
    c.update({k: v for k, v in (cfg or {}).items() if v is not None})
    capital = float(c["capital"])
    min_n, max_n = int(c["min_n"]), int(c["max_n"])
    entry, full = ml.regime_band(c)
    max_pos = capital / max_n if max_n else 0.0
    max_pos_pct = 100.0 / max_n if max_n else 0.0
    w = ml.DEFAULT_SIGNAL_WEIGHTS
    min_to = float(c["min_turnover"])
    min_cmp, min_mcap = float(c["min_cmp"] or 0), float(c["min_market_cap"] or 0)
    circuit_on, circuit_n = bool(c["circuit_filter_enabled"]), int(c["circuit_threshold"])
    reldd = float(c["rel_dd_breach_threshold"])
    rank_buf = int(c["hold_rank_buffer"])
    fixed = {"hold_days": 28, "floor": -25, "rfr": 7, "cash": 6}

    S: list[dict] = []

    # 1 ── overview ────────────────────────────────────────────────────────────
    S.append({"id": "overview", "title": "What this strategy is", "blocks": [
        {"type": "p", "text": "**Sharpe Momentum** is a long-only, rules-based momentum strategy for NSE-listed "
                              "equities. Every stock in the chosen universe is scored on how smoothly it has "
                              "risen (return per unit of volatility, not raw return), the best-ranked eligible "
                              "names are held, and the number of names held rises and falls with the health of "
                              "the overall market. Whatever is not invested sits in a liquid fund earning "
                              f"{fixed['cash']}% a year."},
        {"type": "p", "text": "The idea in four steps: **Rank** every stock by risk-adjusted momentum, **Filter** out "
                              "anything illiquid, too far off its high or otherwise untradable, **Size** each "
                              "position by its volatility under a hard cap, and let a **Dynamic Regime** score decide "
                              "how many positions the portfolio may hold and whether new buys are allowed at all."},
        {"type": "ul", "items": [
            "**Style:** cross-sectional momentum, risk-adjusted (Sharpe-based), long-only, no leverage or shorting.",
            "**Universe:** whichever price workbook is selected in Configuration (for example `NSEAll`, about 2,600 "
            "listed stocks). The NIFTY 500 index is the benchmark.",
            "**Rhythm:** a weekly review (the Monday rebalance). Prices are daily closes; nothing is traded intraday.",
            "**Portfolio size:** dynamic, between the Min and Max Positions set in Configuration "
            f"(currently {min_n} to {max_n}).",
            "**Idle money:** earns the liquid-fund yield "
            f"({fixed['cash']}% a year) and is counted in the performance tracker.",
        ]},
    ]})

    # 2 ── weekly workflow ─────────────────────────────────────────────────────
    S.append({"id": "workflow", "title": "The weekly routine", "blocks": [
        {"type": "ol", "items": [
            "**Refresh the data and rankings.** Run `Sharpe.py <UNIVERSE> --update` (prices and volume come from "
            "Dhan). It scores the universe, evaluates the exit rules, records the day's portfolio value and "
            "writes `<UNIVERSE>_rankings.xlsx`.",
            "**Read the Dashboard.** The regime header shows how healthy the market is and how many positions are "
            "allowed; the breakdowns show why.",
            "**Open the Actions Monitor.** The status dot turns red if any held stock must be sold. It lists the "
            "exits, the number of free slots and the new-entry candidates with suggested amounts and quantities.",
            "**Trade, then log it.** Place the orders with your broker and record each one in the **Tradelog**. The "
            "tradelog is the single source of truth for what you hold.",
            "**Refresh live prices** on the Dashboard whenever you want a current mark-to-market view of the "
            "portfolio (this does not change rankings, which use daily closes).",
        ]},
        {"type": "note", "text": "Sharpe.py only recommends. It never writes your positions: a stock becomes a "
                                 "holding only when the buy is logged in the Tradelog."},
    ]})

    # 3 ── data ────────────────────────────────────────────────────────────────
    S.append({"id": "data", "title": "Data and universe", "blocks": [
        {"type": "ul", "items": [
            "**Prices and volume:** daily closing prices and traded volume for every stock, fetched from Dhan "
            "(Yahoo Finance is the fallback source). The benchmark row is the NIFTY 500 price index.",
            "**Minimum history:** a stock needs at least 90% of the days in a window to be scored for that window. "
            "A window it cannot be scored on gets a neutral Z-score of 0 (the universe average), so newer listings are "
            "not dropped, merely not rewarded for a window they lack.",
            "**Reference data:** `STOCKDB.csv` supplies the NSE series (EQ or not), circuit band, market cap and cap "
            "tier; `SECTOR.csv` maps each symbol to an industry for the sector donut (missing symbols show as "
            "Unclassified).",
            "**All-time high:** the price workbook holds only 1 to 2 years, so Sharpe.py backfills each stock's full "
            "closing-price history once and keeps the highest close in `ATH_cache.json`. Closes are used as the data "
            "provider supplies them, with no extra split or bonus adjustment.",
            "**2-year return:** the same idea for the 2Y Ret column: the price from two years ago is not in the "
            "workbook, so Sharpe.py fetches it once per stock into `RET2Y_cache.json` (re-fetched monthly).",
        ]},
    ]})

    # 4 ── scoring ─────────────────────────────────────────────────────────────
    S.append({"id": "scoring", "title": "Scoring: how stocks are ranked", "blocks": [
        {"type": "p", "text": "The ranking score is the **Sharpe composite** (`COMPOSITE`, also called `SHARPE_ALL`). It "
                              "is built in four steps."},
        {"type": "ol", "items": [
            "**Sharpe ratio per window.** For each of four look-back windows the stock's daily log returns, less the "
            f"daily risk-free rate ({fixed['rfr']}% a year), are averaged and divided by their standard deviation, "
            "then annualised.",
            "**Cross-sectional Z-score.** Each window's Sharpe is standardised across the whole universe (mean 0, "
            "standard deviation 1), so a score always means \"how many standard deviations better than the average "
            "stock\".",
            "**Equal-weighted composite.** The four Z-scores are averaged. Short and long windows count equally, so "
            "a stock must be strong over several horizons, not just recently.",
            "**Rescale and rank.** The composite is mapped to a positive scale and eligible stocks are ranked from "
            "highest to lowest. Rank 1 is the strongest.",
        ]},
        {"type": "formula", "text":
            "Sharpe(window) = mean(daily log return - rf_daily) / stdev(daily log return - rf_daily) x sqrt(252)\n"
            "Z(window)      = (Sharpe - universe mean) / universe stdev\n"
            "COMPOSITE      = mean(Z_12M, Z_9M, Z_6M, Z_3M)\n"
            "scale          = COMPOSITE + 1          if COMPOSITE >= 0\n"
            "                 1 / (1 - COMPOSITE)    if COMPOSITE <  0"},
        {"type": "table", "header": ["Window", "Trading days", "Weight in the composite"], "rows": [
            ["12 months", "252", "25%"], ["9 months", "189", "25%"],
            ["6 months", "126", "25%"], ["3 months", "63", "25%"]]},
        {"type": "p", "text": "**Display-only measures.** These appear in Full Rankings to give context. They are "
                              "**not** used to rank stocks, to size positions or to trigger exits."},
        {"type": "table", "header": ["Column", "What it tells you"], "rows": [
            ["Sharpe 12/6/3M (`SHARPE_3`)", "The same Z-score idea averaged over 12, 6 and 3 months only (the 9-month "
                                           "window left out). A cross-check on the main composite."],
            ["Res Mom (`RES_MOM`)", "Residual momentum: the stock's return that is not explained by the market. Each "
                                    "window regresses the stock's excess returns on NIFTY 500's, skips the most recent "
                                    "21 trading days (to avoid short-term reversal) and scores alpha divided by "
                                    "residual volatility. The four windows are Z-scored and averaged."],
            ["Clenow Score", "Trend quality: the annualised slope of a straight line fitted to the log of the last 90 "
                             "closes, multiplied by the fit's R-squared. High means a steep, orderly trend."],
            ["Beta", "Sensitivity to NIFTY 500 over the last 252 days (1.0 moves with the market)."],
            ["% From 52H", "Distance of the last close from its 52-week high (0 at the high, negative below it). "
                            "Also drives eligibility and one of the exits, below."],
            ["Rel 52H DD", "The stock's % From 52H minus NIFTY 500's. Negative means the stock is further below its "
                           "peak than the market is below its own."],
            ["% From ATH", "Distance of the last close from its highest close on record."],
            ["2Y Ret", "Last close divided by the close two years earlier, shown as a multiple (2.00x = doubled, "
                       "0.50x = halved; the rankings workbook keeps it in %). The same calendar date two years back, "
                       "or the last close before it on a holiday. A stock listed less than two years ago uses its first "
                       "close; with under about six months of history it is blank. Prices are not adjusted for splits or "
                       "bonuses, so an amber / warning-marked value had a one-day move of -25% or worse (or 2x or better) "
                       "inside the window and may reflect a corporate action rather than a real return."],
            ["MDTV 12M (Cr)", "Median daily traded value (close x volume) in Rs crore over the last 252 trading days. "
                              "Blank with under 20 days of data. Unlike the others in this table, the same figure also "
                              "feeds the Liquidity (MDTV) filter below."],
            ["Circuit Hits (UC/LC)", "Days in the last 252 that closed at the upper / lower circuit, using the stock's "
                                     "current price band (5% if unlisted). \"No band\" stocks have no circuit limit. "
                                     "The optional circuit filter below uses the total."],
        ]},
    ]})

    # 5 ── eligibility ─────────────────────────────────────────────────────────
    S.append({"id": "eligibility", "title": "Eligibility filters", "blocks": [
        {"type": "p", "text": "Only stocks that pass the **master gate** receive a rank at all. A held stock that stops "
                              "passing it loses its rank and is flagged to sell (see Exit rules)."},
        {"type": "table", "header": ["Filter", "Rule", "Current setting"], "rows": [
            ["Near the 52-week high", f"Last close within {abs(fixed['floor'])}% of the 52-week high "
                                     f"(`% From 52H` >= {fixed['floor']})", "Fixed"],
            ["Liquidity (MDTV)", "Median daily turnover (close x volume, in Rs crore) at or above the minimum over "
                                 "the last 252 days (all days available for a newer listing, at least 20). Skipped "
                                 "if the data has no volume sheet.",
             "0 (off)" if min_to <= 0 else f"Rs {_g(min_to)} crore"],
            ["Series EQ only", "Only NSE's regular EQ series; trade-for-trade and other series are excluded. A stock "
                               "missing from `STOCKDB.csv` counts as EQ.", _on_off(c["eq_series_filter"])],
            ["Circuit-hit frequency", "Excludes stocks that closed at their upper or lower circuit on too many of the "
                                      "last 252 sessions.",
             f"Excluded at {circuit_n} or more days" if circuit_on else "Off"],
        ]},
        {"type": "p", "text": "**Entry-only gates.** These two block a stock from being *bought* but never force a held "
                              "stock out, and they do not remove the rank."},
        {"type": "table", "header": ["Filter", "Rule", "Current setting"], "rows": [
            ["Minimum price", "Last close at or above the minimum, in rupees.",
             "Off" if min_cmp <= 0 else f"Rs {_g(min_cmp)}"],
            ["Minimum market cap", "Market cap (from `STOCKDB.csv`) at or above the minimum, in Rs crore. A stock "
                                   "missing from the file fails; a recorded value of exactly 0 is treated as unknown "
                                   "and passes.",
             "Off" if min_mcap <= 0 else f"Rs {_g(min_mcap)} crore"],
        ]},
        {"type": "note", "text": "Full Rankings greys out the stocks the current Configuration blocks from purchase "
                                 "and shows the reason in a Blocked column."},
    ]})

    # 6 ── regime ──────────────────────────────────────────────────────────────
    gate_s = _g(entry)
    full_s = _g(full)
    example_scores = sorted({0.0, 0.2, entry, 0.5, 0.6, full, 1.0})
    ex_rows = []
    for s in example_scores:
        tn = target_n(s, min_n, max_n, full)
        note = []
        if s == entry:
            note.append("entry gate")
        if s == full:
            note.append("full size")
        if s < entry:
            note.append("no new buys")
        ex_rows.append([f"{s:.2f}", str(tn), ", ".join(note) or "new buys allowed"])
    if bool(c.get("regime_on_filtered_universe", False)):
        measured = ("Your Configuration measures it only on the stocks that pass minimum turnover, minimum price and "
                    f"minimum market cap; if fewer than {ml.MIN_REGIME_UNIVERSE} stocks pass, the whole universe is used.")
    else:
        measured = ("It deliberately looks at the entire universe, not only the stocks that are tradable under your "
                    "filters, because it answers \"how healthy is the market?\" rather than \"what can I buy?\". "
                    "Configuration can switch it to the filtered universe instead.")
    regime_blocks = [
        {"type": "p", "text": "The **regime score** (0 to 1) measures how healthy the whole market is, using breadth: "
                              "how many stocks are in uptrends, not just where one index sits. " + measured
                              + " The Dashboard's **Regime Universe** tile shows stocks measured / stocks in the universe."},
        {"type": "table", "header": ["Signal", "Weight", "Measures"], "rows": [
            ["EMA50 breadth", f"{w['ema50_breadth']:.0%}", "Share of stocks whose last close is above their own "
                                                          "50-day exponential moving average."],
            ["EMA trend breadth", f"{w['ema_trend_breadth']:.0%}", "Share of stocks whose 50-day EMA is above their "
                                                                  "200-day EMA (an established uptrend)."],
            ["52-week-high breadth", f"{w['breadth']:.0%}", "Share of stocks within 25% of their 52-week high."],
            ["Momentum breadth", f"{w['momentum']:.0%}", "Of the stocks within 25% of their high, the share with a "
                                                         "composite score above 1.5 on the rescaled composite, i.e. an average Z-score of about +0.5 or better "
                                                         "(strong, not merely alive)."],
        ]},
        {"type": "formula", "text":
            "regime_score = 0.35 x EMA50_breadth + 0.25 x EMA_trend_breadth\n"
            "             + 0.25 x 52H_breadth  + 0.15 x momentum_breadth\n"
            f"target_N     = Min Positions + min(score / {full_s}, 1) x (Max Positions - Min Positions)   (rounded down)"},
        {"type": "ul", "items": [
            f"**Entry gate (lower limit {gate_s}).** Below this score no new positions are opened. Exits are still "
            "evaluated normally, so the portfolio shrinks as stocks are sold and the freed cash earns the liquid-fund "
            "yield.",
            f"**Full-size score (upper limit {full_s}).** The target number of positions rises in a straight line from "
            f"{min_n} at a score of 0 to {max_n} at {full_s}, and stays at {max_n} above that.",
            "**Both limits are set in Configuration** (Regime Score Band) and shared by Sharpe.py and all three "
            "dashboards. An inconsistent pair (lower above upper, or outside 0 to 1) falls back to 0.40 / 0.75.",
        ]},
        {"type": "p", "text": f"With your current settings (Min {min_n}, Max {max_n}, band {gate_s} to {full_s}) the "
                              "target number of positions works out as follows."},
        {"type": "table", "header": ["Regime score", "Target positions", "Status"], "rows": ex_rows},
    ]
    if live and live.get("regime_score") is not None:
        regime_blocks.append({"type": "note", "text":
            f"Right now: regime score **{float(live['regime_score']):.2f}**, target **{int(live['dynamic_n'])}** "
            f"positions, new buys **{'allowed' if live.get('allow_new') else 'blocked'}**."})
    regime_blocks.append({"type": "p", "text":
        "**Context shown beside the score (not part of it):** the live India VIX, the one-day advancer/decliner ratio, "
        "a trend chart of the daily regime score, and a Market Cap Momentum Breakdown showing, per cap tier, the "
        "share of stocks with a positive 63-day return and with a positive 21-day return. The change between the "
        "two says whether short-term momentum is improving (green) or fading (red) in that tier."})
    S.append({"id": "regime", "title": "Regime score and portfolio size", "blocks": regime_blocks})

    # 7 ── sizing ──────────────────────────────────────────────────────────────
    S.append({"id": "sizing", "title": "Position sizing", "blocks": [
        {"type": "p", "text": "Positions are sized by **inverse volatility with a hard cap**: steadier stocks get larger "
                              "positions, wilder ones smaller, and no single stock can exceed the cap."},
        {"type": "ol", "items": [
            f"**Cap per position** = Portfolio Capital / Max Positions = {inr(capital)} / {max_n} = "
            f"**{inr(max_pos)}** ({max_pos_pct:.1f}% of capital). It is derived, not a separate setting, so changing "
            "capital or Max Positions moves it automatically.",
            "**Open slots** = the regime's target number of positions minus the stocks you still hold after this "
            "week's exits.",
            "**Candidates** = the best-ranked stocks you do not already hold, skipping any blocked by the "
            "entry-only or master filters, until the open slots are filled. It reaches past the target rank when it "
            "has to, because a stock you hold can rank below the cut-off without being sold.",
            "**Raw weight** of each candidate = its composite score divided by its average annualised volatility "
            "(the mean over the 12, 9, 6 and 3-month windows).",
            "**Normalise and cap.** Weights are scaled to add to 100% across the candidates, converted to rupees of "
            "capital, and each is limited to the cap.",
            "**Fit to cash.** Available cash = Portfolio Capital minus the cost of the stocks kept after exits. If the "
            "capped amounts exceed it, every amount is scaled down pro rata; the page warns when this happens.",
            "**Quantity** = whole shares affordable at the latest price (rounded down).",
        ]},
        {"type": "formula", "text":
            "raw_weight(stock) = COMPOSITE / mean(annualised volatility over 252, 189, 126, 63 days)\n"
            "amount(stock)     = min( raw_weight / sum(raw_weights) x Capital , Capital / Max Positions )"},
        {"type": "ul", "items": [
            "Money not allocated stays as cash and is treated as earning "
            f"{fixed['cash']}% a year in the performance tracker.",
            "Existing holdings are not trimmed or topped up to match target weights: a position changes only when an "
            "exit rule fires. The cap governs new buys.",
            "The donut charts on the Dashboard show the portfolio by market-cap tier and by sector at current "
            "market value, with an Unclassified slice for anything not mapped.",
        ]},
    ]})

    # 8 ── exits ───────────────────────────────────────────────────────────────
    S.append({"id": "exits", "title": "Exit rules", "blocks": [
        {"type": "p", "text": f"Every held stock is checked against the rules below in order; the first match wins. "
                              f"A **hold lock** of {fixed['hold_days']} calendar days from the first buy protects "
                              "a new position from the two softer rules, so a recent buy is not sold on a short "
                              "wobble in rank."},
        {"type": "table", "header": ["Trigger", "Condition", "Hold lock", "Action"], "rows": [
            ["52H breach (`52H_BREACH`)", f"Last close more than {abs(fixed['floor'])}% below the 52-week high",
             "Overrides it", "Sell immediately"],
            ["Eligibility breach (`CIRCUIT_BREACH`, `SERIES_BREACH`, `ADTV_BREACH`, `FILTER_BREACH`)",
             "The stock fails the circuit-hit, Series EQ or liquidity filter, or has no rank for another reason "
             "(for example missing data)", "Overrides it", "Sell immediately"],
            ["Relative drawdown (`REL_DD_BREACH`)", f"`Rel 52H DD` below {_g(reldd)}%: the stock is falling further "
                                                    "from its peak than the market is from its own",
             "Respected", "Sell after the lock; shown as Locked until then"],
            ["Rank drop (`RANK_EXIT`)", f"Rank worse than {rank_buf}", "Respected",
             "Sell after the lock; shown as Locked until then"],
            ["Healthy", "None of the above", "-", "Hold"],
        ]},
        {"type": "ul", "items": [
            "**Min price and Min market cap never cause an exit.** They only stop new purchases.",
            f"**The rank buffer ({rank_buf}) is deliberately far looser than the number of positions.** A stock is "
            "kept while it stays inside this wide band, which avoids selling good holdings for small rank changes. "
            "It is a manual setting and does not scale with Max Positions.",
            "**A weak market does not force sales by itself.** A low regime score stops new buys and lowers the "
            "target, but holdings leave only through the rules above.",
            "The Actions Monitor status dot is red whenever any stock is in a sell state.",
        ]},
    ]})

    # 9 ── configuration reference ─────────────────────────────────────────────
    S.append({"id": "config", "title": "Configuration reference", "blocks": [
        {"type": "p", "text": "These are the settings on the Configuration tab. Saved settings are written to "
                              "`dashboard_config.json` and shared by Sharpe.py, both dashboards and the webapp."},
        {"type": "table", "header": ["Setting", "What it does", "Current value"], "rows": [
            ["Input file", "The price workbook, which also fixes the universe and the file names used for the "
                           "tradelog, rankings and history.", str(c.get("file", ""))],
            ["Portfolio capital", "Total capital the strategy sizes against, including cash.", inr(capital)],
            ["Min positions", "Target number of positions when the regime score is 0.", str(min_n)],
            ["Max positions", "Target number of positions at or above the full-size score. Also fixes the position "
                              "cap.", str(max_n)],
            ["Max position size", "Derived: capital / max positions.", f"{inr(max_pos)} ({max_pos_pct:.1f}%)"],
            ["Min median daily turnover", "Liquidity filter in Rs crore (12-month median).",
             "Off" if min_to <= 0 else _g(min_to)],
            ["Min current price", "Entry-only filter in rupees. 0 turns it off.", "Off" if min_cmp <= 0 else _g(min_cmp)],
            ["Min market cap", "Entry-only filter in Rs crore. 0 turns it off.", "Off" if min_mcap <= 0 else _g(min_mcap)],
            ["Series EQ only", "Excludes non-EQ series from the ranking.", _on_off(c["eq_series_filter"])],
            ["Circuit-hit filter", "Excludes stocks that hit the circuit on too many of the last 252 days.",
             f"On, {circuit_n} days" if circuit_on else "Off"],
            ["Rel 52H DD breach", "Relative-drawdown exit threshold, in percentage points.", f"{_g(reldd)}%"],
            ["Rank buffer", "Rank beyond which a held stock is sold once the hold lock has passed.", str(rank_buf)],
            ["Regime band, lower limit", "Score below which new buys stop.", gate_s],
            ["Regime band, upper limit", "Score at which the target reaches max positions.", full_s],
        ]},
        {"type": "p", "text": "**Fixed in the code (not editable in the app):**"},
        {"type": "table", "header": ["Parameter", "Value"], "rows": [
            ["Risk-free rate used in Sharpe", f"{fixed['rfr']}% a year"],
            ["Look-back windows", "12, 9, 6 and 3 months (252, 189, 126, 63 trading days)"],
            ["52-week-high eligibility floor", f"{fixed['floor']}%"],
            ["Hold lock", f"{fixed['hold_days']} calendar days"],
            ["Regime signal weights", "35% / 25% / 25% / 15%"],
            ["Momentum-breadth composite cut-off", "1.5"],
            ["Liquid-fund yield on idle cash", f"{fixed['cash']}% a year"],
        ]},
    ]})

    # 10 ── tabs ───────────────────────────────────────────────────────────────
    S.append({"id": "tabs", "title": "What each tab is for", "blocks": [
        {"type": "table", "header": ["Tab", "Purpose"], "rows": [
            ["Dashboard", "Regime header and breakdown, market-cap momentum breakdown, the real-time mark-to-market "
                          "boxes, the market-cap and sector donuts, and the Active Holdings table (click a row to "
                          "prefill the Tradelog form)."],
            ["Actions Monitor", "The week's to-do list: exits required, open slots, and new-entry candidates with "
                                "suggested amounts and quantities. All positions are listed with their status."],
            ["Tradelog", "Record buys and sells (edit or delete if you made a mistake). Holdings, average cost, "
                         "first-buy date and realised and unrealised profit are all derived from it."],
            ["Cash Ledger", "Deposits, withdrawals, dividends, interest and fees. Net cash contributed is deposits "
                            "plus realised profit."],
            ["Full Rankings", "The whole universe with scores, filters and the display-only measures. Filter by "
                              "eligibility, sort, search by ticker, or show current holdings only."],
            ["Configuration", "Every adjustable setting described above, plus the read-only strategy parameters."],
            ["Performance Tracker", "Portfolio value against the NIFTY 500 benchmark, both starting at 100, with "
                                    "alpha, maximum drawdown and the 50-day average of the portfolio value. Above the "
                                    "graph: Sharpe, Sortino, volatility, beta, information ratio and up and down capture. "
                                    "CAGR and Calmar stay blank until a year of history exists."],
            ["Co-relation Matrix", "How closely your holdings move together: full-year correlation (252 days) below "
                                   "the diagonal, and the last 60 days above it, coloured by how much it changed."],
            ["Tracker (webapp only)", "Stocks you follow from a given day without buying them, e.g. a top-N name "
                                      "with no free slot. Started with Track on Full Rankings, which records the price "
                                      "and that stock's Full Rankings row; Stop freezes the result. Compares the stock "
                                      "with NIFTY 500 and with your lowest-ranked holding at the start. Not part of the "
                                      "portfolio: it never affects NAV, allocation or any live figure."],
            ["Description", "This page."],
        ]},
        {"type": "p", "text": "**Row colours in Full Rankings:** green = ranked inside the regime's target number of "
                              "positions; red tint = relative-drawdown breach; grey text on white = outside the 52-week-high "
                              "floor; grey text on a grey background = blocked from purchase by the current "
                              "Configuration."},
    ]})

    # 11 ── performance ────────────────────────────────────────────────────────
    S.append({"id": "performance", "title": "How performance is measured", "blocks": [
        {"type": "ul", "items": [
            "**Daily portfolio value** starts at 100. Each day's return is the quantity-weighted return of the stocks "
            "held, scaled by the invested fraction (holdings divided by Max Positions), plus the idle-cash share "
            f"earning {fixed['cash']}% a year. A stock bought after the previous reference date is measured from "
            "your entry price, not credited with the move before you owned it.",
            "**Benchmark** is NIFTY 500 over the same dates, also starting at 100. Alpha is the portfolio's total "
            "return minus the benchmark's.",
            "**Drawdown** is measured on the daily portfolio value against its running peak.",
            "Only days on which Sharpe.py ran are recorded, so the curve begins the first day it was run and can show "
            "gaps if it was not run.",
        ]},
    ]})

    # 12 ── caveats ────────────────────────────────────────────────────────────
    S.append({"id": "caveats", "title": "Things to keep in mind", "blocks": [
        {"type": "ul", "items": [
            "**Momentum can reverse sharply**, especially in small and illiquid stocks and around market turning "
            "points. The filters and the regime gate reduce this risk; they do not remove it.",
            "**Rankings are as of the last close** and the last Sharpe.py run. Live prices on the Dashboard are for "
            "valuation only. Re-run Sharpe.py to refresh scores, ranks and exit flags.",
            "**Data quirks:** a stock Dhan cannot match (renames, demergers) has no prices and is reported as "
            "unmatched. This tool applies no split or bonus adjustment of its own: closes are used as the data "
            "provider supplies them, so check an all-time-high figure for a stock that has had such an event.",
            "**This is a personal decision-support tool.** It applies a fixed rule set to price and volume data. It "
            "does not consider fundamentals, news, taxes or transaction costs and is not investment advice.",
        ]},
    ]})

    return S


# ── renderers ────────────────────────────────────────────────────────────────

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`]+)`")


def inline_html(text: str) -> str:
    """HTML-escape `text`, then turn **bold** and `code` into tags. The result is safe to mark |safe."""
    out = _html.escape(str(text), quote=True)
    out = _CODE.sub(r"<code>\1</code>", out)
    return _BOLD.sub(r"<strong>\1</strong>", out)


def _md_cell(text) -> str:
    return str(text).replace("|", "/").replace("\n", " ")


def block_markdown(b: dict) -> str:
    t = b["type"]
    if t in ("p", "note"):
        return ("> " if t == "note" else "") + b["text"]
    if t == "ul":
        return "\n".join(f"- {i}" for i in b["items"])
    if t == "ol":
        return "\n".join(f"{n}. {i}" for n, i in enumerate(b["items"], 1))
    if t == "table":
        head = "| " + " | ".join(_md_cell(h) for h in b["header"]) + " |"
        rule = "|" + "|".join(" --- " for _ in b["header"]) + "|"
        rows = ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in b["rows"]]
        return "\n".join([head, rule] + rows)
    if t == "formula":
        return "```text\n" + b["text"] + "\n```"
    raise ValueError(f"unknown block type {t!r}")


def section_markdown(section: dict) -> str:
    """One section as Markdown (blank line between blocks), for st.markdown()."""
    return "\n\n".join(block_markdown(b) for b in section["blocks"])
