from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def as_float(row: Dict[str, str], key: str) -> float:
    value = row.get(key, "")
    return float(value) if value not in (None, "") else 0.0


def load_aggregate(stats_path: Path) -> Dict[str, str]:
    with stats_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    for row in rows:
        if row.get("Name") == "Aggregated":
            return row

    raise ValueError(f"Aggregated row not found in {stats_path}")


def peak_users(stats_path: Path) -> Optional[int]:
    """Read the highest user count Locust reached, when it wrote a history."""
    history = stats_path.with_name(f"{stats_path.stem}_history.csv")
    if not history.exists():
        return None
    with history.open(newline="", encoding="utf-8") as handle:
        return max((int(row["User Count"]) for row in csv.DictReader(handle)), default=None)


def summarize_resources(path: Path) -> Dict[str, Dict[str, float]]:
    samples: Dict[str, List[Tuple[float, float]]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            samples.setdefault(row["name"], []).append(
                (float(row["cpu_percent"]), float(row["memory_mib"]))
            )

    return {
        name: {
            "average_cpu_percent": sum(cpu for cpu, _ in rows) / len(rows),
            "peak_cpu_percent": max(cpu for cpu, _ in rows),
            "first_memory_mib": rows[0][1],
            "last_memory_mib": rows[-1][1],
            "peak_memory_mib": max(memory for _, memory in rows),
        }
        for name, rows in samples.items()
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize Locust CSV output")
    parser.add_argument("--stats", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--users", required=True, type=int)
    parser.add_argument("--spawn-rate", required=True, type=float)
    parser.add_argument("--run-time", required=True)
    parser.add_argument("--resources", type=Path, help="CSV from sample_resources.py")
    parser.add_argument(
        "--embed",
        action="append",
        default=[],
        metavar="NAME=FILE",
        help="copy a JSON result file into the summary under NAME",
    )
    args = parser.parse_args()

    row = load_aggregate(args.stats)
    requests = int(as_float(row, "Request Count"))
    failures = int(as_float(row, "Failure Count"))
    failure_rate = failures / requests if requests else 0.0

    summary: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "scenario": {
            "users": args.users,
            "spawn_rate_users_per_second": args.spawn_rate,
            "run_time": args.run_time,
        },
        "results": {
            "peak_users": peak_users(args.stats),
            "requests": requests,
            "failures": failures,
            "failure_rate": failure_rate,
            "requests_per_second": as_float(row, "Requests/s"),
            "median_response_ms": as_float(row, "Median Response Time"),
            "average_response_ms": as_float(row, "Average Response Time"),
            "min_response_ms": as_float(row, "Min Response Time"),
            "max_response_ms": as_float(row, "Max Response Time"),
            "p95_response_ms": as_float(row, "95%"),
            "p99_response_ms": as_float(row, "99%"),
        },
    }

    if args.resources:
        summary["resources"] = summarize_resources(args.resources)
    for item in args.embed:
        name, path = item.split("=", 1)
        summary[name] = json.loads(Path(path).read_text(encoding="utf-8"))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
