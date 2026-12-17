"""Weekly -> monthly rolling merge for the two DHIS2 instances.

The rule, in one line:
    for every facility x month x table, use the MONTHLY report if it exists,
    otherwise the sum of the WEEKLY reports that fall in that month.
Monthly data entry runs until the 13th of the next month, so a month's monthly reports are used
only from that day (switch_day): until then the whole month stays on its weekly reports.

So while a month is open, the weeks keep adding up ("real time"). As soon as
a facility submits its monthly report, that facility's weeks for the month are
dropped and the monthly value replaces them. Nothing is ever double counted.
Completed quarters (last month past its switch day) are monthly instance only: a facility
with weekly reports but no monthly report no longer counts, so they equal DHIS2 monthly exactly.

Input frames (long format, one row per value) need these columns:
    table, period, facility_key, state, lga, facility, dataname, disagg, value
"""
from __future__ import annotations

import datetime as dt
import re

import pandas as pd

WEEK_RE = re.compile(r"^(\d{4})W(\d{1,2})$")
MONTH_RE = re.compile(r"^(\d{4})(\d{2})$")

KEYS = ["table", "facility_key", "month"]

# Data elements only the weekly instance has (added Nov 2026: New OPD Attendance, PHRH subset of Mobile,
# PMTCT_ART GC7). They sit in forms whose monthly report replaces the weeks, so they move to a table of
# their own ("<table>_WK") and are kept even after the month's monthly report lands. Only while the
# monthly instance does not carry them: once it does, the normal rule applies.
WEEKLY_ONLY = ["New OPD Attendance", "HTS_TST_MOBILE-Persons at higher risk of HIV(PHRH)",
               "HTS_TST_POS_MOBILE-Persons at higher risk of HIV(PHRH)", "PMTCT_ART_GC7"]


def split_weekly_only(weekly: pd.DataFrame, monthly: pd.DataFrame) -> pd.DataFrame:
    if not len(weekly) or "dataname" not in weekly:
        return weekly
    have = set(monthly["dataname"].astype(str).str.strip()) if len(monthly) else set()
    names = {n for n in WEEKLY_ONLY if n not in have}
    hit = weekly["dataname"].astype(str).str.strip().isin(names)
    if not hit.any():
        return weekly
    w = weekly.copy()
    w.loc[hit, "table"] = w.loc[hit, "table"].astype(str) + "_WK"
    return w
DIMS = ["table", "month", "facility_key", "state", "lga", "facility", "dataname", "disagg"]


def week_bounds(period: str) -> tuple[dt.date, dt.date]:
    """DHIS2 ISO weekly period '2026W41' -> (Monday, Sunday)."""
    m = WEEK_RE.match(period)
    if not m:
        raise ValueError(f"Not a weekly period: {period}")
    monday = dt.date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    return monday, monday + dt.timedelta(days=6)


def week_to_month(period: str, rule: str = "thursday") -> str:
    """Assign an ISO week to a month (YYYY-MM) using the configured rule."""
    mon, sun = week_bounds(period)
    day = {"thursday": mon + dt.timedelta(days=3), "week_end": sun, "week_start": mon}[rule]
    return f"{day.year}-{day.month:02d}"


def _wk_key(period: str):
    """Sort DHIS2 weeks by date: '2026W9' comes before '2026W41'."""
    m = WEEK_RE.match(str(period))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def period_start(period: str) -> dt.date:
    """First day of a DHIS2 weekly ('2026W41') or monthly ('202609') period;
    date.min for any other period type."""
    p = str(period)
    if WEEK_RE.match(p):
        return week_bounds(p)[0]
    m = MONTH_RE.match(p)
    return dt.date(int(m.group(1)), int(m.group(2)), 1) if m else dt.date.min


def switch_date(month: str, day: int) -> dt.date:
    """'2026-10', 13 -> 13 Nov 2026: the day that month's monthly reports take over."""
    y, mo = map(int, month.split("-"))
    return dt.date(y + (mo == 12), mo % 12 + 1, day)


def month_of(period: str) -> str:
    m = MONTH_RE.match(period)
    if not m:
        raise ValueError(f"Not a monthly period: {period}")
    return f"{m.group(1)}-{m.group(2)}"


