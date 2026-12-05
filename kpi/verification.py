"""Client physical verification (CDC re-verification): ODK submissions compared with the EMR.

Input: the Kobo / ODK export of the "Client Physical Verification - ECEWS" form (inbox/odk_verification*.xlsx
or .csv; XML names or labels as headers, with or without the group path). Each submission carries the
facility DATIM code and the client's EMR patient identifier (the form's Client_Record_Key = DATIM|ID).

Each client is matched to the latest EMR line list (CDR linelist_flat) on DATIM code + ID (ART number,
then hospital number, then the EMR unique ID; punctuation, case and leading zeros ignored), and the row
gets the EMR status, EMR print (valid biometric), the NDR print status (joined earlier from the NDR file),
the last pickup and whether that pickup falls within 7 days of the date the client was seen.

The EMR's own verification module is not in the CDR yet: when its columns appear (config columns.linelist
verified / verified_date) they are read and compared too; until then that part shows as pending.

Clients the EMR shows at the facility since the exercise started (pharmacy pickup on or after the first
date seen) but with no ODK submission are the "not yet on ODK" list.

Only IDs and categories are kept: no names or dates of birth are read.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pandas as pd

# form field (XML name) -> our key; labels as exported with "labels" headers are matched as well
FIELDS = {
    "state": ("state",),
    "lga": ("lga",),
    "facility": ("facility_name", "facility name"),
    "datim": ("datim_code", "facility_datim"),
    "client_id": ("client_id_ecews", "client_id", "client id (patient identifier)"),
    "record_key": ("client_record_key",),
    "seen_where": ("client_seen_location", "where was the client seen?"),
    "seen_date": ("date_client_physically_seen", "date client physically seen"),
    "services": ("services_provided_during_verification", "services provided to client during verification"),
    "pims_done": ("client_verified_with_pims", "client verified with pims?"),
    "pims_outcome": ("pims_verification_outcome", "outcome of pims verification"),
    "submitted": ("_submission_time", "end"),
    "uuid": ("_uuid", "instanceid", "meta/instanceid"),
}
SERVICES = [("arv", "ARV refill"), ("sample", "VL sample"), ("result", "VL result"), ("adher", "Adherence counselling"),
            ("tb", "TB services"), ("violence", "Post-violence care"), ("other", "Other")]
VERIF_COLS = ["seen", "seen_where", "services", "pims", "emr", "emr_bio", "ndr_bio", "visit", "emr_verified", "repeat"]
LEFT_COLS = ["last_pickup", "emr_bio", "ndr_bio"]


def _key(s: pd.Series) -> pd.Series:
    """IDs compared without punctuation, case or leading zeros (TEK-12-0034 = tek120034 = TEK 12 34)."""
    return (s.fillna("").astype(str).str.upper().str.replace(r"[^0-9A-Z]", "", regex=True)
             .str.replace(r"(?<![0-9])0+(?=[0-9])", "", regex=True))


def read_odk(path: Path) -> pd.DataFrame:
    """The export's mapped columns only, one row per submission."""
    path = Path(path)
    raw = pd.read_csv(path, dtype=str, sep=None, engine="python") if path.suffix.lower() == ".csv" else pd.read_excel(path, dtype=str)
    norm = {c: str(c).strip().lower().split("/")[-1] for c in raw.columns}
    full = {c: str(c).strip().lower() for c in raw.columns}
    out = pd.DataFrame(index=raw.index)
    for key, names in FIELDS.items():
        hit = next((c for n in names for c in raw.columns if norm[c] == n or full[c] == n), None)
        out[key] = raw[hit] if hit is not None else ""
    # select_multiple exported as one 0/1 column per choice ("services.../arv_refill"): rebuild the list
    svc_cols = [c for c in raw.columns if "/" in str(c) and str(c).lower().split("/")[-2:-1] and
                any(n in str(c).lower() for n in ("services_provided", "services provided"))]
    if svc_cols and out["services"].fillna("").eq("").all():
        out["services"] = raw[svc_cols].apply(lambda r: " ".join(str(c).split("/")[-1] for c in svc_cols
                                                                  if str(r[c]).strip() in ("1", "True", "true", "1.0")), axis=1)
    out = out.fillna("")
    if out["record_key"].ne("").any():          # DATIM|ID from the form when the separate columns are blank
        kk = out["record_key"].str.split("|", n=1, expand=True)
        if kk.shape[1] == 2:
            out["datim"] = out["datim"].where(out["datim"].ne(""), kk[0])
            out["client_id"] = out["client_id"].where(out["client_id"].ne(""), kk[1])
    out = out[out["client_id"].str.strip().ne("")]
    return out.reset_index(drop=True)


def _services(s: str) -> str:
    s = str(s).lower()
    got = [lab for k, lab in SERVICES if k in s.replace("_", " ")]
    return "; ".join(got) if got else "None recorded"


def _pims(done: str, outcome: str) -> str:
    o, d = str(outcome).lower(), str(done).strip().lower()
    if "dup" in o:
        return "Duplicate"
    if "invalid" in o:
        return "Invalid fingerprint"
    if "unique" in o:
        return "Unique"
    if d in ("no", "0", "false"):
        return "Not checked on PIMS"
    return "Not recorded"


