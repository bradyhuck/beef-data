#!/usr/bin/env python3
"""Packer margin data job for the Beef Explorer page. Public USDA data only.

Same method as the research bot's weekly packer margin estimate (v1), ported without changes to the formula:
  gross = 9.50 x comprehensive cutout (LM_XB463) + 15.00 x drop credit (NW_LS441, weekly mean of Mon-Fri daily)
          - 15.00 x negotiated live cash (LM_CT154)
  net   = gross - reference operating cost ($320; band $290 to $350). The reference cost is an assumption, not USDA data.
Each row is labeled by the Friday of the week the data describes. History starts with the week ending 2025-03-07
(the comprehensive cutout does not exist before March 2025).

The NW_LS441 drop credit comes from the USDA MARS API and needs a key. The key is read ONLY from the environment
variable MARS_API_KEY (a GitHub Actions secret), is used only in the Authorization header, and is never printed or written.

  python build_packer_data.py --out data/beef [--strict] [--force]

Exit codes: 0 = published or nothing to do, 1 = check failed (nothing written), 2 = could not download or not posted yet.
Standard library only.
"""
import argparse, base64, datetime as dt, json, os, re, statistics as st, sys, time, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Fail, dump, read_json, log  # noqa: E402

CT = ZoneInfo("America/Chicago")
DM = "https://mpr.datamart.ams.usda.gov/services/v1.1/reports/"
MARS = "https://marsapi.ams.usda.gov/services/v1.2/reports/"
VERSION = "v1"
CW, LW, OPC, BAND, TOL = 9.5, 15.0, 320.0, [290.0, 350.0], 0.02
START = dt.date(2025, 3, 7)
PR = ["rib", "chuck", "round", "loin", "brisket", "plate", "flank"]
YLD = {"rib": .114, "chuck": .2962, "round": .2232, "loin": .2126, "brisket": .0495, "plate": .071, "flank": .0335}
LABEL = ("Estimate. Gross margin is before packer operating costs; net assumes a reference operating cost of $320/head "
         "(an assumption, not USDA data; packers differ in costs, procurement mix and product mix). "
         "Based on USDA negotiated cash prices and the USDA comprehensive cutout.")
HOL = {"2025-05-26": "Memorial Day", "2025-06-19": "Juneteenth", "2025-07-04": "Independence Day", "2025-09-01": "Labor Day",
       "2025-10-13": "Columbus Day", "2025-11-11": "Veterans Day", "2025-11-27": "Thanksgiving", "2025-12-25": "Christmas",
       "2026-01-01": "New Year's Day", "2026-01-19": "MLK Day", "2026-02-16": "Presidents Day", "2026-05-25": "Memorial Day",
       "2026-06-19": "Juneteenth", "2026-07-03": "Independence Day observed", "2026-09-07": "Labor Day",
       "2026-10-12": "Columbus Day", "2026-11-11": "Veterans Day", "2026-11-26": "Thanksgiving", "2026-12-25": "Christmas",
       "2027-01-01": "New Year's Day", "2027-01-18": "MLK Day", "2027-02-15": "Presidents Day", "2027-05-31": "Memorial Day",
       "2027-06-18": "Juneteenth observed", "2027-07-05": "Independence Day observed", "2027-09-06": "Labor Day",
       "2027-10-11": "Columbus Day", "2027-11-11": "Veterans Day", "2027-11-25": "Thanksgiving", "2027-12-24": "Christmas observed"}


def D(s):
    return dt.datetime.strptime(s[:10], "%m/%d/%Y").date()


def f(s):
    return float(str(s).replace(",", "")) if s not in (None, "", "None") else None


def prev_fri(d):
    k = (d.weekday() - 4) % 7
    return d - dt.timedelta(days=k or 7)