def merge_weekly_monthly(weekly: pd.DataFrame, monthly: pd.DataFrame,
                         rule: str = "thursday", takeover: str = "facility_table",
                         closed_months: set[str] | None = None, keep_weeks: bool = False,
                         as_of: dt.date | None = None, switch_day: int | None = None) -> pd.DataFrame:
    """switch_day: a month's monthly reports count only from this day of the following month
    (as of as_of); before that the month stays weekly. Return the merged fact table with provenance columns:
        source          'monthly' | 'weekly'
        weeks           comma list of weeks used (weekly rows only)
    """
    w = split_weekly_only(weekly, monthly).copy()
    m = monthly.copy()
    w["month"] = w["period"].map(lambda p: week_to_month(p, rule))
    m["month"] = m["period"].map(month_of)
    if switch_day and as_of and len(m):
        m = m[m["month"].map(lambda mo: switch_date(mo, switch_day) <= as_of)]

    if takeover == "facility_table":
        submitted = m[KEYS].drop_duplicates()
        w = w.merge(submitted.assign(_has_monthly=True), on=KEYS, how="left")
        w = w[w["_has_monthly"].isna()].drop(columns="_has_monthly")
        if switch_day and as_of and len(m):
            # Completed quarters come from the monthly instance only: once a quarter's last month has
            # switched, weekly reports from facilities with no monthly report no longer add to any of its
            # months, so a completed quarter equals DHIS2 monthly exactly. The open quarter keeps the
            # weekly fill-in. Tables the monthly instance lacks stay weekly.
            def quarter_done(mo: str) -> bool:
                y, n = map(int, mo.split("-"))
                last = n + (-n) % 3                       # Dec, Mar, Jun or Sep
                return switch_date(f"{y}-{last:02d}", switch_day) <= as_of
            done = m.loc[m["month"].map(quarter_done), ["table", "month"]].drop_duplicates().assign(_closed=True)
            w = w.merge(done, on=["table", "month"], how="left")
            w = w[w["_closed"].isna()].drop(columns="_closed")
    elif takeover == "all":
        closed = closed_months or set()
        w = w[~w["month"].isin(closed)]
        m = m[m["month"].isin(closed)]
    else:
        raise ValueError(f"Unknown monthly_takeover: {takeover}")

    if keep_weeks:   # one row per week, so a date range can pick individual weeks
        w_agg = (w.groupby(DIMS + ["period"], dropna=False)["value"].sum().reset_index()
                   .assign(source="weekly"))
        w_agg["weeks"] = w_agg["period"]
        m_agg = (m.groupby(DIMS + ["period"], dropna=False)["value"].sum().reset_index()
                   .assign(source="monthly", weeks=""))
        return pd.concat([m_agg, w_agg], ignore_index=True).sort_values(DIMS).reset_index(drop=True)

    w_agg = (w.groupby(DIMS, dropna=False)
               .agg(value=("value", "sum"), weeks=("period", lambda s: ",".join(sorted(set(s), key=_wk_key))))
               .reset_index()
               .assign(source="weekly"))
    m_agg = (m.groupby(DIMS, dropna=False)["value"].sum().reset_index()
               .assign(source="monthly", weeks=""))
    out = pd.concat([m_agg, w_agg], ignore_index=True)
    return out.sort_values(DIMS).reset_index(drop=True)


