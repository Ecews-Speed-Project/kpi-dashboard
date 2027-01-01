"""IPI VLS on ART: a closed quarter keeps its closing NDR file."""
import datetime as dt

from kpi.engine import ipi_ndr_for

D = dt.date
NDR = [D(2026, 11, 27), D(2026, 12, 1), D(2026, 12, 29), D(2026, 12, 31), D(2027, 1, 4)]
LL = [D(2026, 10, 31), D(2026, 11, 28), D(2026, 12, 29), D(2027, 1, 4)]


def test_closed_quarter_takes_its_last_file():
    assert ipi_ndr_for(D(2026, 12, 29), NDR, LL, D(2027, 1, 4), 10) == D(2026, 12, 31)


def test_earlier_months_take_the_nearest_file():
    assert ipi_ndr_for(D(2026, 11, 28), NDR, LL, D(2027, 1, 4), 10) == D(2026, 11, 27)


def test_open_quarter_takes_the_nearest_file():
    assert ipi_ndr_for(D(2026, 12, 29), NDR, LL, D(2026, 12, 31), 10) == D(2026, 12, 29)


def test_no_file_near_or_in_the_quarter():
    assert ipi_ndr_for(D(2026, 10, 31), NDR, LL, D(2027, 1, 4), 10) is None
    assert ipi_ndr_for(D(2026, 12, 29), [D(2027, 1, 4)], LL, D(2027, 1, 4), 10) is None
