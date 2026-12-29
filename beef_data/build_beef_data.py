#!/usr/bin/env python3
"""Boxed Beef Explorer data job (public USDA data only, no keys).

Pulls the USDA AMS afternoon boxed beef report LM_XB403 (slug 2453) from the public LMPR datamart:
Current Cutout Values (Choice 600-900 cutout), Composite Primal Values (seven primals) and Change From Prior Day.
Writes compact JSON into data/beef/ for the Boxed Beef Explorer page.

  python build_beef_data.py --out data/beef                 # first run: pulls every year back to --start-year
  python build_beef_data.py --out data/beef                 # later runs: refreshes only the last 45 days
  python build_beef_data.py --out data/beef --backfill      # re-pull all years

Checks (nothing is forced to add up):
  * every day needs the cutout and all seven primals, otherwise it is skipped and counted in the status file;
  * level check per day: sum(primal x published carcass-yield weight) minus the cutout (stored in `lvl`);
  * change check per day: sum(change in primal x weight) minus the change in cutout (stored in `resid`, tolerance 0.02);
  * the page shows contribution views only for days whose level check is within meta.lvl_tol.
Weights are the USDA AMS User's Guide "Primal to Carcass Yields" (Jan 2026). They are applied to the whole history;
status.json reports, year by year, how often they pass, so we can see where they stop holding.

Exit codes: 0 = published or nothing to do, 1 = check failed (nothing written), 2 = could not download.
Standard library only.
"""
import argparse, datetime as dt, json, os, sys, time, urllib.parse
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Fail, fetch, dump, read_json, log  # noqa: E402

CT = ZoneInfo("America/Chicago")
BASE = os.environ.get("LMPR_BASE_URL", "https://mpr.datamart.ams.usda.gov/services/v1.1/reports/2453/")
SECTIONS = {"cut": "Current Cutout Values", "chg": "Change From Prior Day", "pri": "Composite Primal Values"}
PRIMALS = ["Rib", "Chuck", "Round", "Loin", "Brisket", "Plate", "Flank"]
W = {"Rib": .1140, "Chuck": .2962, "Round": .2232, "Loin": .2126, "Brisket": .0495, "Plate": .0710, "Flank": .0335}
DESC = {f"Primal {k}": k for k in PRIMALS}
TOL_CHANGE = 0.02
LVL_TOL = 0.10
REFRESH_DAYS = 45
SCHEMA = 1


def d_(s):
    return dt.datetime.strptime(s, "%m/%d/%Y").date()


def pull(section, frm, to, api_dir):
    """Return the datamart rows for one section and date range."""
    if api_dir:
        out = []
        for fn in sorted(os.listdir(api_dir)):
            if fn.startswith(section.replace(" ", "")):
                out += json.load(open(os.path.join(api_dir, fn))).get("results", [])
        return [r for r in out if frm <= d_(r["report_date"]) <= to]
    url = BASE + urllib.parse.quote(section) + f"?q=report_date={frm.strftime('%m/%d/%Y')}:{to.strftime('%m/%d/%Y')}"
    body, _ = fetch(url)
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        rows = data.get("results", [])
    elif isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict) and "report_date" in r]
        if not rows:
            rows = [r for x in data if isinstance(x, dict) for r in x.get("results", [])]
    else:
        rows = []
        sample = (body[:200].decode("utf-8", "replace") if isinstance(body, bytes) else str(body)[:200]).replace("\n", " ")
        log(f"  no data for {section} {frm}..{to}; USDA replied: {sample}")
    return [r for r in rows if isinstance(r, dict) and r.get("report_date")]


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def pull_range(frm, to, api_dir, skipped):
    """Rows merged into {date: record} for the range; days missing any field are skipped and counted."""
    cut, chg, pri, pub = {}, {}, {}, {}
    for r in pull(SECTIONS["cut"], frm, to, api_dir):
        d = d_(r["report_date"])
        cut[d] = fnum(r.get("choice_600_900_current"))
        pub[d] = r.get("published_date") or ""
    for r in pull(SECTIONS["chg"], frm, to, api_dir):
        chg[d_(r["report_date"])] = fnum(r.get("choice_600_900_change"))
    for r in pull(SECTIONS["pri"], frm, to, api_dir):
        k = DESC.get(r.get("primal_desc"))
        if k:
            pri.setdefault(d_(r["report_date"]), {})[k] = fnum(r.get("choice_600_900"))
    days = {}
    for d in sorted(cut):
        p = pri.get(d, {})
        if cut[d] is None or any(p.get(k) is None for k in PRIMALS):
            skipped.append(d.isoformat())
            continue
        days[d.isoformat()] = {"cut": cut[d], "chg": chg.get(d), "pub": pub.get(d, ""), **{k: p[k] for k in PRIMALS}}
    return days


def to_arrays(days):
    ds = sorted(days)
    out = {"dates": ds, "cutout": [], "chg_reported": [], "published": [], "primals": {k: [] for k in PRIMALS}}
    for d in ds:
        r = days[d]
        out["cutout"].append(r["cut"])
        out["chg_reported"].append(r["chg"])
        out["published"].append(r["pub"])
        for k in PRIMALS:
            out["primals"][k].append(r[k])
    return out


