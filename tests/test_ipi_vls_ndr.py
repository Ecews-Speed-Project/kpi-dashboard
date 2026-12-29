"""IPI VLS on ART comes from the NDR line list alone (asked 2026-12-29)."""
import datetime as dt

import pandas as pd
import yaml

from kpi.measures import ipi_vls_ndr, pbs_cube

PC = yaml.safe_load(open("config/settings.yaml", encoding="utf-8"))["columns"]["pbs_all"]
DAY = dt.date(2026, 12, 29)
ROWS = [  # status, print, age, VL, VL date, in the denominator, suppressed
    ("Active", "ENROLLED", 30, 20, "2026-06-01", 1, 1),
    ("Active", "ENROLLED", 30, 20, "2026-01-01", 1, 1),      # first day still valid on 31 Dec
    ("Active", "ENROLLED", 30, 20, "2025-12-31", 1, 0),      # expires before the quarter ends
    ("Active", "ENROLLED", 30, 1000, "2026-06-01", 1, 0),
    ("Active", "ENROLLED", 30, None, None, 1, 0),
    ("Active", "DUPLICATE", 30, 20, "2026-06-01", 0, 0),
    ("Active", None, 14, 20, "2026-06-01", 1, 1),            # under 15 counts whatever the print
    ("Active", None, 15, 20, "2026-06-01", 0, 0),
    ("Inactive", "ENROLLED", 30, 20, "2026-06-01", 0, 0),
]


def frame(text_serials=False):
    d = pd.DataFrame([r[:5] for r in ROWS], columns=[PC[k] for k in ("status28", "fp_status", "age", "vl_value", "vl_date")])
    if text_serials:           # saved copies hold Excel day numbers as text
        s = (pd.to_datetime(d[PC["vl_date"]]) - pd.Timestamp("1899-12-30")).dt.days.astype(float)
        d[PC["vl_date"]] = s.astype(str).where(s.notna(), None)
    return d.assign(**{PC["state"]: "Delta", PC["facility"]: "A", PC["sex"]: "F"})


def totals(x):
    return x.groupby("measure")["value"].sum()


def test_num_and_den():
    for txt in (False, True):
        t = totals(ipi_vls_ndr(frame(txt), PC, DAY))
        assert (t["ipi_vls_num"], t["ipi_vls_den"]) == (sum(r[6] for r in ROWS), sum(r[5] for r in ROWS))


def test_groups():
    t = totals(pbs_cube(frame(), PC, as_of=DAY))
    assert (t["ipi_vls_num"], t["ipi_vls_den"]) == (3, 6)
    assert t["ipi_grp_den"] == 8                              # everyone Active
    e = totals(pbs_cube(frame(), PC, cohort="enr", as_of=DAY))
    assert (e["ipi_grp_num~enr"], e["ipi_grp_den~enr"]) == (3, 6) and "ipi_vls_den~enr" not in e


def test_no_vl_columns():
    d = frame().drop(columns=[PC["vl_value"], PC["vl_date"]])
    assert not pbs_cube(d, PC, as_of=DAY)["measure"].str.startswith("ipi_").any()