def _emr_status(s) -> str:
    s = "" if s is None or (isinstance(s, float) and s != s) else str(s).strip()
    s = "" if s.lower() in ("nan", "none", "nat") else s
    low = s.lower()
    if not s:
        return "No status"
    if low == "active":
        return "Active"
    if "ltfu" in low or "lost" in low:
        return "IIT / LTFU"
    if "death" in low or "dead" in low:
        return "Dead"
    if "transfer" in low:
        return "Transferred out"
    if "discontinu" in low or "stop" in low:
        return "Discontinued"
    if "could not verify" in low:
        return "Could not verify"
    if "duplicate" in low:
        return "Duplicate record"
    return s


def _ndr(s) -> str:
    s = "" if s is None or (isinstance(s, float) and s != s) else str(s).strip().upper()
    s = "" if s in ("NAN", "NONE") else s
    return {"ENROLLED": "Enrolled", "DUPLICATE": "Duplicate", "": "Not in NDR", "ADJUDICATIONWAITING": "Awaiting adjudication",
            "NO_VALID_DATA": "No valid print data"}.get(s, s.replace("_", " ").capitalize())


def match(odk: pd.DataFrame, ll: pd.DataFrame, lc: dict) -> pd.DataFrame:
    """Each ODK client with its EMR row index (-1 when not found). One EMR row per client."""
    cid, dat = _key(odk["client_id"]), _key(odk["datim"])
    out = pd.Series(-1, index=odk.index)
    ldat = _key(ll[lc["datim"]]) if lc.get("datim") in ll else pd.Series("", index=ll.index)
    for col in (lc.get("art_no"), lc.get("hosp_no"), lc.get("id")):
        if not col or col not in ll:
            continue
        k = _key(ll[col])
        ok = k.ne("")
        both = pd.Series(range(len(ll)), index=ll.index)[ok].groupby([ldat[ok], k[ok]]).first()
        alone = pd.Series(range(len(ll)), index=ll.index)[ok].groupby(k[ok]).agg(lambda x: x.iloc[0] if len(x) == 1 else -1)
        todo = out.eq(-1) & cid.ne("")
        hit = [both.get((d, c), -1) for d, c in zip(dat[todo], cid[todo])]
        out.loc[todo] = hit
        todo = out.eq(-1) & cid.ne("")          # no DATIM match: an ID that is unique across the state(s)
        out.loc[todo] = [alone.get(c, -1) for c in cid[todo]]
    return out