def from_arrays(o):
    days = {}
    for i, d in enumerate(o["dates"]):
        days[d] = {"cut": o["cutout"][i], "chg": o["chg_reported"][i], "pub": o["published"][i],
                   **{k: o["primals"][k][i] for k in PRIMALS}}
    return days


def checks(days):
    """lvl and resid arrays plus per-year stats. resid[i] compares day i with the previous report day."""
    ds = sorted(days)
    lvl, resid = [], []
    for i, d in enumerate(ds):
        r = days[d]
        lvl.append(round(sum(r[k] * W[k] for k in PRIMALS) - r["cut"], 4))
        if i == 0:
            resid.append(None)
        else:
            q = days[ds[i - 1]]
            resid.append(round(sum((r[k] - q[k]) * W[k] for k in PRIMALS) - (r["cut"] - q["cut"]), 4))
    years = {}
    for i, d in enumerate(ds):
        y = years.setdefault(d[:4], {"days": 0, "level_ok": 0, "max_abs_level": 0.0, "change_days": 0, "change_ok": 0,
                                     "max_abs_change_resid": 0.0})
        y["days"] += 1
        y["level_ok"] += abs(lvl[i]) <= LVL_TOL
        y["max_abs_level"] = max(y["max_abs_level"], abs(lvl[i]))
        if resid[i] is not None:
            y["change_days"] += 1
            y["change_ok"] += abs(resid[i]) <= TOL_CHANGE
            y["max_abs_change_resid"] = max(y["max_abs_change_resid"], abs(resid[i]))
    for y in years.values():
        y["max_abs_level"] = round(y["max_abs_level"], 4)
        y["max_abs_change_resid"] = round(y["max_abs_change_resid"], 4)
    return lvl, resid, years


def run(a):
    today = dt.datetime.fromisoformat(a.today).date() if a.today else dt.datetime.now(CT).date()
    os.makedirs(a.out, exist_ok=True)
    daily_path = os.path.join(a.out, "beef_daily.json")
    prev = read_json(daily_path)
    skipped, warnings = [], []
    days = from_arrays(prev) if prev and not a.backfill else {}
    old = dict(days)

    if days:
        frm = max(d_str for d_str in days)
        frm = dt.date.fromisoformat(frm) - dt.timedelta(days=REFRESH_DAYS)
        ranges = [(frm, today)]
    else:
        ranges = []
        for y in range(a.start_year, today.year + 1):
            ranges.append((dt.date(y, 1, 1), min(dt.date(y, 12, 31), today)))

    for frm, to in ranges:
        got = pull_range(frm, to, a.api_dir, skipped)
        log(f"pulled {frm}..{to}: {len(got)} report days")
        days.update(got)
        if not a.api_dir:
            time.sleep(1)

    if not days:
        raise Fail("no report days returned at all; see the 'USDA replied' lines above", 2)

    changed = [d for d in old if d in days and any(old[d][k] != days[d][k] for k in ["cut"] + PRIMALS)]
    if changed:
        warnings.append(f"{len(changed)} earlier day(s) changed on re-pull (USDA revision), newest value kept: {changed[:5]}")
    if prev and not a.backfill:
        lost = [d for d in old if d not in days]
        if lost:
            raise Fail(f"{len(lost)} earlier report days disappeared from the new pull: {lost[:5]}", 1)

    ds = sorted(days)
    latest = ds[-1]
    gap = (today - dt.date.fromisoformat(latest)).days
    if a.strict and gap > 4:
        raise Fail(f"strict: latest report day {latest} is {gap} days old", 1)

    lvl, resid, years = checks(days)
    arrs = to_arrays(days)
    arrs["lvl"] = lvl
    arrs["resid"] = resid
    out = {
        "schema": SCHEMA,
        "meta": {
            "source": "USDA AMS LM_XB403 National Daily Boxed Beef Cutout and Boxed Beef Cuts, Negotiated Sales, afternoon (slug 2453), Choice 600-900",
            "weights": W,
            "weights_source": "USDA AMS User's Guide to USDA's Boxed Beef Cutouts, Jan 2026, Primal to Carcass Yields",
            "tol_change": TOL_CHANGE,
            "lvl_tol": LVL_TOL,
            "latest": latest,
            "first": ds[0],
            "days": len(ds),
            "updated": dt.datetime.now(CT).strftime("%Y-%m-%d %H:%M CT"),
        },
        **arrs,
    }
    status = {"updated": out["meta"]["updated"], "first": ds[0], "latest": latest, "days": len(ds),
              "skipped_incomplete_days": len(skipped), "skipped_examples": skipped[:10], "warnings": warnings,
              "by_year": years}
    if prev and not a.backfill and prev.get("dates") == out["dates"] and prev.get("cutout") == out["cutout"] and not changed and not a.force:
        log("nothing new")
        return 0
    dump(out, daily_path)
    dump(status, os.path.join(a.out, "beef_status.json"))
    log(f"wrote {len(ds)} days, {ds[0]} to {latest}; skipped {len(skipped)}; warnings {len(warnings)}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--start-year", type=int, default=2000)
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--today")
    ap.add_argument("--api-dir", help="test fixtures: files named like the section, no network")
    a = ap.parse_args()
    try:
        sys.exit(run(a))
    except Fail as e:
        print("FAILED:", e)
        sys.exit(e.code)


if __name__ == "__main__":
    main()
