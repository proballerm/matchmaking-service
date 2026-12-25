import csv
import json
import subprocess
import sys
from pathlib import Path


def test_benchmark_summary_extracts_aggregate_metrics(tmp_path: Path):
    stats = tmp_path / "run_stats.csv"
    output = tmp_path / "summary.json"

    fieldnames = [
        "Type",
        "Name",
        "Request Count",
        "Failure Count",
        "Median Response Time",
        "Average Response Time",
        "Min Response Time",
        "Max Response Time",
        "Requests/s",
        "95%",
        "99%",
    ]
    with stats.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow(
            {
                "Type": "",
                "Name": "Aggregated",
                "Request Count": "1000",
                "Failure Count": "5",
                "Median Response Time": "12",
                "Average Response Time": "18.5",
                "Min Response Time": "2",
                "Max Response Time": "240",
                "Requests/s": "155.25",
                "95%": "45",
                "99%": "90",
            }
        )

    subprocess.run(
        [
            sys.executable,
            "loadtest/summarize_results.py",
            "--stats",
            str(stats),
            "--output",
            str(output),
            "--users",
            "200",
            "--spawn-rate",
            "20",
            "--run-time",
            "2m",
        ],
        check=True,
    )

    summary = json.loads(output.read_text(encoding="utf-8"))
    assert summary["scenario"]["users"] == 200
    assert summary["results"]["requests_per_second"] == 155.25
    assert summary["results"]["p95_response_ms"] == 45.0
    assert summary["results"]["failure_rate"] == 0.005


def summarize(tmp_path: Path, *extra: str) -> dict:
    stats = tmp_path / "run_stats.csv"
    stats.write_text(
        "Type,Name,Request Count,Failure Count,Requests/s,95%,99%\n"
        ",Aggregated,1000,0,100,45,90\n"
    )
    output = tmp_path / "summary.json"
    subprocess.run(
        [
            sys.executable, "loadtest/summarize_results.py",
            "--stats", str(stats), "--output", str(output),
            "--users", "200", "--spawn-rate", "20", "--run-time", "2m", *extra,
        ],
        check=True,
    )
    return json.loads(output.read_text())


def test_summary_reports_the_peak_user_count_actually_reached(tmp_path: Path):
    (tmp_path / "run_stats_history.csv").write_text(
        "Timestamp,User Count,Name\n1,50,Aggregated\n2,180,Aggregated\n3,120,Aggregated\n"
    )

    assert summarize(tmp_path)["results"]["peak_users"] == 180


def test_summary_reports_resources_per_container(tmp_path: Path):
    resources = tmp_path / "resources.csv"
    resources.write_text(
        "elapsed_s,name,cpu_percent,memory_mib\n"
        "0,api,50,60\n2,api,100,70\n4,api,90,65\n0,redis,10,5\n"
    )

    summary = summarize(tmp_path, "--resources", str(resources))

    assert summary["resources"]["api"] == {
        "average_cpu_percent": 80.0,
        "peak_cpu_percent": 100.0,
        "first_memory_mib": 60.0,
        "last_memory_mib": 65.0,
        "peak_memory_mib": 70.0,
    }


def test_summary_embeds_other_json_results(tmp_path: Path):
    lifecycle = tmp_path / "lifecycle.json"
    lifecycle.write_text('{"matches": 12}')

    summary = summarize(tmp_path, "--embed", f"lifecycle={lifecycle}")

    assert summary["lifecycle"] == {"matches": 12}