def compare(odk: pd.DataFrame, ll: pd.DataFrame, lc: dict, as_of: dt.date) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """(verified clients, EMR clients seen since the start but not on ODK, summary)."""
    from .measures import _datetimes
    if "period" in ll and ll["period"].nunique() > 1:
        ll = ll[ll["period"].astype(str) == ll["period"].astype(str).max()]
    ll = ll.reset_index(drop=True)
    odk = odk.copy()
    odk["seen_dt"] = _datetimes(odk["seen_date"])
    odk["sub_dt"] = _datetimes(odk["submitted"].astype(str).str[:19])
    # one row per client: the latest submission; extra submissions are counted
    odk["ckey"] = _key(odk["datim"]) + "|" + _key(odk["client_id"])
    odk = odk.sort_values(["ckey", "sub_dt", "seen_dt"])
    rep = odk.groupby("ckey")["ckey"].transform("size")
    odk = odk.assign(repeat=rep).drop_duplicates("ckey", keep="last").reset_index(drop=True)
    i = match(odk, ll, lc)
    found = i.ge(0)
    e = ll.iloc[i.where(found, 0).to_numpy()].reset_index(drop=True)
    st = e[lc["status"]].astype(str).map(_emr_status).where(found.to_numpy(), "Not found in EMR")
    vb = e[lc["valid_bio"]].astype(str).str.strip().str.lower() if lc.get("valid_bio") in e else pd.Series("", index=e.index)
    emr_bio = vb.map(lambda v: "Valid print" if v == "yes" else "Invalid print" if v == "no" else "No print").where(found.to_numpy(), "")
    ndr_bio = (e["bio_fp_status"].map(_ndr) if "bio_fp_status" in e else pd.Series("NDR not joined", index=e.index)).where(found.to_numpy(), "")
    pick = _datetimes(e[lc["last_pickup"]]) if lc.get("last_pickup") in e else pd.Series(pd.NaT, index=e.index)
    gap = (pick - odk["seen_dt"]).dt.days.abs()
    visit = pd.Series("No pickup within 7 days", index=odk.index)
    visit[gap.le(7)] = "Pickup within 7 days"
    visit[odk["seen_dt"].isna()] = "No date seen"
    visit[~found] = ""
    vcol = lc.get("verified")
    if vcol and vcol in ll:
        v = e[vcol].astype(str).str.strip().str.lower()
        emr_v = v.map(lambda x: "Verified on EMR" if x in ("yes", "1", "true", "verified") else "Not verified on EMR").where(found.to_numpy(), "")
        module = True
    else:
        emr_v, module = pd.Series("Module not in CDR yet", index=odk.index).where(found, ""), False
    if lc.get("datim") in ll:            # clients not found: the facility the form's DATIM code has in the EMR
        dmap = ll.assign(_k=_key(ll[lc["datim"]])).drop_duplicates("_k").set_index("_k")[lc["facility"]]
        dfac = _key(odk["datim"]).map(dmap)
        dsta = _key(odk["datim"]).map(ll.assign(_k=_key(ll[lc["datim"]])).drop_duplicates("_k").set_index("_k")[lc["state"]])
    else:
        dfac = dsta = pd.Series(None, index=odk.index)
    sex = e[lc["sex"]].astype(str).str[:1].str.upper().where(found.to_numpy(), "U") if lc.get("sex") in e else "U"
    from .measures import age_band
    age = e[lc["age"]].map(age_band).where(found.to_numpy(), "") if lc.get("age") in e else ""
    clients = pd.DataFrame({
        "state": odk["state"], "lga": odk["lga"], "facility": odk["facility"], "datim": odk["datim"],
        "emr_state": e[lc["state"]].where(found.to_numpy(), dsta.fillna("").to_numpy()),
        "emr_facility": e[lc["facility"]].where(found.to_numpy(), dfac.fillna("").to_numpy()),
        "sex": sex, "age": age,
        "client_id": odk["client_id"].astype(str).str.strip(),
        "art_no": e[lc["art_no"]].astype(str).where(found.to_numpy(), "") if lc.get("art_no") in e else "",
        "seen": odk["seen_dt"].dt.strftime("%Y-%m-%d").fillna(""), "seen_where": odk["seen_where"].astype(str).str.strip().str.title().replace("", "Not recorded"),
        "services": odk["services"].map(_services), "pims": [_pims(d, o) for d, o in zip(odk["pims_done"], odk["pims_outcome"])],
        "emr": st.to_numpy(), "emr_bio": emr_bio.to_numpy(), "ndr_bio": ndr_bio.to_numpy(), "visit": visit.to_numpy(),
        "emr_verified": emr_v.to_numpy(), "repeat": (odk["repeat"] - 1).astype(int).to_numpy(),
        "last_pickup": pick.dt.strftime("%Y-%m-%d").fillna("").to_numpy(),
    })
    # EMR clients seen at the facility since the exercise started, not on ODK
    start = odk["seen_dt"].min()
    left = pd.DataFrame()
    if pd.notna(start) and lc.get("last_pickup") in ll:
        lp = _datetimes(ll[lc["last_pickup"]])
        took = set(i[found].tolist())
        m = lp.ge(start) & lp.le(pd.Timestamp(as_of)) & ~pd.Series(ll.index.isin(list(took)), index=ll.index)
        if lc.get("status") in ll:
            m &= ll[lc["status"]].astype(str).str.strip().str.lower().eq("active")
        L = ll[m]
        vbl = L[lc["valid_bio"]].astype(str).str.strip().str.lower() if lc.get("valid_bio") in L else pd.Series("", index=L.index)
        left = pd.DataFrame({
            "state": L[lc["state"]], "lga": L[lc["lga"]] if lc.get("lga") in L else "", "facility": L[lc["facility"]],
            "datim": L[lc["datim"]] if lc.get("datim") in L else "",
            "sex": L[lc["sex"]].astype(str).str[:1].str.upper() if lc.get("sex") in L else "U",
            "age": L[lc["age"]].map(age_band) if lc.get("age") in L else "",
            "art_no": L[lc["art_no"]].astype(str) if lc.get("art_no") in L else "",
            "hosp_no": L[lc["hosp_no"]].astype(str) if lc.get("hosp_no") in L else "",
            "last_pickup": lp[m].dt.strftime("%Y-%m-%d"),
            "emr_bio": vbl.map(lambda v: "Valid print" if v == "yes" else "Invalid print" if v == "no" else "No print"),
            "ndr_bio": L["bio_fp_status"].map(_ndr) if "bio_fp_status" in L else "NDR not joined",
        }).reset_index(drop=True)
    summary = {"submissions": int(len(odk) + (odk["repeat"] - 1).sum()), "clients": int(len(odk)), "found": int(found.sum()),
               "start": start.date().isoformat() if pd.notna(start) else "", "module": module,
               "linelist_as_of": str(ll["period"].astype(str).max()) if "period" in ll else ""}
    return clients, left, summary


