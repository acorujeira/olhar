import argparse
import signal
import json
import os
import sys

from .config import load
from .runner import ORDER, run


def _stop(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    signal.signal(signal.SIGTERM, _stop)
    ap = argparse.ArgumentParser(prog="olhar", description="Olhar: read a piece of land")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the analysis for a site")
    r.add_argument("site", help="path to site.yaml")
    r.add_argument("--stages", help="comma-separated stages (default: all)", default="")
    r.add_argument("--force", action="store_true", help="rerun stages even if up to date")
    s = sub.add_parser("status", help="show the last run status for a site")
    s.add_argument("site")
    sub.add_parser("stages", help="list stages")
    a = ap.parse_args(argv)

    if a.cmd == "stages":
        print("\n".join(ORDER))
        return
    cfg = load(a.site)
    if a.cmd == "status":
        p = os.path.join(cfg.out, "status.json")
        print(open(p).read() if os.path.exists(p) else "no run yet")
        return
    stages = [x.strip() for x in a.stages.split(",") if x.strip()] or None
    ok = run(cfg, stages=stages, force=a.force)
    sys.exit(0 if ok else 1)
