#!/usr/bin/env python3
"""SPX Altimeter (global, public) — daily data updater for GitHub Actions.

Writes these public JSON files, no personal data, no LINE dependency:
  data/latest.json — current altitude, level, channel prices (mirrors N100's
                      latest.json but with no personal fields)
  data/weeks.json   — recent weekly + daily bars, for the chart to splice in
                      after the page's embedded data goes stale (same technique
                      as the private N100 deployment's weeks.json)
  data/history.json — month-end closes since 1932-06, for the historical rank

Run by .github/workflows/update.yml on a daily cron. No secrets required —
Yahoo Finance's chart endpoint is public and unauthenticated.
"""
import datetime
import json
import math
import os
import sys
import time
import urllib.request

AU = -133.011205444447
BU = 0.070173684970
WIDTH = 1.487041168721

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
YAHOO = ("https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC"
         "?range=2y&interval=1d")
RECENT_WEEKS = 110
RECENT_DAYS = 400
# Yahoo stamps ^GSPC's final close 20-30 minutes after the 16:00 ET bell
# (e.g. 21:26 UTC for a 21:00 UTC close), so a same-day bar is not treated as
# final until this long after the regular session ends.
SETTLE_SEC = 45 * 60


def days_in_month(y, m):
    return (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.date(y, m, 1)).days


def t_of(d):
    return d.year + (d.month - 1) / 12.0 + (d.day - 1) / (days_in_month(d.year, d.month) * 12.0)


def level_price(t, pct):
    return math.exp(AU + BU * t - WIDTH * (1 - pct / 100.0))


def position(price, t):
    return (math.log(price) - (AU + BU * t) + WIDTH) / WIDTH * 100.0


def drop_unfinished(rows, meta, now_ts):
    """Drop the last daily bar if its US regular session has not finished
    (plus SETTLE_SEC), so an in-progress price is never published as a close.

    GitHub's scheduled runs can start many hours late; one that lands inside
    US trading hours would otherwise see a partial bar as the latest row.
    Uses Yahoo's own session times (meta.currentTradingPeriod.regular), which
    also cover early-close days. Without them, a same-UTC-day bar counts as
    unfinished until 21:45 UTC (the winter close plus the settle margin).
    """
    if not rows:
        return rows
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    start, end = reg.get("start"), reg.get("end")
    if start is not None and end is not None:
        session_day = datetime.datetime.fromtimestamp(start, datetime.timezone.utc).date()
        unfinished = rows[-1][0] == session_day and now_ts < end + SETTLE_SEC
    else:
        now = datetime.datetime.fromtimestamp(now_ts, datetime.timezone.utc)
        unfinished = rows[-1][0] == now.date() and (now.hour, now.minute) < (21, 45)
    return rows[:-1] if unfinished else rows