def encode(clients: pd.DataFrame, left: pd.DataFrame, summary: dict, master: pd.DataFrame, file_name: str) -> tuple[dict, dict]:
    """(figures, client list): figures = one row per client with facility index, sex, age and categories (no IDs),
    kept in every build; the client list = the IDs in the same order (client-list builds only)."""
    from .engine import facility_order, facility_key, _fkey
    from .measures import AGE_BANDS, UNKNOWN_AGE
    order = facility_order(master)
    fac_idx = {f: i for i, f in enumerate(order["facility"])}
    sex_i, age_i = {"F": 0, "M": 1, "U": 2}, {a: i for i, a in enumerate(AGE_BANDS + [UNKNOWN_AGE])}

    def rows(df, cols, kind):
        if df is None or df.empty:
            return [], {}, []
        # facility: the EMR facility when matched (master names), else the form's facility name
        df = df.copy()
        if "emr_facility" in df:
            df["facility"] = df["emr_facility"].where(df["emr_facility"].astype(str).ne(""), df["facility"])
            df["state"] = df["emr_state"].where(df["emr_state"].astype(str).ne(""), df["state"])
        m = master.assign(fkey=master["facility"].map(facility_key)).drop_duplicates("fkey").set_index("fkey")
        fk = _fkey(df["facility"].astype(str))
        df["facility"] = fk.map(m["facility"]).fillna(df["facility"].astype(str))
        lookup = {k: sorted(df[k].astype(str).unique().tolist()) for k in cols if k not in ("repeat", "seen", "last_pickup")}
        idx = {k: {v: j for j, v in enumerate(lookup[k])} for k in lookup}
        out = []
        for r in df.to_dict("records"):
            out.append([int(fac_idx.get(r["facility"], -1)), sex_i.get(str(r.get("sex", "U")), 2), age_i.get(r.get("age"), len(AGE_BANDS))]
                       + [idx[k][str(r[k])] if k in idx else (int(r[k]) if k == "repeat" else ("" if str(r[k]) in ("nan", "NaT", "None") else str(r[k]))) for k in cols])
        return out, lookup, df
    vr, vd, vdf = rows(clients, VERIF_COLS, "verif")
    lr, ld, ldf = rows(left, LEFT_COLS, "verif_left")
    # facilities named on the form that are not in the master list: kept by name
    unk = sorted({str(f) for f, r in zip(vdf["facility"], vr) if r[0] < 0}) if len(vr) else []
    figures = {"cols": VERIF_COLS, "rows": vr, "dict": vd, "left_cols": LEFT_COLS, "left": lr, "left_dict": ld,
               "unmatched_facilities": unk, "file": file_name, **summary}
    t = lambda x: "" if x is None or (isinstance(x, float) and x != x) or str(x).lower() in ("nan", "none", "nat") else str(x).strip()
    ids = {"cols": ["client_id", "art_no", "emr_facility"], "rows": [[t(r["client_id"]), t(r["art_no"]), t(r.get("emr_facility"))] for r in vdf.to_dict("records")] if len(vr) else [],
           "left_cols": ["art_no", "hosp_no", "datim"], "left": [[t(r["art_no"]), t(r["hosp_no"]), t(r["datim"])] for r in ldf.to_dict("records")] if len(lr) else []}
    return figures, ids


# ---------------------------------------------------------------------------------------------------------
# The EMR verification module (CDR public.client_verification, refreshed every two hours from the EMR):
# one row per client verified on the EMR. This is the programme's record of the exercise; the ODK export,
# when there is one, is compared with it. The base is last quarter's TX_CURR (quarter-end line list, the
# figure reported) and the appointment schedule gives the clients expected each week / month.
# ---------------------------------------------------------------------------------------------------------
MOD_COLS = ["date", "status", "services", "pims", "emr", "emr_bio", "ndr_bio", "base", "visit", "odk", "match", "sched", "approach",
            "out_when", "out_date"]
OUT_WHEN = ("On or after the verification day", "1–7 days before verification", "8–30 days before verification",
            "Over 30 days before verification", "Before the exercise started", "No outcome date on the EMR")
SCHED = ("Scheduled (appointment that week)", "Not scheduled: came before the appointment",
         "Not scheduled: came after a missed appointment", "No appointment date on the EMR")
APPROACH_NONE = "Not recorded yet"


def _approach(v) -> str:
    """Facility or community verification, from the module's setting / approach field."""
    s = "" if v is None or (isinstance(v, float) and v != v) else str(v).strip()
    lo = s.lower()
    if lo in ("", "nan", "none", "null"):
        return APPROACH_NONE
    if any(w in lo for w in ("comm", "home", "outreach", "door", "field", "tracking")):
        return "Community"
    if any(w in lo for w in ("facil", "clinic", "hospital", "site", "pharm")):
        return "Facility"
    return s[:1].upper() + s[1:]
DUE_KEYS = ("due", "due_v", "came", "came_v")


def _col(df: pd.DataFrame, *names) -> str | None:
    low = {str(c).lower().replace("_", ""): c for c in df.columns}
    for n in names:
        c = low.get(n.lower().replace("_", ""))
        if c is not None:
            return c
    return None


def _ckey(datim: pd.Series, cid: pd.Series) -> pd.Series:
    return _key(datim) + "|" + _key(cid)


def _active(df: pd.DataFrame, lc: dict) -> pd.Series:
    return df[lc["status"]].astype(str).str.strip().str.lower().eq("active") if lc.get("status") in df else pd.Series(True, index=df.index)


def _bio(df: pd.DataFrame, lc: dict) -> pd.Series:
    vb = df[lc["valid_bio"]].astype(str).str.strip().str.lower() if lc.get("valid_bio") in df else pd.Series("", index=df.index)
    return vb.map(lambda v: "Valid print" if v == "yes" else "Invalid print" if v == "no" else "No print")


