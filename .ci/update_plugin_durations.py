#!/usr/bin/env python3
"""Rebuild .ci/plugin_durations.json from CI timings.json artifacts.

Run this when CI shard balance drifts or after adding/speeding up plugin tests.

Example (using artifacts from a green CI run):
  gh run download <run-id> -p 'test-results-*' -D /tmp/timings
  python3 .ci/update_plugin_durations.py .ci/plugin_durations.json /tmp/timings/*/timings.json
"""

import argparse
import json
import os
import sys


def parse_timings(path: str) -> dict[str, float]:
    with open(path, "r") as f:
        raw = json.load(f)

    out: dict[str, float] = {}
    for plugin, phases in raw.items():
        if isinstance(phases, (int, float)):
            total = float(phases)
        elif isinstance(phases, dict):
            if "total" in phases and phases["total"] is not None:
                total = float(phases["total"])
            else:
                total = sum(
                    float(v)
                    for k, v in phases.items()
                    if k in ("env", "tests", "reckless") and v is not None
                )
        else:
            continue
        dur = round(total, 1)
        if plugin not in out or dur > out[plugin]:
            out[plugin] = dur
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Update .ci/plugin_durations.json from CI timings.json files."
    )
    parser.add_argument("output", help="Path to .ci/plugin_durations.json")
    parser.add_argument("reports", nargs="+", help="timings.json files")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Drop existing entries not present in the given reports",
    )
    args = parser.parse_args()

    durations: dict[str, float] = {}
    if not args.replace and os.path.exists(args.output):
        with open(args.output, "r") as f:
            durations = json.load(f)

    merged: dict[str, float] = {}
    for report in args.reports:
        parsed = parse_timings(report)
        for plugin, dur in parsed.items():
            if plugin not in merged or dur > merged[plugin]:
                merged[plugin] = dur

    durations.update(merged)

    with open(args.output, "w") as f:
        json.dump(dict(sorted(durations.items())), f, indent=2)
        f.write("\n")

    print(
        f"Updated {len(merged)} plugin timings -> {args.output} ({len(durations)} total)",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
