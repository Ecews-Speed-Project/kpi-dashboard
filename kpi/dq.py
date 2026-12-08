"""Data quality checker (SI staff only): the newest EMR line list (CDR linelist_flat) against the one before.

Flags, per facility, what a bad upload looks like:
  - missing from the upload (clients before, none now)
  - clients dropped (clients in the previous list, not in this one)
  - an old copy of the EMR (dates that went back: a last pickup, VL sample or result older than before)
  - valid VL samples (12 months to the previous list's date) no longer on the list
and lists impossible dates (years before 1990 or after 2100). Works on the saved dated copies
(data/history/sources/linelist_<date>.parquet), raw CDR column names. IDs only, no names.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd

SERVICES = {                                   # CDR column -> label
    "lastdateofsamplecollection": "VL sample",
    "dateofcurrentviralload": "VL result",
    "pharmacy_lastpickupdate": "Drug pickup",
    "dateofcurrent_tbstatus": "TB screening",
    "artstartdate": "ART start",
    "firstcd4date": "First CD4",
    "date_enrolled_into_otz": "OTZ enrolment",
    "pbsdatecreated": "Biometric capture",
}
DATE_COLS = ["lastdateofsamplecollection", "dateofcurrentviralload", "pharmacy_lastpickupdate", "artstartdate",
             "firstcd4date", "dateofcurrent_tbstatus", "tbtreatmentstartdate", "date_enrolled_into_otz",
             "estimatednextappointmentpharmacy", "outcomes_date", "date_transfered_in"]
CHECKS = ["Same", "Newer since", "Lost: older date", "Lost: blank", "Lost: client missing"]


def _day(s: pd.Series) -> pd.Series:
    x = pd.to_datetime(s.astype(str).str.slice(0, 10), errors="coerce", format="%Y-%m-%d")
    return x.where((x.dt.year >= 1990) & (x.dt.year <= 2100))


def _tidy(d: pd.DataFrame) -> pd.DataFrame:
    d = d.copy()
    d["state"] = d["state"].astype(str).str.strip().str.title()
    d["facilityname"] = d["facilityname"].astype(str).str.strip()
    return d.drop_duplicates("unique_id", keep="last")


def snapshots(sources: Path, after: str = "") -> list[tuple[str, Path]]:
    """Saved line lists, oldest first, dated after `after` (the base quarter-end copy is skipped)."""
    out = []
    for f in sources.glob("linelist_*.parquet"):
        d = f.stem.split("_", 1)[1]
        if len(d) == 10 and d > after:
            out.append((d, f))
    return sorted(out)


def compare(prev: pd.DataFrame, cur: pd.DataFrame, prev_day: str, cur_day: str) -> dict:
    a, b = _tidy(prev), _tidy(cur)
    bi = b.set_index("unique_id")
    in_b = a["unique_id"].isin(bi.index)
    pd_ = pd.Timestamp(prev_day)
    week0 = pd_ - pd.Timedelta(days=6)                      # the previous list's last week
    rows, services = [], []
    lost_by = {}
    for col, lab in SERVICES.items():
        if col not in a or col not in b:
            continue
        da = _day(a[col])
        db = _day(a["unique_id"].map(bi[col]))
        chk = pd.Series("Lost: blank", index=a.index)
        chk[db.eq(da)] = "Same"
        chk[db > da] = "Newer since"
        chk[db.notna() & (db < da)] = "Lost: older date"
        chk[~in_b] = "Lost: client missing"
        has = da.notna()
        wk = has & (da >= week0) & (da <= pd_)
        yr = has & (da > pd_ - pd.Timedelta(days=365)) & (da <= pd_)
        lost = has & chk.str.startswith("Lost")
        services.append([lab, int(wk.sum()), int((wk & lost).sum()), int(yr.sum()), int((yr & lost).sum()),
                         *[int((yr & chk.eq(c)).sum()) for c in CHECKS]])
        keep = lost & (yr | (col in ("artstartdate", "firstcd4date", "date_enrolled_into_otz", "pbsdatecreated")))
        x = a[keep]
        lost_by[lab] = x.groupby("facilityname").size()
        for s_, f_, p_, d1, d2, c_ in zip(x["state"], x["facilityname"], x["pepid"].astype(str), da[keep].dt.strftime("%Y-%m-%d"),
                                          db[keep].dt.strftime("%Y-%m-%d").fillna(""), chk[keep]):
            rows.append([s_, f_, p_, lab, d1, d2, c_])

    pick_a, pick_b = _day(a["pharmacy_lastpickupdate"]), _day(b["pharmacy_lastpickupdate"])
    fa = a.assign(_p=pick_a, _gone=~in_b).groupby(["state", "facilityname"]).agg(n=("unique_id", "size"), gone=("_gone", "sum"), last=("_p", "max"))
    fb = b.assign(_p=pick_b).groupby(["state", "facilityname"]).agg(n=("unique_id", "size"), last=("_p", "max"))
    new = b[~b["unique_id"].isin(a["unique_id"])].groupby(["state", "facilityname"]).size()
    fac = []
    for key in sorted(set(fa.index) | set(fb.index)):
        st, f = key
        n0 = int(fa["n"].get(key, 0)); n1 = int(fb["n"].get(key, 0))
        gone = int(fa["gone"].get(key, 0)); nw = int(new.get(key, 0))
        l0, l1 = fa["last"].get(key, pd.NaT), fb["last"].get(key, pd.NaT)
        vl = int(lost_by.get("VL sample", pd.Series(dtype=int)).get(f, 0))
        back = int(lost_by.get("Drug pickup", pd.Series(dtype=int)).get(f, 0))
        if n0 and not n1:
            flag = "Missing from the upload"
        elif n0 and pd.notna(l0) and pd.notna(l1) and (l0 - l1).days > 14:
            flag = "Old copy of the EMR"
        elif gone >= max(20, 0.02 * n0):
            flag = "Clients dropped"
        elif vl + back >= max(20, 0.02 * max(n0, 1)):
            flag = "Records went back"
        elif not n0 and n1:
            flag = "New in this upload"
        else:
            flag = "OK"
        fac.append([st, f, n0, n1, gone, nw, "" if pd.isna(l0) else l0.strftime("%Y-%m-%d"),
                    "" if pd.isna(l1) else l1.strftime("%Y-%m-%d"), vl, back, flag])

    bad = []
    for col in DATE_COLS:
        if col not in b:
            continue
        s = b[col].astype(str)
        yr = pd.to_numeric(s.str.extract(r"^(\d{1,5})-\d{1,2}-\d{1,2}")[0], errors="coerce")
        m = yr.notna() & ((yr < 1990) | (yr > 2100))
        for s_, f_, p_, v_ in zip(b.loc[m, "state"], b.loc[m, "facilityname"], b.loc[m, "pepid"].astype(str), s[m].str.slice(0, 10)):
            bad.append([s_, f_, p_, col, v_])

    return {"prev": prev_day, "cur": cur_day, "made": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "n_prev": int(len(a)), "n_cur": int(len(b)), "gone": int((~in_b).sum()),
            "new": int((~b["unique_id"].isin(a["unique_id"])).sum()),
            "checks": CHECKS, "services": services,
            "fac_cols": ["State", "Facility", "Clients before", "Clients now", "Dropped", "New", "Latest pickup before",
                         "Latest pickup now", "Valid VL samples lost", "Pickups lost", "Flag"],
            "facilities": fac, "rows": rows, "bad_dates": bad}


BEST_WEEKS = 8            # check 2: each client's best record from up to this many earlier uploads
STALE_DAYS = 14           # check 3: newest pickup this many days before the upload date = stale
STALE_MIN_ACTIVE = 30     # ... at facilities with at least this many Active clients
KEEP = ["unique_id", "state", "facilityname", "pepid", "currentartstatus"]
ANY_DATE = ("artstartdate", "firstcd4date", "date_enrolled_into_otz", "pbsdatecreated")   # a lost date counts at any age


def _read(f: Path) -> pd.DataFrame:
    import pyarrow.parquet as pq
    have = set(pq.read_schema(f).names)
    return pd.read_parquet(f, columns=[c for c in KEEP + list(SERVICES) if c in have])


def best_record(prev_snaps: list[tuple[str, Path]], cur: pd.DataFrame, cur_day: str) -> dict:
    """Check 2: every client's furthest date per service across the earlier uploads, against this upload.
    A line list only moves forward, so a date behind the best record is lost, however many weeks ago it went."""
    frames = []
    for d, f in prev_snaps:
        x = _tidy(_read(f))
        for c in SERVICES:
            if c in x:
                x[c] = _day(x[c])
        x["_seen"] = d
        frames.append(x)
    h = pd.concat(frames, ignore_index=True)
    h["_active"] = h["currentartstatus"].astype(str).str.strip().str.lower().eq("active")
    h = h.sort_values("_seen")
    last = h.groupby("unique_id").tail(1).set_index("unique_id")             # where each client was last seen
    b = _tidy(cur).set_index("unique_id")
    cd = pd.Timestamp(cur_day)
    rows, services = [], []
    behind_by = {}
    for col, lab in SERVICES.items():
        if col not in h or col not in b:
            continue
        g = h.dropna(subset=[col]).sort_values(col).groupby("unique_id").tail(1).set_index("unique_id")
        best, seen = g[col], g["_seen"]
        now = _day(b[col]).reindex(best.index)
        present = best.index.isin(b.index)
        recent = best > cd - pd.Timedelta(days=365 + 7) if col not in ANY_DATE else pd.Series(True, index=best.index)
        behind = present & recent & (now.isna() | (now < best))
        services.append([lab, int(recent.sum()), int((present & recent & ~behind).sum()), int(behind.sum())])
        x = best[behind].index
        meta = last.reindex(x)
        behind_by[lab] = meta.groupby("facilityname").size()
        for i_, s_, f_, p_, bd, sn, nd in zip(x, meta["state"], meta["facilityname"], meta["pepid"].astype(str),
                                              best[behind].dt.strftime("%Y-%m-%d"), seen[behind],
                                              now[behind].dt.strftime("%Y-%m-%d").fillna("")):
            rows.append([s_, f_, p_, lab, bd, sn, nd, "Blank now" if not nd else "Older now"])
    gone = last[last["_active"] & ~last.index.isin(b.index)]                  # Active when last seen, not in this upload
    return {"weeks": [d for d, _ in prev_snaps], "services": services, "rows": rows,
            "behind_vl": behind_by.get("VL sample", pd.Series(dtype=int)), "behind_pick": behind_by.get("Drug pickup", pd.Series(dtype=int)),
            "gone": gone.groupby("facilityname").size(), "gone_n": int(len(gone)),
            "gone_rows": [[s_, f_, p_, sn] for s_, f_, p_, sn in zip(gone["state"], gone["facilityname"], gone["pepid"].astype(str), gone["_seen"])]}


def freshness(cur: pd.DataFrame, cur_day: str) -> pd.DataFrame:
    """Check 3: each facility's newest pickup and VL sample against the upload date."""
    b = _tidy(cur)
    b["_act"] = b["currentartstatus"].astype(str).str.strip().str.lower().eq("active")
    b["_p"], b["_s"] = _day(b["pharmacy_lastpickupdate"]), _day(b["lastdateofsamplecollection"])
    cd = pd.Timestamp(cur_day)
    b.loc[b["_p"] > cd + pd.Timedelta(days=7), "_p"] = pd.NaT                  # a future date is not news
    b.loc[b["_s"] > cd + pd.Timedelta(days=7), "_s"] = pd.NaT
    f = b.groupby(["state", "facilityname"]).agg(active=("_act", "sum"), pick=("_p", "max"), sample=("_s", "max"))
    f["stale"] = (cd - f["pick"]).dt.days
    return f