def match_module(mod: pd.DataFrame, ll: pd.DataFrame, lc: dict) -> tuple[pd.Series, pd.Series]:
    """(EMR row per module client, -1 when not found; how it was matched). DATIM code + PepID when the
    table has the DATIM code, else facility name (aliases, case and punctuation ignored) + PepID, else a
    PepID found once in the client's state."""
    from .engine import _fkey
    pid = _key(mod[_col(mod, "pepId", "pep_id", "client_id")].astype(str))
    out, how = pd.Series(-1, index=mod.index), pd.Series("Not found in EMR", index=mod.index)
    pos = pd.Series(range(len(ll)), index=ll.index)
    lid = _key(ll[lc["art_no"]])
    dcol = _col(mod, "datimCode", "datim_code", "datim", "facilityDatim")
    steps = []
    if dcol is not None and lc.get("datim") in ll:
        steps.append(("DATIM code + PepID", _key(mod[dcol].astype(str)), _key(ll[lc["datim"]])))
    fcol = _col(mod, "facilityName", "facility_name", "facility")
    if fcol is not None:
        steps.append(("Facility name + PepID", _fkey(mod[fcol].astype(str)), _fkey(ll[lc["facility"]].astype(str))))
    scol = _col(mod, "state")
    if scol is not None:
        st = lambda s: s.astype(str).str.strip().str.upper().str.replace(r"\s*STATE$", "", regex=True)
        steps.append(("PepID within the state", st(mod[scol]), st(ll[lc["state"]])))
    for label, mk, lk in steps:
        ok = lid.ne("") & lk.ne("")
        g = pos[ok].groupby([lk[ok], lid[ok]]).agg(lambda x: x.iloc[0] if len(x) == 1 else -1)
        todo = out.eq(-1) & pid.ne("")
        if not todo.any():
            break
        hit = pd.Series([int(g.get((a, b), -1)) for a, b in zip(mk[todo], pid[todo])], index=todo[todo].index, dtype=int)
        out.loc[hit.index] = hit
        how.loc[hit[hit.ge(0)].index] = label
    return out, how


def _fac_idx(names: pd.Series, master: pd.DataFrame) -> pd.Series:
    """Index of each facility in the dashboard's facility order (-1 when not in the master list)."""
    from .engine import facility_order, facility_key, _fkey
    # one entry per site, as in the dashboard's facility list (engine dedupes the same way before encoding the cube)
    master = master.assign(_k=master["facility"].map(facility_key)).drop_duplicates("_k").drop(columns="_k")
    order = facility_order(master)
    idx = {f: i for i, f in enumerate(order["facility"])}
    m = master.assign(fkey=master["facility"].map(facility_key)).drop_duplicates("fkey").set_index("fkey")["facility"]
    return _fkey(names.astype(str)).map(m).map(idx).fillna(-1).astype(int)


def _sex_age(df: pd.DataFrame, lc: dict) -> tuple[pd.Series, pd.Series]:
    from .measures import AGE_BANDS, UNKNOWN_AGE, age_bands
    sx = df[lc["sex"]].astype(str).str.strip().str[:1].str.upper().map({"F": 0, "M": 1}).fillna(2).astype(int) if lc.get("sex") in df else pd.Series(2, index=df.index)
    bands = AGE_BANDS + [UNKNOWN_AGE]
    ag = age_bands(df[lc["age"]]).fillna(UNKNOWN_AGE).map({a: i for i, a in enumerate(bands)}).fillna(len(AGE_BANDS)).astype(int) if lc.get("age") in df else pd.Series(len(AGE_BANDS), index=df.index)
    return sx, ag


