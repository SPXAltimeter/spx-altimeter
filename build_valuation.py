#!/usr/bin/env python3
"""Build data/valuation.json (CAPE, the CAPE needed for 100% altitude, ECY)
from Robert Shiller's ie_data.xls. Needs xlrd.

  python build_valuation.py            fetch from shillerdata.com, at most once every 6 days
  python build_valuation.py FILE.xls   build from a local copy

Any fetch, format or sanity failure exits non-zero and leaves the existing
file untouched, so the pages keep showing the last good earnings and rates.
"""
import datetime
import json
import math
import os
import re
import sys
import urllib.request

import xlrd

AU = -133.011205444447
BU = 0.070173684970
WIDTH = 1.487041168721
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "valuation.json")
PAGE = "https://shillerdata.com/"
MIN_AGE_DAYS = 6


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch():
    html = get(PAGE).decode("utf-8", "replace")
    m = re.search(r'(?:https:)?//img1\.wsimg\.com/[^"\'\s\\]*/ie_data\.xls[^"\'\s\\]*', html)
    if not m:
        sys.exit("ie_data.xls link not found on " + PAGE)
    url = m.group(0)
    return get(url if url.startswith("https:") else "https:" + url)


def build(raw):
    sh = xlrd.open_workbook(file_contents=raw).sheet_by_name("Data")
    head = [str(v).strip() for v in sh.row_values(7)]
    if head[:2] != ["Date", "P"] or head[12] != "CAPE" or head[16] != "Yield":
        sys.exit("unexpected column layout: %r" % head[:17])
    rows = []
    for i in range(8, sh.nrows):
        v = sh.row_values(i)
        d, p, cape, ecy = v[0], v[1], v[12], v[16]
        if not all(isinstance(q, float) for q in (d, p, cape, ecy)):
            continue
        y = int(d + 1e-6)
        m = int(round((d - y) * 100))
        if (y, m) < (1932, 6):
            continue
        line = AU + BU * (y + (m - 1) / 12 + 0.5 / 12)   # monthly averages: mid-month
        e10 = p / cape                                   # 10-year average earnings
        rows.append({"ym": "%d-%02d" % (y, m), "alt": (math.log(p) - line + WIDTH) / WIDTH * 100,
                     "cape": cape, "ceil": math.exp(line) / e10, "ecy": ecy * 100, "e10": e10})
    z = rows[-1]
    if len(rows) != (int(z["ym"][:4]) - 1932) * 12 + int(z["ym"][5:]) - 5:
        sys.exit("missing months in the Shiller data")
    if not all(3 < r["cape"] < 120 and -5 < r["alt"] < 200 for r in rows):
        sys.exit("CAPE or altitude outside the plausible range")
    hi = max(rows, key=lambda r: r["cape"])

    def ref(ym):
        r = next(r for r in rows if r["ym"] == ym)
        return {"ym": ym, "alt": round(r["alt"], 1), "cape": round(r["cape"], 1),
                "ceil": round(r["ceil"], 1), "ecy": round(r["ecy"], 2)}
    return {"asof": z["ym"], "e10": round(z["e10"], 4),
            "real_rate": round(100 / z["cape"] - z["ecy"], 4),
            "max": {"ym": hi["ym"], "cape": round(hi["cape"], 1)},
            "ref": [ref("1937-02"), ref("2000-03")], "ym0": rows[0]["ym"],
            "cape": [round(r["cape"], 1) for r in rows],
            "ceil": [round(r["ceil"], 1) for r in rows],
            "alt": [round(r["alt"], 1) for r in rows]}


def main():
    today = datetime.datetime.now(datetime.timezone.utc).date()
    old = None
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    if len(sys.argv) > 1:
        with open(sys.argv[1], "rb") as f:
            raw = f.read()
    else:
        if old and "fetched" in old and \
                (today - datetime.date.fromisoformat(old["fetched"])).days < MIN_AGE_DAYS:
            print("valuation.json is recent; nothing to do")
            return
        raw = fetch()
    new = build(raw)
    if old and (new["asof"] < old["asof"] or abs(new["e10"] / old["e10"] - 1) > 0.10):
        sys.exit("new data looks wrong (asof %s e10 %s, had %s %s)"
                 % (new["asof"], new["e10"], old["asof"], old["e10"]))
    new["fetched"] = today.isoformat()
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(new, f, separators=(",", ":"))
    os.replace(tmp, OUT)
    print("valuation.json: as of %s, e10 %s, real rate %s" % (new["asof"], new["e10"], new["real_rate"]))


if __name__ == "__main__":
    main()