def build(sources: Path, base_day: str = "") -> dict | None:
    """All three checks on the newest saved line list (None when fewer than two are saved)."""
    sn = snapshots(sources, base_day)
    if len(sn) < 2:
        return None
    (d0, f0), (d1, f1) = sn[-2], sn[-1]
    cur = pd.read_parquet(f1)
    out = compare(pd.read_parquet(f0), cur, d0, d1)
    br = best_record(sn[-1 - BEST_WEEKS:-1], cur, d1)
    fr = freshness(cur, d1)
    # upload status by state (each state uploads under the week's Saturday date)
    a, b = _tidy(_read(f0)), _tidy(cur)
    na, nb = a.groupby("state").size(), b.groupby("state").size()
    states = []
    for st in sorted(set(na.index) | set(nb.index)):
        x0, x1 = int(na.get(st, 0)), int(nb.get(st, 0))
        status = "Not uploaded" if x0 and not x1 else "Rows down" if x0 and x1 < 0.95 * x0 else "Uploaded"
        states.append([st, x0, x1, status])
    # one row per facility: the three checks side by side
    fac = []
    wk = {(r[0], r[1]): r for r in out["facilities"]}
    keys = sorted(set(wk) | set(fr.index))
    for key in keys:
        st, f = key
        w = wk.get(key, [st, f, 0, 0, 0, 0, "", "", 0, 0, "OK"])
        r = fr.loc[key] if key in fr.index else None
        act = int(r["active"]) if r is not None else 0
        pick = "" if r is None or pd.isna(r["pick"]) else r["pick"].strftime("%Y-%m-%d")
        smp = "" if r is None or pd.isna(r["sample"]) else r["sample"].strftime("%Y-%m-%d")
        stale = None if r is None or pd.isna(r["stale"]) else int(r["stale"])
        bv, bp, bg = int(br["behind_vl"].get(f, 0)), int(br["behind_pick"].get(f, 0)), int(br["gone"].get(f, 0))
        flags = []
        if w[2] and not w[3]:
            flags.append("Missing from the upload")
        elif not w[3] and bg:
            flags.append("Missing from the upload")
        if act >= STALE_MIN_ACTIVE and stale is not None and stale > STALE_DAYS:
            flags.append("Old copy / no recent entry")
        elif w[10] == "Old copy of the EMR":
            flags.append("Old copy / no recent entry")
        if w[10] == "Clients dropped":
            flags.append("Clients dropped")
        if w[10] == "Records went back":
            flags.append("Records went back")
        if (bv + bp >= max(20, 0.02 * max(w[3], 1))) and "Records went back" not in flags and not any(x.startswith(("Missing", "Old")) for x in flags):
            flags.append("Still behind earlier uploads")
        fac.append([st, f, w[2], w[3], w[4], w[5], w[8], w[9], bv, bp, bg, act, pick, smp, stale, flags])
    out.update({"weeks": br["weeks"], "best": br["services"], "rows_best": br["rows"], "gone_best": br["gone_n"],
                "gone_rows": br["gone_rows"], "states": states, "stale_days": STALE_DAYS,
                "fac_cols": ["State", "Facility", "Clients before", "Clients now", "Dropped since last upload", "New",
                             "VL samples lost since last upload", "Pickups lost since last upload", "VL samples behind best record",
                             "Pickups behind best record", "Active clients missing (best record)", "Active clients now",
                             "Newest pickup", "Newest VL sample", "Days since newest pickup", "Flags"],
                "facilities": fac})
    return out