def module_view(mod: pd.DataFrame, ll: pd.DataFrame, lc: dict, master: pd.DataFrame, as_of: dt.date,
                base: pd.DataFrame | None = None, base_label: str = "", snaps: list | None = None,
                odk: pd.DataFrame | None = None, start: str = "", window: int = 7) -> tuple[dict, dict]:
    """(figures, client list) for the Verification page from the EMR module table.

    figures (no IDs): rows = one per verified client [facility, sex, age, MOD_COLS...]; base = last quarter's
    TX_CURR by facility, sex and age [facility, sex, age, active, unique]; due / due_m = clients with a
    pharmacy appointment each week / month from the line list saved before it [facility, period, due, due and
    verified, came (pickup; -1 until a later line list shows it), came and verified]; ahead = active clients
    of the latest line list by week of their next appointment [facility, week, all, not yet verified];
    left = active clients with a pickup since the exercise started and no verification; next = active
    clients with an appointment in the next three weeks not yet verified."""
    from .measures import _datetimes
    if "period" in ll and ll["period"].nunique() > 1:
        ll = ll[ll["period"].astype(str) == ll["period"].astype(str).max()]
    ll = ll.reset_index(drop=True)
    ll_date = pd.to_datetime(str(ll["period"].astype(str).max())[:10]).date() if "period" in ll and len(ll) else as_of
    mod = mod.copy().reset_index(drop=True)
    dcol = _col(mod, "verificationDate", "verification_date", "date")
    mod["_d"] = _datetimes(mod[dcol].astype(str).str[:10]) if dcol else pd.NaT
    i, how = match_module(mod, ll, lc)
    found = i.ge(0)
    # a client verified more than once: the latest verification
    lkey = _ckey(ll[lc["datim"]], ll[lc["art_no"]]) if lc.get("datim") in ll else _key(ll[lc["art_no"]])
    mkey = pd.Series([lkey.iloc[j] if j >= 0 else f"?{k}" for j, k in zip(i, range(len(i)))], index=mod.index)
    mod = mod.assign(_i=i, _how=how, _k=mkey).sort_values("_d")
    rep = mod.groupby("_k")["_k"].transform("size")
    mod = mod.assign(_rep=rep - 1).drop_duplicates("_k", keep="last").reset_index(drop=True)
    i, how, found = mod["_i"], mod["_how"], mod["_i"].ge(0)
    e = ll.iloc[i.where(found, 0).to_numpy()].reset_index(drop=True)
    fnd = found.to_numpy()
    sx, ag = _sex_age(e, lc)
    from .measures import AGE_BANDS
    sx, ag = sx.where(fnd, 2), ag.where(fnd, len(AGE_BANDS))
    emr = e[lc["status"]].astype(str).map(_emr_status).where(fnd, "Not found in EMR")
    emr_bio = _bio(e, lc).where(fnd, "")
    ndr_bio = (e["bio_fp_status"].map(_ndr) if "bio_fp_status" in e else pd.Series("NDR not joined", index=e.index)).where(fnd, "")
    pick = _datetimes(e[lc["last_pickup"]]) if lc.get("last_pickup") in e else pd.Series(pd.NaT, index=e.index)
    gap = (pick - mod["_d"]).dt.days.abs()
    visit = pd.Series("No pickup within %d days" % window, index=mod.index)
    visit[gap.le(window)] = "Pickup within %d days" % window
    visit[mod["_d"].dt.date.gt(ll_date) & ~gap.le(window)] = "After the latest line list"
    visit[mod["_d"].isna()] = "No date"
    visit[~found] = ""
    # last quarter's TX_CURR
    bkeys, ukeys, base_rows = set(), set(), []
    if base is not None and len(base):
        b = base[_active(base, lc)].copy()
        bk = _ckey(b[lc["datim"]], b[lc["art_no"]])
        bkeys = set(bk)
        uq = b["ndr_unique"].astype(str).str.lower().eq("yes") if "ndr_unique" in b else pd.Series(False, index=b.index)
        ukeys = set(bk[uq.to_numpy()])
        bsx, bag = _sex_age(b, lc)
        g = pd.DataFrame({"f": _fac_idx(b[lc["facility"]], master).to_numpy(), "s": bsx.to_numpy(), "a": bag.to_numpy(), "u": uq.astype(int).to_numpy()})
        base_rows = g.groupby(["f", "s", "a"]).agg(n=("u", "size"), u=("u", "sum")).reset_index().astype(int).values.tolist()
    ck = pd.Series([lkey.iloc[j] if j >= 0 else "" for j in i], index=mod.index)
    inbase = ck.map(lambda k: "In the Q4 TX_CURR (unique)" if k in ukeys else "In the Q4 TX_CURR" if k in bkeys else "Not in the Q4 TX_CURR").where(found, "")
    if not bkeys:
        inbase = pd.Series("", index=mod.index)
    # the ODK form, when an export is there: same client (DATIM code + ID) on both
    odkset = set()
    if odk is not None and len(odk):
        odkset = set(_ckey(odk["datim"], odk["client_id"]))
        onodk = ck.map(lambda k: "Also on ODK" if k in odkset else "Not on ODK").where(found, "")
    else:
        onodk = pd.Series("", index=mod.index)
    g_ = lambda c, d="": mod[c].astype(str).str.strip() if c else pd.Series(d, index=mod.index)
    stc, svc, pvc, poc = (_col(mod, x) for x in ("verificationStatus", "verificationServices", "verificationPimsVerified", "verificationPimsOutcome"))
    fac_name = e[lc["facility"]].where(fnd, g_(_col(mod, "facilityName")).to_numpy())
    # scheduled or not: the client's next pharmacy appointment on the line list saved on or before the verification
    sn_ = sorted([(d, s) for d, s in (snaps or []) if s is not None and len(s)] + [(ll_date, ll)], key=lambda x: x[0])
    appt_maps = []
    for d_, s_ in sn_:
        k_ = _ckey(s_[lc["datim"]], s_[lc["art_no"]]) if lc.get("datim") in s_ else _key(s_[lc["art_no"]])
        a_ = pd.Series(_datetimes(s_[lc["next_appt"]]).to_numpy(), index=k_.to_numpy()) if lc.get("next_appt") in s_ else pd.Series(dtype="datetime64[ns]")
        appt_maps.append((pd.Timestamp(d_), a_[~a_.index.duplicated()]))
    ck_ = pd.Series([lkey.iloc[j] if j >= 0 else "" for j in i], index=mod.index)
    sched = []
    for k_, d_, ok_ in zip(ck_, mod["_d"], fnd):
        if not ok_:
            sched.append(""); continue
        pool = [m for t, m in appt_maps if pd.isna(d_) or t <= d_] or [appt_maps[0][1]]
        ap = pool[-1].get(k_, pd.NaT)
        if pd.isna(ap) or pd.isna(d_):
            sched.append(SCHED[3])
        elif abs((d_ - ap).days) <= window:
            sched.append(SCHED[0])
        elif ap > d_:
            sched.append(SCHED[1])
        else:
            sched.append(SCHED[2])
    apc = _col(mod, "verificationSeen", "verificationSeenAt", "verificationSeenWhere", "verificationPlace", "verificationVenue",
               "verificationApproach", "verificationSetting", "verificationLocation", "verificationType", "verificationMode",
               "verificationModality", "seen", "seenAt", "seenWhere", "placeSeen", "approach", "setting", "location", "modality")
    approach = g_(apc).map(_approach) if apc else pd.Series(APPROACH_NONE, index=mod.index)
    # TO / dead / stopped: when the EMR outcome was recorded, against the verification date and the exercise start
    od = _datetimes(e[lc["outcome_date"]]) if lc.get("outcome_date") in e else pd.Series(pd.NaT, index=e.index)
    st0 = pd.Timestamp(start) if start else (mod["_d"].min() if mod["_d"].notna().any() else pd.NaT)
    out_when, out_date = [], []
    for em_, o_, d_ in zip(emr, od, mod["_d"]):
        if em_ not in ("Transferred out", "Dead", "Discontinued"):
            out_when.append(""); out_date.append(""); continue
        if pd.isna(o_) or pd.isna(d_):
            out_when.append(OUT_WHEN[5]); out_date.append(""); continue
        out_date.append(o_.strftime("%Y-%m-%d"))
        gap = (d_.normalize() - o_.normalize()).days
        out_when.append(OUT_WHEN[0] if gap <= 0 else OUT_WHEN[4] if pd.notna(st0) and o_ < st0 else
                        OUT_WHEN[1] if gap <= 7 else OUT_WHEN[2] if gap <= 30 else OUT_WHEN[3])
    cl = pd.DataFrame({
        "f": _fac_idx(pd.Series(fac_name), master).to_numpy(), "s": sx.to_numpy(), "a": ag.to_numpy(),
        "date": mod["_d"].dt.strftime("%Y-%m-%d").fillna("").to_numpy(),
        "status": g_(stc).str.title().replace({"": "Not recorded", "Nan": "Not recorded", "None": "Not recorded"}).to_numpy(),
        "services": g_(svc).map(_services).to_numpy(),
        "pims": [_pims(d, o) for d, o in zip(g_(pvc).replace({"nan": "", "None": ""}), g_(poc).replace({"nan": "", "None": ""}))],
        "emr": emr.to_numpy(), "emr_bio": emr_bio.to_numpy(), "ndr_bio": ndr_bio.to_numpy(), "base": inbase.to_numpy(),
        "visit": visit.to_numpy(), "odk": onodk.to_numpy(), "match": how.to_numpy(),
        "sched": sched, "approach": approach.to_numpy(), "out_when": out_when, "out_date": out_date,
    })
    vset = set(ck[found])
    # appointments: the clients due each week / month, from the line list saved just before it
    snaps = sorted([(d, s) for d, s in (snaps or []) if s is not None and len(s)] + [(ll_date, ll)], key=lambda x: x[0])
    first = pd.Timestamp(start) if start else (mod["_d"].min() if mod["_d"].notna().any() else pd.Timestamp(as_of))
    today = pd.Timestamp(as_of)

    def due_rows(periods):
        out = []
        for pi, (a, z) in enumerate(periods):
            before = [x for x in snaps if pd.Timestamp(x[0]) <= a]
            if not before:
                continue
            s = before[-1][1]
            s = s[_active(s, lc)]
            na = _datetimes(s[lc["next_appt"]])
            d = s[(na >= a) & (na <= z)]
            if d.empty:
                continue
            k = _ckey(d[lc["datim"]], d[lc["art_no"]])
            after = [x for x in snaps if pd.Timestamp(x[0]) >= z]
            fi = _fac_idx(d[lc["facility"]], master)
            t = pd.DataFrame({"f": fi.to_numpy(), "v": k.isin(vset).astype(int).to_numpy()})
            if after:
                lat = after[0][1]
                lk = _ckey(lat[lc["datim"]], lat[lc["art_no"]])
                lp = pd.Series(_datetimes(lat[lc["last_pickup"]]).to_numpy(), index=lk.to_numpy())
                lp = lp[~lp.index.duplicated()]
                came = k.map(lp).ge(a - pd.Timedelta(days=window)).astype(int).to_numpy()
                t["c"], t["cv"] = came, came * t["v"].to_numpy()
            else:
                t["c"], t["cv"] = -1, -1
            agg_ = t.groupby("f").agg(due=("v", "size"), dv=("v", "sum"), c=("c", "sum"), cv=("cv", "sum")).reset_index()
            for r in agg_.itertuples():
                out.append([int(r.f), pi, int(r.due), int(r.dv), -1 if not after else int(r.c), -1 if not after else int(r.cv)])
        return out
    mon0 = (first - pd.Timedelta(days=first.weekday())).normalize()
    weeks = [(w, w + pd.Timedelta(days=6)) for w in pd.date_range(mon0, today + pd.Timedelta(days=13), freq="7D")]
    months = [(m, m + pd.offsets.MonthEnd(0)) for m in pd.date_range(first.normalize().replace(day=1), today.normalize().replace(day=1), freq="MS")]
    due, due_m = due_rows(weeks), due_rows(months)
    # the road ahead: active clients of the latest line list by week of their next appointment
    act = ll[_active(ll, lc)]
    ak = _ckey(act[lc["datim"]], act[lc["art_no"]])
    na = _datetimes(act[lc["next_appt"]])
    wk0 = (pd.Timestamp(ll_date) - pd.Timedelta(days=pd.Timestamp(ll_date).weekday())).normalize()
    wi = ((na - wk0).dt.days // 7)
    wi = wi.where(wi.ge(0), -1).clip(upper=26).fillna(-1).astype(int)       # -1 = overdue, 26 = 26 weeks or later
    ah = pd.DataFrame({"f": _fac_idx(act[lc["facility"]], master).to_numpy(), "w": wi.to_numpy(), "nv": (~ak.isin(vset)).astype(int).to_numpy(),
                       "b": ak.isin(bkeys).astype(int).to_numpy() if bkeys else 1})
    ahead = ah.groupby(["f", "w"]).agg(n=("nv", "size"), nv=("nv", "sum"), b=("b", "sum")).reset_index().astype(int).values.tolist()
    # follow-up lists: came since the exercise started but not verified; due in the next three weeks, not verified
    lp = _datetimes(act[lc["last_pickup"]])
    lm = lp.ge(first) & ~ak.isin(vset)
    nm = na.gt(pd.Timestamp(ll_date)) & na.le(today + pd.Timedelta(days=21)) & ~ak.isin(vset)

    def fl(m, dcol_):
        L = act[m.to_numpy()]
        if L.empty:
            return [], []
        lsx, lag = _sex_age(L, lc)
        rows = pd.DataFrame({"f": _fac_idx(L[lc["facility"]], master).to_numpy(), "s": lsx.to_numpy(), "a": lag.to_numpy(),
                             "d": dcol_[m].dt.strftime("%Y-%m-%d").fillna("").to_numpy(), "eb": _bio(L, lc).to_numpy(),
                             "nb": (L["bio_fp_status"].map(_ndr) if "bio_fp_status" in L else pd.Series("NDR not joined", index=L.index)).to_numpy(),
                             "b": ak[m].isin(bkeys).map({True: "In the Q4 TX_CURR", False: "Not in the Q4 TX_CURR"}).to_numpy()})
        t = lambda x: "" if x is None or str(x).lower() in ("nan", "none", "nat") else str(x).strip()
        ids = [[t(a), t(h), t(d)] for a, h, d in zip(L[lc["art_no"]], L[lc["hosp_no"]] if lc.get("hosp_no") in L else [""] * len(L), L[lc["datim"]])]
        return rows.values.tolist(), ids
    left, left_ids = fl(lm, lp)
    nxt, nxt_ids = fl(nm, na)
    # categories as indices
    dic = {k: sorted(cl[k].astype(str).unique().tolist()) for k in MOD_COLS if k != "date"}
    enc = cl.copy()
    for k, vals in dic.items():
        m = {v: j for j, v in enumerate(vals)}
        enc[k] = enc[k].astype(str).map(m)
    side = ["Valid print", "Invalid print", "No print"]
    ndrs = sorted({r[5] for r in left + nxt} | {"Enrolled"})
    bs = ["In the Q4 TX_CURR", "Not in the Q4 TX_CURR"]
    code = lambda rows: [[r[0], r[1], r[2], r[3], side.index(r[4]), ndrs.index(r[5]), bs.index(r[6])] for r in rows]
    unk = mod.loc[~found, [c for c in (_col(mod, "state"), _col(mod, "facilityName")) if c]].astype(str)
    unmatched = unk.value_counts().reset_index().values.tolist() if len(unk) else []
    figures = {"v": 2, "source": "EMR verification module (CDR public.client_verification)", "cols": MOD_COLS,
               "rows": enc[["f", "s", "a"] + MOD_COLS].values.tolist(), "dict": dic,
               "repeats": int(mod["_rep"].sum()), "records": int(len(mod) + mod["_rep"].sum()),
               "start": first.date().isoformat(), "latest": mod["_d"].max().date().isoformat() if mod["_d"].notna().any() else "",
               "linelist_as_of": ll_date.isoformat(), "window": window,
               "base_label": base_label, "base": base_rows,
               "weeks": [a.date().isoformat() for a, _ in weeks], "due": due,
               "months": [a.strftime("%Y-%m") for a, _ in months], "due_m": due_m,
               "ahead_from": wk0.date().isoformat(), "ahead": ahead,
               "side": {"bio": side, "ndr": ndrs, "base": bs},
               "left_cols": ["last_pickup", "emr_bio", "ndr_bio", "base"], "left": code(left),
               "next_cols": ["appt", "emr_bio", "ndr_bio", "base"], "next": code(nxt),
               "unmatched": unmatched, "odk_file": "", "odk_only": 0, "has_datim": _col(mod, "datimCode", "datim_code", "datim") is not None,
               "has_approach": apc is not None}
    if odk is not None and len(odk):
        figures["odk_only"] = int(len(odkset - vset))
    ids = {"cols": ["pepid", "hosp_no", "datim"],
           "rows": [[str(mod[_col(mod, "pepId")].iloc[j]).strip(), str(e[lc["hosp_no"]].iloc[j]) if fnd[j] and lc.get("hosp_no") in e else "",
                     str(e[lc["datim"]].iloc[j]) if fnd[j] else ""] for j in range(len(mod))],
           "left": left_ids, "next": nxt_ids}
    return figures, ids
