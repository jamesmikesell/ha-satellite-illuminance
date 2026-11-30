"""Collect and analyze NOAA twilight irradiance and GOES cloud data."""

import argparse
from datetime import date
from pathlib import Path

from .ground import collect_ground
from .satellite import collect_satellite


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("ground", "satellite", "analyze", "all"))
    parser.add_argument(
        "--start", type=date.fromisoformat, help="First local-standard date"
    )
    parser.add_argument(
        "--end", type=date.fromisoformat, help="Last local-standard date"
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--cadence", type=int, choices=(5, 10, 15, 20, 30, 60), default=15
    )
    parser.add_argument("--radius", type=float, default=10)
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    if args.stage in ("ground", "all") and (
        args.start is None or args.end is None or args.start > args.end
    ):
        parser.error("Provide an ordered --start and --end for collection.")
    if not (2 <= args.radius <= 50 and 1 <= args.workers <= 32):
        parser.error("Use a radius of 2–50 km and 1–32 workers.")
    args.output.mkdir(parents=True, exist_ok=True)
    ground, matched = (args.output / name for name in ("ground.csv", "matched.csv"))
    if args.stage in ("ground", "all"):
        collect_ground(args.start, args.end, args.cadence, ground)
    if args.stage in ("satellite", "all"):
        collect_satellite(ground, matched, args.radius, args.workers)
    if args.stage in ("analyze", "all"):
        from .model import analyze

        analyze(matched, args.output)


if __name__ == "__main__":
    main()