def fetch(now_ts=None):
    req = urllib.request.Request(YAHOO, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        d = json.load(r)
    res = d["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    ts = res["timestamp"]
    rows = [(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date(), c, h, o, lo)
            for t, c, h, o, lo in zip(ts, q["close"], q["high"], q["open"], q["low"])
            if c and h and o and lo]
    kept = drop_unfinished(rows, res.get("meta") or {}, time.time() if now_ts is None else now_ts)
    if len(kept) < len(rows):
        print(f"skipped unfinished bar for {rows[-1][0]} (US session still open or close not final)")
    rows = kept
    if not rows:
        raise RuntimeError("Yahoo response had no usable rows")
    last_date, last_close = rows[-1][0], rows[-1][1]
    cur = [r for r in rows if (r[0].year, r[0].month) == (last_date.year, last_date.month)]
    return (last_close, last_date, max(r[2] for r in cur), cur[0][3],
            min(r[4] for r in cur), rows)


def build_weeks(rows, n=RECENT_WEEKS):
    bk = {}
    for d, c, h, o, lo in rows:
        k = d - datetime.timedelta(days=d.weekday())
        b = bk.get(k)
        if b is None:
            bk[k] = {"d0": d, "d1": d, "o": o, "h": h, "l": lo, "c": c}
        else:
            b["d1"] = d
            b["h"] = max(b["h"], h)
            b["l"] = min(b["l"], lo)
            b["c"] = c
    out = []
    for k in sorted(bk)[-n:]:
        b = bk[k]
        out.append({"ym": f"{b['d0']}", "ye": f"{b['d1']}", "t": round(t_of(b["d0"]), 6),
                    "o": round(b["o"], 2), "h": round(b["h"], 2),
                    "l": round(b["l"], 2), "c": round(b["c"], 2)})
    return out


def build_days(rows, n=RECENT_DAYS):
    return [{"ym": f"{d}", "t": round(t_of(d), 6), "o": round(o, 2),
             "h": round(h, 2), "l": round(lo, 2), "c": round(c, 2)}
            for d, c, h, o, lo in rows[-n:]]


def build_months(rows, n=15):
    """Recent monthly OHLC (confirmed months + the in-progress one), built
    from daily bars so the embedded chart's monthly series can be patched
    even if several months pass between rebuilds of index.html/ja/index.html.

    __lchMergeMonths (in the page's embedded JS) merges every bar in this
    list by ym, not just the newest one, so any months missed by a stale
    build get backfilled automatically instead of leaving a gap.
    """
    bk = {}
    for d, c, h, o, lo in rows:
        k = (d.year, d.month)
        b = bk.get(k)
        if b is None:
            bk[k] = {"o": o, "h": h, "l": lo, "c": c}
        else:
            b["h"] = max(b["h"], h)
            b["l"] = min(b["l"], lo)
            b["c"] = c
    out = []
    for y, m in sorted(bk)[-n:]:
        b = bk[(y, m)]
        out.append({"ym": f"{y:04d}-{m:02d}", "t": round(y + (m - 1) / 12.0, 6),
                    "o": round(b["o"], 2), "h": round(b["h"], 2),
                    "l": round(b["l"], 2), "c": round(b["c"], 2)})
    return out


def altitude_changes(rows):
    """Altitude change in points vs. the previous close, one month ago and one
    year ago (last close on or before the same calendar day). None if the
    fetched rows don't reach back that far."""
    d, c = rows[-1][0], rows[-1][1]
    now = position(c, t_of(d))

    def back(months):
        y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
        target = datetime.date(y, m + 1, min(d.day, days_in_month(y, m + 1)))
        past = [r for r in rows if r[0] <= target]
        return past[-1] if past else None

    refs = {"d1": rows[-2] if len(rows) > 1 else None, "m1": back(1), "y1": back(12)}
    return {k: None if r is None else
            {"date": f"{r[0]}", "pt": round(now - position(r[1], t_of(r[0])), 2)}
            for k, r in refs.items()}


def update_history(closes, rows):
    """Add month-end closes of finished months to the 1932-06+ history."""
    last = rows[-1][0]
    out = dict(closes)
    for d, c, *_ in rows:                       # ascending: last close wins
        if (d.year, d.month) < (last.year, last.month) and f"{d:%Y-%m}" not in closes:
            out[f"{d:%Y-%m}"] = round(c, 2)
    return dict(sorted(out.items()))


def historical_rank(closes, close, date):
    """Where today's close ranks among finished months' closes since 1932-06.
    Uses month-start channel lines on both sides, the same basis as the page's
    distribution section."""
    def t0(ym):
        return int(ym[:4]) + (int(ym[5:]) - 1) / 12.0

    cur = position(close, t0(f"{date:%Y-%m}"))
    past = [position(c, t0(ym)) for ym, c in closes.items() if ym < f"{date:%Y-%m}"]
    higher = sum(p > cur for p in past)
    return {"since": min(closes), "months": len(past), "higher": higher,
            "top_pct": round(higher / len(past) * 100, 1)}


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        close, date, high, m_open, m_low, daily = fetch()
    except Exception as e:                                   # noqa: BLE001
        print(f"fetch failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    t = t_of(date)
    now = datetime.datetime.now(datetime.timezone.utc)
    latest = {
        "ym": f"{date:%Y-%m}", "date": f"{date}",
        "close": round(close, 2), "high": round(high, 2),
        "open": round(m_open, 2), "low": round(m_low, 2),
        "alt_c": round(position(close, t), 2), "alt_h": round(position(high, t), 2),
        "levels": {str(p): round(level_price(t, p), 2)
                   for p in (100, 98, 95, 90, 75, 50, 25, 0)},
        "updated_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "channel": {"slope_pct_pa": round(math.expm1(BU) * 100, 3),
                    "width_x": round(math.exp(WIDTH), 3)},
    }
    # Extras: a problem here must never block the core daily reading.
    try:
        latest["chg"] = altitude_changes(daily)
        hist_path = os.path.join(DATA_DIR, "history.json")
        with open(hist_path, encoding="utf-8") as f:
            closes = update_history(json.load(f)["closes"], daily)
        latest["rank"] = historical_rank(closes, close, date)
        with open(hist_path, "w", encoding="utf-8") as f:
            json.dump({"closes": closes}, f, separators=(",", ":"))
    except Exception as e:                                   # noqa: BLE001
        print(f"change/rank skipped: {type(e).__name__}: {e}", file=sys.stderr)

    with open(os.path.join(DATA_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(latest, f, ensure_ascii=False, separators=(",", ":"))

    weeks = {"updated_utc": latest["updated_utc"],
             "weeks": build_weeks(daily), "days": build_days(daily)}
    with open(os.path.join(DATA_DIR, "weeks.json"), "w", encoding="utf-8") as f:
        json.dump(weeks, f, ensure_ascii=False, separators=(",", ":"))

    months = {"updated_utc": latest["updated_utc"], "months": build_months(daily)}
    with open(os.path.join(DATA_DIR, "months.json"), "w", encoding="utf-8") as f:
        json.dump(months, f, ensure_ascii=False, separators=(",", ":"))

    print(f"latest.json: {date} close={close:.2f} altitude={latest['alt_c']:.1f}%")
    print(f"weeks.json: {len(weeks['weeks'])} weeks + {len(weeks['days'])} days")
    print(f"months.json: {len(months['months'])} months")
    return 0


if __name__ == "__main__":
    sys.exit(main())