def get(url, mars=False, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": "EmpowerAgBeefExplorer/1.0 (public USDA data)"})
    if mars:
        k = os.environ.get("MARS_API_KEY", "")
        if not k:
            raise Fail("the MARS key is not available in the environment (secret MARS_API_KEY); it is needed for the NW_LS441 drop credit", 2)
        req.add_header("Authorization", "Basic " + base64.b64encode((k + ":").encode()).decode())
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            time.sleep(5 * (i + 1))
    raise Fail(f"{url.split('?')[0]}: {type(last).__name__}", 2)


def pull(today, api_dir):
    if api_dir:
        return {n: json.load(open(os.path.join(api_dir, n + ".json"))).get("results", []) for n in ("xb463", "ct154", "ls441")}
    frm = (START - dt.timedelta(days=11)).strftime("%m/%d/%Y")
    to = today.strftime("%m/%d/%Y")
    out = {}
    out["xb463"] = get(DM + "2465/" + urllib.parse.quote("Subset Quality")).get("results", [])
    out["ct154"] = get(DM + "2481/Detail?q=report_date=" + frm + ":" + to).get("results", [])
    out["ls441"] = get(MARS + "2829?q=report_begin_date=" + frm + ":" + to, mars=True).get("results", [])
    return out


def parse(raw):
    comp = {}
    for x in raw["xb463"]:
        if x.get("report_name") == "Comp" and f(x.get("weekly_cutout_value")) is not None:
            w = prev_fri(D(x["report_date"]))
            if w not in comp or x["published_date"] > comp[w]["pub"]:
                comp[w] = dict(v=f(x["weekly_cutout_value"]), rd=D(x["report_date"]), pub=x["published_date"],
                               **{p: f(x["primal_" + p]) for p in PR})
    cash = {}
    for x in raw["ct154"]:
        if (x.get("class_description") == "ALL STEERS & HEIFERS" and x.get("grade_description") == "Total all grades"
                and x.get("purchase_type_code") == "NEGOTIATED CASH" and x.get("source_description") == "Domestic"
                and x.get("selling_basis_description") == "LIVE FOB" and f(x.get("weighted_avg_price")) is not None):
            rd = D(x["report_date"])
            cash[prev_fri(rd)] = dict(v=f(x["weighted_avg_price"]), head=f(x["head_count"]), rd=rd, pub=x["published_date"])
    daily = {}
    for x in raw["ls441"]:
        m = re.search(r"steer\S*\s+for today was estimated at \$([\d.]+)\s*/\s*CWT Live", x.get("report_summary") or "")
        if m:
            d = D(x["report_date"])
            p = x.get("published_date") or ""
            if d not in daily or p > daily[d][1]:
                daily[d] = (float(m.group(1)), p)
    return comp, cash, daily


def week_row(w, comp, cash, daily):
    days = [w - dt.timedelta(days=i) for i in range(4, -1, -1)]
    used = [d for d in days if d in daily]
    miss = [d for d in days if d not in daily]
    c, k = comp.get(w), cash.get(w)
    if not (c and k and used):
        return None
    drop = round(st.mean(daily[d][0] for d in used), 4)
    gross = CW * c["v"] + LW * drop - LW * k["v"]
    notes = [f"no drop report {d.strftime('%a %m/%d')}" + (f" ({HOL[d.isoformat()]})" if d.isoformat() in HOL else "") for d in miss]
    for d in days:
        if d.isoformat() in HOL and d in used:
            notes.append(f"{HOL[d.isoformat()]} {d.strftime('%a %m/%d')} (drop report still posted)")
    ident = sum(YLD[p] * c[p] for p in PR) - c["v"] if all(c[p] is not None for p in PR) else None
    return {"w": w.isoformat(), "cut": round(c["v"], 2), "cash": round(k["v"], 2), "head": int(k["head"] or 0),
            "drop": round(drop, 4), "byp": round(LW * drop, 2), "gross": round(gross, 2), "net": round(gross - OPC, 2),
            "net_lo": round(gross - BAND[1], 2), "net_hi": round(gross - BAND[0], 2),
            "primals": {p: c[p] for p in PR}, "prim_resid": None if ident is None else round(ident, 4),
            "note": "; ".join(notes), "drop_days": len(used)}


def add_changes(rows):
    by = {r["w"]: r for r in rows}
    maxres = 0.0
    for r in rows:
        w = dt.date.fromisoformat(r["w"])
        r["chg"] = {}
        for tag, n in (("w", 1), ("m", 4), ("y", 52)):
            p = by.get((w - dt.timedelta(weeks=n)).isoformat())
            if not p:
                continue
            cu = CW * (r["cut"] - p["cut"])
            dr = LW * (r["drop"] - p["drop"])
            ca = -LW * (r["cash"] - p["cash"])
            tot = r["gross"] - p["gross"]
            res = cu + dr + ca - tot
            maxres = max(maxres, abs(res))
            r["chg"][tag] = {"t": round(tot, 2), "cu": round(cu, 2), "dr": round(dr, 2), "ca": round(ca, 2), "r": round(res, 4)}
    return maxres


def run(a):
    today = dt.datetime.fromisoformat(a.today).date() if a.today else dt.datetime.now(CT).date()
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, "packer_weekly.json")
    prev = read_json(path)
    expected = prev_fri(today)
    raw = pull(today, a.api_dir)
    for n, rows in raw.items():
        if not rows:
            raise Fail(f"source {n} returned no rows", 2)
    comp, cash, daily = parse(raw)
    rows, w = [], START
    latest_complete = None
    while w <= expected + dt.timedelta(weeks=1) and w <= today:
        r = week_row(w, comp, cash, daily)
        if r:
            rows.append(r)
            latest_complete = w
        elif latest_complete is not None and w <= expected:
            nxt = w + dt.timedelta(weeks=1)
            # a missing week with later complete weeks is a gap and fails; the newest weeks may simply not be posted yet
            if any(week_row(x, comp, cash, daily) for x in [nxt, nxt + dt.timedelta(weeks=1)] if x <= today):
                raise Fail(f"history gap: no complete inputs for the week ending {w}", 1)
        w += dt.timedelta(weeks=1)
    if not rows:
        raise Fail("no complete weeks", 2)
    latest = dt.date.fromisoformat(rows[-1]["w"])
    if latest < expected:
        msg = f"the week ending {expected} is not complete yet (latest complete: {latest})"
        if a.strict:
            raise Fail("strict: " + msg, 1)
        log("not yet: " + msg)
        if prev:
            return 0
    maxres = add_changes(rows)
    if maxres > TOL:
        raise Fail(f"sum-check failed: max residual {maxres:.6f} exceeds {TOL}", 1)
    revisions = []
    if prev:
        old = {r["w"]: r for r in prev.get("rows", [])}
        for r in rows:
            o = old.get(r["w"])
            if o and any(o.get(k) != r.get(k) for k in ("cut", "cash", "drop", "gross")):
                revisions.append(r["w"])
    out = {"schema": 1,
           "meta": {"version": VERSION, "label": LABEL, "formula": "gross = 9.50 x comprehensive cutout + 15.00 x drop credit - 15.00 x cash",
                    "weights": {"carcass_cwt": CW, "live_cwt": LW}, "reference_cost": OPC, "band": BAND, "start": START.isoformat(),
                    "latest": latest.isoformat(), "weeks": len(rows), "tol": TOL, "max_resid": round(maxres, 6),
                    "yields": YLD, "sources": "USDA AMS LM_XB463 (comprehensive cutout), LM_CT154 (negotiated cash), NW_LS441 (drop credit)",
                    "revised_weeks": revisions, "updated": dt.datetime.now(CT).strftime("%Y-%m-%d %H:%M CT")},
           "rows": rows}
    if prev and prev.get("rows") == rows and not a.force:
        log("nothing new")
        return 0
    dump(out, path)
    log(f"wrote {len(rows)} weeks, {rows[0]['w']} to {latest}; max residual {maxres:.6f}; revised weeks {revisions}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--today")
    ap.add_argument("--api-dir")
    a = ap.parse_args()
    try:
        sys.exit(run(a))
    except Fail as e:
        print("FAILED:", e)
        sys.exit(e.code)


if __name__ == "__main__":
    main()
