"""GC7 women are taken out of PMTCT_ART only where the site put them there."""
import pandas as pd

from etl.period_merge import drop_gc7_from_pmtct_art

C = ["table", "month", "facility_key", "state", "lga", "facility", "dataname", "disagg", "value", "source", "period"]


def row(fk, name, disagg, value, source="monthly", table="PMTCT", period="202611"):
    return [table, "2026-11", fk, "S", "L", fk.upper(), name, disagg, value, source, period]


def gc7(fk, age, value):
    return row(fk, "PMTCT_ART_GC7", age, value, "weekly", "PMTCT_WK", "2026W46")


def frame(*rows):
    return pd.DataFrame(rows, columns=C)


def art(df, fk):
    return df[df.dataname.eq("PMTCT_ART") & df.facility_key.eq(fk)].value.sum()


def test_gc7_counted_as_new_on_art_is_removed_from_its_own_age_first():
    df = frame(row("a", "PMTCT_ART", "20-24 years, New on ART", 1.0), row("a", "PMTCT_ART", "25-29 years, New on ART", 2.0),
               row("a", "PMTCT_ART", "30-34 years, Already on ART", 5.0), row("a", "PMTCT_STAT_NUM_Prev known", "30-34 years", 5.0), gc7("a", "25-29 years", 2.0))
    out, rem = drop_gc7_from_pmtct_art(df)
    assert art(out, "a") == 6 and rem.removed.sum() == 2
    assert out[out.disagg.eq("20-24 years, New on ART")].value.sum() == 1      # other ages untouched
    assert out[out.dataname.eq("PMTCT_ART_GC7")].value.sum() == 2              # GC7 itself still shown
    assert df.value.sum() == 15                                                # input not changed


def test_site_that_already_leaves_gc7_out_is_not_touched():
    df = frame(row("b", "PMTCT_ART", "25-29 years, New on ART", 2.0),
               row("b", "PMTCT_STAT_NUM (Newly Tested)", "25-29 years, Newly Tested Positive", 2.0), gc7("b", "25-29 years", 1.0))
    out, rem = drop_gc7_from_pmtct_art(df)
    assert art(out, "b") == 2 and not len(rem)


def test_partly_included_and_no_gc7():
    df = frame(row("c", "PMTCT_ART", "25-29 years, New on ART", 3.0),
               row("c", "PMTCT_STAT_NUM (Newly Tested)", "25-29 years, Newly Tested Positive", 2.0), gc7("c", "40-44 years", 4.0),
               row("d", "PMTCT_ART", "25-29 years, New on ART", 3.0))
    out, _ = drop_gc7_from_pmtct_art(df)
    assert art(out, "c") == 2 and art(out, "d") == 3
    same, rem = drop_gc7_from_pmtct_art(df[df.dataname.ne("PMTCT_ART_GC7")])
    assert art(same, "c") == 3 and not len(rem)
