"""Samples CPU and memory of the service containers, Locust and the host.

Runs until it receives SIGTERM or SIGINT. CPU is in percent of one core.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import signal
import subprocess
import time
from pathlib import Path

import psutil

UNITS = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}


def to_mib(text: str) -> float:
    value, unit = re.match(r"([\d.]+)\s*(\w+)", text).groups()
    return float(value) * UNITS[unit] / 2**20


def container_rows(containers: dict[str, str]):
    output = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "json", *containers],
        capture_output=True,
        text=True,
    ).stdout
    for line in output.splitlines():
        stats = json.loads(line)
        service = containers.get(stats["ID"]) or containers.get(stats["Container"])
        yield service, float(stats["CPUPerc"].rstrip("%")), to_mib(stats["MemUsage"])


def compose_containers() -> dict[str, str]:
    output = subprocess.run(
        ["docker", "compose", "ps", "--format", "json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {row["ID"]: row["Service"] for row in map(json.loads, output.splitlines())}


def find_locust() -> list[psutil.Process]:
    found = []
    for process in psutil.process_iter(["cmdline"]):
        if any(part.endswith("/locust") for part in process.info["cmdline"] or []):
            found.append(process)
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args()

    stopping = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.append(True))

    containers = compose_containers()
    locust: list[psutil.Process] = []
    started = time.perf_counter()
    psutil.cpu_percent()

    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["elapsed_s", "name", "cpu_percent", "memory_mib"])
        while not stopping:
            cycle = time.perf_counter()
            rows = list(container_rows(containers))
            if locust:
                try:
                    rows.append((
                        "locust",
                        sum(process.cpu_percent() for process in locust),
                        sum(process.memory_info().rss for process in locust) / 2**20,
                    ))
                except psutil.NoSuchProcess:
                    break
            else:
                locust = find_locust()
                for process in locust:
                    process.cpu_percent()
            rows.append((
                "host",
                psutil.cpu_percent() * psutil.cpu_count(),
                psutil.virtual_memory().used / 2**20,
            ))
            for name, cpu, memory in rows:
                writer.writerow([round(cycle - started, 1), name, round(cpu, 1), round(memory, 1)])
            handle.flush()
            time.sleep(max(0.0, args.interval - (time.perf_counter() - cycle)))


if __name__ == "__main__":
    main()
