"""Premier League model command line.

  python -m epl fetch current        refresh the season in progress (the whole history on a first run)
  python -m epl fetch all            download every season from 2000-01
  python -m epl probe                record what the outside feeds carry (data/epl/probe.json)
"""
from __future__ import annotations

import argparse


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("seasons", nargs="+")
    sub.add_parser("probe")
    a = ap.parse_args()
    if a.cmd == "fetch":
        from . import fetch
        fetch.fetch(a.seasons)
    elif a.cmd == "probe":
        from . import probe
        probe.main()


if __name__ == "__main__":
    main()
