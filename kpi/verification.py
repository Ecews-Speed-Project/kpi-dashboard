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
