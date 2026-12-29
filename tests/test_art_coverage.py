"""ART coverage (IPI) leaves GC7 women out: TX_NEW unique less GC7, never below 0 (asked 2026-12-29).
The figure is computed in three places (dashboard, scorecard, TRM report); all must carry the rule."""
from pathlib import Path

import yaml

from kpi import trm_report

ROOT = Path(__file__).resolve().parents[1]


def test_indicator_uses_the_figure_without_gc7():
    reg = yaml.safe_load((ROOT / "config" / "indicators.yaml").read_text(encoding="utf-8"))
    ind = next(i for i in reg["ipi"] if i["code"] == "IPI_ART_COV")
    assert (ind["num"], ind["den"]) == ("art_cov_num", "hts_tst_pos")


def test_every_place_computes_it():
    for f in ("dashboard/template.html", "kpi/engine.py", "kpi/trm_report.py"):
        assert "art_cov_num" in (ROOT / f).read_text(encoding="utf-8"), f
    assert {"tx_new_unique", "pmtct_gc7"} <= trm_report.NEED
    assert "tx_new_unique" in trm_report.DATED
