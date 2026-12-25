"""Records the machine, versions and commit a benchmark ran on."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Optional

import psutil


def run(*command: str) -> Optional[str]:
    try:
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor()


def operating_system() -> str:
    try:
        return f"{platform.freedesktop_os_release()['PRETTY_NAME']}, {platform.release()}"
    except OSError:
        return platform.platform()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    environment = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": run("git", "rev-parse", "HEAD"),
        "api_image": os.getenv("API_IMAGE", "built from this commit"),
        "uncommitted_changes": bool(run("git", "status", "--porcelain", "--untracked-files=no")),
        "cpu": cpu_model(),
        "cpu_cores": psutil.cpu_count(),
        "memory_gib": round(psutil.virtual_memory().total / 2**30, 1),
        "operating_system": operating_system(),
        "python": platform.python_version(),
        "locust": version("locust"),
        "docker": run("docker", "version", "--format", "{{.Server.Version}}"),
        "container_limits": "none",
        "redis": "redis:7-alpine, append-only file on, same host",
    }
    args.output.write_text(json.dumps(environment, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