def drop_gc7_from_pmtct_art(merged: pd.DataFrame, gc7_from: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Take the GC7 women out of PMTCT_ART (asked by the SPEED M&E lead, 2026-12-17). GC7 = pregnant women found
    by community organisations and started on ART at our sites. Sites enter them in PMTCT_ART (New on ART) but not
    among their positives (previously known or newly tested), so ART coverage passes 100%.
    Per facility, month and source: the GC7 count (weekly element PMTCT_ART_GC7), up to the number of "New on ART"
    women above the newly tested positives. A site that already leaves GC7 out has none above, and is not touched.
    Returns (merged, removed): removed has one row per facility and month."""
    cols = ["facility_key", "month", "source"]
    src = merged if gc7_from is None else gc7_from
    none = pd.DataFrame(columns=cols + ["facility", "gc7", "removed"])
    if not len(merged) or not len(src):
        return merged, none
    g = src[src["table"].isin(["PMTCT", "PMTCT_WK"]) & src["dataname"].astype(str).str.strip().eq("PMTCT_ART_GC7") & src["value"].gt(0)]
    if not len(g):
        return merged, none
    name, dis = merged["dataname"].astype(str).str.strip(), merged["disagg"].astype(str)
    here = merged["table"].eq("PMTCT") & merged["facility_key"].isin(set(g["facility_key"]))
    new_art = here & name.eq("PMTCT_ART") & dis.str.contains("new on art", case=False) & merged["value"].gt(0)
    new_pos = here & name.eq("PMTCT_STAT_NUM (Newly Tested)") & dis.str.contains("newly tested positive", case=False)
    art, pos = merged[new_art].groupby(cols)["value"].sum(), merged[new_pos].groupby(cols)["value"].sum()
    gc7 = g.groupby(["facility_key", "month"])["value"].sum()
    ages = g.assign(_a=g["disagg"].astype(str).str.strip().str.lower()).groupby(["facility_key", "month"])["_a"].agg(set)
    out, removed = merged.copy(), []
    for key, n_art in art.items():
        fk, mo, so = key
        take = min(gc7.get((fk, mo), 0), max(0, n_art - pos.get(key, 0)))
        if take <= 0:
            continue
        rows = out[new_art & out["facility_key"].eq(fk) & out["month"].eq(mo) & out["source"].eq(so)]
        a = rows["disagg"].astype(str).str.split(",").str[0].str.strip().str.lower().isin(ages[(fk, mo)])
        left = take
        for i in [*rows.index[a], *rows.index[~a]]:            # the women's own age bands first
            cut = min(left, out.at[i, "value"])
            out.at[i, "value"] -= cut
            left -= cut
            if left <= 0:
                break
        removed.append({"facility_key": fk, "month": mo, "source": so, "facility": rows["facility"].iloc[0],
                        "gc7": gc7[(fk, mo)], "removed": take - left})
    return out, pd.DataFrame(removed, columns=none.columns)


def replaced_weeks(weekly: pd.DataFrame, monthly: pd.DataFrame, merged: pd.DataFrame,
                   rule: str = "thursday", since: str | None = None) -> pd.DataFrame:
    """The weekly reports a monthly report replaced (facility x month x table), one row per week, with the
    period written 'T<week>' (e.g. T2026W41). They are never added to any total: the dashboard reads them only
    for week-by-week progress inside a month that has its monthly report. since: first month kept (YYYY-MM)."""
    if not len(weekly):
        return merged.iloc[0:0].copy()
    w = split_weekly_only(weekly, monthly).copy()
    w["month"] = w["period"].map(lambda p: week_to_month(p, rule))
    if since:
        w = w[w["month"] >= since]
    kept = merged.loc[merged["source"].eq("weekly"), ["table", "facility_key", "period"]].drop_duplicates().assign(_kept=True)
    w = w.merge(kept, on=["table", "facility_key", "period"], how="left")
    w = w[w["_kept"].isna()].drop(columns="_kept")
    out = w.groupby(DIMS + ["period"], dropna=False)["value"].sum().reset_index()
    # source stays "weekly": the DHIS2 indicator terms of the weekly instance pick their values by source
    return out.assign(period="T" + out["period"].astype(str), source="weekly", weeks=out["period"].astype(str))


def month_status(merged: pd.DataFrame, n_facilities: int, as_of: dt.date,
                 completeness: float = 0.90, close_day: int = 15) -> pd.DataFrame:
    """Per month: how many facilities are on monthly vs weekly data, and
    whether the month counts as closed (for display and for 'all' takeover)."""
    f = (merged.groupby(["month", "source"])["facility_key"].nunique()
               .unstack(fill_value=0)
               .reindex(columns=["monthly", "weekly"], fill_value=0)
               .reset_index())
    f["weeks"] = f["month"].map(
        merged[merged.source == "weekly"].groupby("month")["weeks"]
        .agg(lambda s: ",".join(sorted({w for x in s for w in x.split(",") if w}, key=_wk_key))))
    f["weeks"] = f["weeks"].fillna("")
    f["monthly_share"] = f["monthly"] / max(n_facilities, 1)

    def closed(row):
        y, mo = map(int, row["month"].split("-"))
        nxt = dt.date(y + (mo == 12), mo % 12 + 1, 1)
        past_cutoff = as_of >= nxt.replace(day=close_day)
        return bool(row["monthly_share"] >= completeness or (past_cutoff and row["monthly"] > 0))

    f["closed"] = f.apply(closed, axis=1)
    return f.rename(columns={"monthly": "facilities_monthly", "weekly": "facilities_weekly"})
