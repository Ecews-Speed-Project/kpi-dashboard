"""Quick verification refresh: pull the latest client_verification records from the CDR, recompute the
Verification page on the saved line lists, rebuild live/ and (with --publish) push live/ to GitHub
for eboard. The rest of the dashboard is left as it is. Started by the Verification page's
"Refresh and publish" button on the local server, or by hand:

    python scripts/refresh_verification.py [--publish]
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

import run_pipeline as rp  # noqa: E402
from dashboard.build import build, read_page_data  # noqa: E402
from etl.sources import pg_engine, read_pg_table  # noqa: E402
from kpi.engine import set_aliases  # noqa: E402
from kpi.verification import module_view  # noqa: E402


def main() -> int:
    rp.run_lock()                                       # never alongside a scheduled update
    rp.load_env()
    cfg = rp.settings()
    set_aliases(cfg.get("facility_aliases"))
    vc = cfg.get("verification") or {}
    print("Pulling verification records from the CDR...", flush=True)
    mod = read_pg_table(pg_engine(cfg["postgres"]), "public", vc.get("table", "client_verification"))
    print(f"  {len(mod)} records", flush=True)

    live = rp.folder(cfg, "live", "live")
    data = read_page_data((live / "index.html").read_text(encoding="utf-8"), live)
    master = pd.DataFrame(data["cube"]["dims"]["facility"], columns=["state", "lga", "facility"])

    src = ROOT / "data" / "history" / "sources"
    base_day = str(vc["base_linelist"])
    lls = sorted(f for f in src.glob("linelist_*.parquet") if f.stem.split("_")[1] > base_day)
    if not lls:
        print("No EMR line list saved after the base; run the full update first.")
        return 1
    print("Matching with the EMR line list and NDR file...", flush=True)
    ll = rp.legacy_linelist(pd.read_parquet(lls[-1]))
    ndrs = sorted(src.glob("ndr_*.parquet"))
    if ndrs:
        ll = rp.ndr_print_status(ll, pd.read_parquet(ndrs[-1]), cfg)
    snaps = [(dt.date.fromisoformat(f.stem.split("_")[1]), rp.legacy_linelist(pd.read_parquet(f))) for f in lls[:-1]]
    base = pd.read_parquet(src / f"linelist_{base_day}.parquet")
    old = data.get("verif") or {}
    fig, ids = module_view(mod, ll, cfg["columns"]["linelist"], master, dt.date.today(), base=base,
                           base_label=old.get("base_label", vc.get("base_label", "")), snaps=snaps,
                           start=str(vc.get("start") or ""), window=int(vc.get("visit_window_days", 7)))
    data["verif"], data["verif_ids"] = fig, ids
    print(f"  {len(fig['rows'])} clients verified (latest {fig.get('latest', '')}); line list {lls[-1].stem.split('_')[1]}", flush=True)

    print("Rebuilding the dashboard...", flush=True)
    build(data, live, split=True)
    print("  local dashboard updated", flush=True)

    if "--publish" in sys.argv:
        print("Publishing to eboard (GitHub live)...", flush=True)
        if not rp.publish_git(cfg, data):
            print("Publish failed: check the internet and try again.")
            return 1
    print("Done.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
