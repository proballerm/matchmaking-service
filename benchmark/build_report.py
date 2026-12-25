"""Fills the report tables and draws the charts from the files in benchmark/data.

Run with ``python -m benchmark.build_report``. A table is written between the
markers ``<!-- table:NAME -->`` and ``<!-- /table -->`` in each document.
"""

from __future__ import annotations

import csv
import json
import re
import statistics
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
CHARTS = ROOT / "benchmark" / "charts"
DOCUMENTS = (
    ROOT / "README.md",
    ROOT / "benchmark" / "REPORT.md",
    ROOT / "benchmark" / "ALGORITHM_COMPARISON.md",
)

USER_COUNTS = (50, 100, 200, 500, 1000)
WORKER_COUNTS = (1, 2, 4)
SCENARIO_NAMES = {
    "crowded": "Burst of new players",
    "unmatchable": "Nobody within reach",
    "overdue": "Everyone past 20 s",
}
POPULATION_NAMES = {
    "uniform": "Uniform",
    "concentrated": "Concentrated",
    "skilled_minority": "Skilled minority",
    "spikes": "Arrival spikes",
    "low_population": "Low population",
}
POLICY_NAMES = {"fixed": "Fixed", "adaptive": "Adaptive", "time_expansion": "Time-based"}

INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"

Summary = Dict[str, Any]


def load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def runs(folder: str, workers: int, users: int) -> List[Summary]:
    paths = sorted((DATA / folder).glob(f"w{workers}-u{users}-r*_summary.json"))
    if not paths:
        raise SystemExit(f"no results for {workers} workers and {users} users in {folder}")
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def pick(summary: Summary, path: str) -> float:
    value: Any = summary
    for key in path.split("."):
        value = value[key]
    return value


def median(group: List[Summary], path: str) -> float:
    return statistics.median(pick(run, path) for run in group)


def spread(group: List[Summary], path: str, form: str = "{:,.0f}") -> str:
    """Median of the repeats with the lowest and highest run."""
    values = [pick(run, path) for run in group]
    low, middle, high = (
        form.format(value) for value in (min(values), statistics.median(values), max(values))
    )
    return middle if low == high else f"{middle} ({low}–{high})"


def total(group: List[Summary], path: str) -> str:
    return f"{sum(pick(run, path) for run in group):,}"


def markdown(header: Sequence[str], rows: Sequence[Sequence[str]], text_columns: int = 1) -> str:
    alignment = "|---" * text_columns + "|---:" * (len(header) - text_columns) + "|"
    lines = ["| " + " | ".join(header) + " |", alignment]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def environment_table() -> str:
    env = load("matrix/environment.json")
    return markdown(
        ["Item", "Value"],
        [
            ["CPU", f"{env['cpu']}, {env['cpu_cores']} cores"],
            ["Memory", f"{env['memory_gib']} GiB"],
            ["Operating system", env["operating_system"]],
            ["Docker", f"{env['docker']}, no container CPU or memory limits"],
            ["Redis", env["redis"]],
            ["Commit", f"`{env['commit'][:7]}`"],
            ["Date (UTC)", env["started_at_utc"][:10]],
        ],
        text_columns=2,
    )


def load_table() -> str:
    rows = []
    for users in USER_COUNTS:
        group = runs("matrix", 1, users)
        rows.append([
            f"{users:,}",
            f"{median(group, 'results.peak_users'):,.0f}",
            spread(group, "results.requests_per_second"),
            spread(group, "results.p95_response_ms"),
            spread(group, "lifecycle.queue_wait_s.p95", "{:.2f}"),
            spread(group, "lifecycle.matches_per_second", "{:.1f}"),
            f"{sum(pick(r, 'results.failures') for r in group) / sum(pick(r, 'results.requests') for r in group):.2%}",
        ])
    return markdown(
        ["Simulated users", "Peak reached", "Requests/s", "API p95 (ms)",
         "Match wait p95 (s)", "Matches/s", "HTTP errors"],
        rows,
    )


def matchmaking_table() -> str:
    rows = []
    for users in USER_COUNTS:
        group = runs("matrix", 1, users)
        rows.append([
            f"{users:,}",
            f"{median(group, 'lifecycle.queue_wait_s.average'):.2f}",
            f"{median(group, 'lifecycle.queue_wait_s.p99'):.2f}",
            f"{median(group, 'lifecycle.server_wait_s.p95'):.2f}",
            f"{median(group, 'lifecycle.discovery_delay_s.p95'):.2f}",
            f"{median(group, 'lifecycle.average_rating_difference'):.1f}",
            f"{median(group, 'lifecycle.forced_match_rate'):.2%}",
            f"{min(pick(r, 'lifecycle.completion_rate') for r in group):.2%}",
            total(group, "lifecycle.players_timed_out"),
            total(group, "lifecycle.duplicate_assignments"),
        ])
    return markdown(
        ["Users", "Wait avg (s)", "Wait p99 (s)", "Queued p95 (s)", "Discovery p95 (s)",
         "Rating gap", "Forced", "Completion", "Timeouts", "Duplicates"],
        rows,
    )


def workers_table() -> str:
    groups = [runs("matrix", workers, 500) for workers in WORKER_COUNTS]
    metrics: List[tuple[str, Callable[[List[Summary]], str]]] = [
        ("Requests/s", lambda g: spread(g, "results.requests_per_second")),
        ("Matches/s", lambda g: spread(g, "lifecycle.matches_per_second", "{:.1f}")),
        ("API p95 (ms)", lambda g: spread(g, "results.p95_response_ms")),
        ("Match wait p95 (s)", lambda g: spread(g, "lifecycle.queue_wait_s.p95", "{:.2f}")),
        ("API CPU (% of one core)", lambda g: spread(g, "resources.api.average_cpu_percent")),
        ("Redis CPU (% of one core)", lambda g: spread(g, "resources.redis.average_cpu_percent")),
        ("Locust CPU (% of one core)", lambda g: spread(g, "resources.locust.average_cpu_percent")),
        ("Host CPU (% of 400)", lambda g: spread(g, "resources.host.average_cpu_percent")),
        ("API memory, peak (MiB)", lambda g: spread(g, "resources.api.peak_memory_mib")),
        ("Failed claims per match", lambda g: f"{statistics.median(pick(r, 'audit.failed_claims') / pick(r, 'audit.matches') for r in g):.2f}"),
        ("Matches created, all runs", lambda g: total(g, "audit.matches")),
        ("Duplicate assignments", lambda g: total(g, "lifecycle.duplicate_assignments")),
        ("Players unaccounted for", lambda g: total(g, "audit.unaccounted_players")),
    ]
    header = ["Metric", *(f"{workers} worker{'s' * (workers > 1)}" for workers in WORKER_COUNTS)]
    return markdown(header, [[name, *map(read, groups)] for name, read in metrics])


def baseline_table() -> str:
    before, after = runs("baseline", 1, 200), runs("matrix", 1, 200)
    metrics = [
        ("Requests/s", "results.requests_per_second", "{:,.0f}"),
        ("API p95 (ms)", "results.p95_response_ms", "{:,.0f}"),
        ("Matches/s", "lifecycle.matches_per_second", "{:.1f}"),
        ("Match wait p95 (s)", "lifecycle.queue_wait_s.p95", "{:.2f}"),
        ("Average rating gap", "lifecycle.average_rating_difference", "{:.1f}"),
    ]
    return markdown(
        ["200 users, 1 worker", "Before (`d79b2a9`)", "After"],
        [[name, spread(before, path, form), spread(after, path, form)] for name, path, form in metrics],
    )


def memory_table() -> str:
    rows = []
    for label, folder in (("Before (`d79b2a9`)", "memory-before"), ("After", "memory-after")):
        (run,) = runs(folder, 1, 200)
        samples = memory_samples(folder)
        rows.append([
            label,
            f"{pick(run, 'audit.matches'):,}",
            f"{samples[0][1]:.0f}",
            f"{samples[-1][1]:.0f}",
            f"{samples[-1][1] - samples[0][1]:+.0f}",
        ])
    return markdown(
        ["Version", "Matches", "After 1 min (MiB)", "At the end (MiB)", "Growth (MiB)"], rows
    )


def memory_samples(folder: str) -> List[tuple[float, float]]:
    """API memory over time, without the first minute of start-up."""
    path = DATA / folder / "w1-u200-r1_resources.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        return [
            (float(row["elapsed_s"]) / 60, float(row["memory_mib"]))
            for row in csv.DictReader(handle)
            if row["name"] == "api" and float(row["elapsed_s"]) >= 60
        ]


def algorithm_table() -> str:
    results = {(r["scenario"], r["players"], r["algorithm"]): r for r in load("algorithm.json")}
    rows = []
    for (scenario, players, algorithm), original in results.items():
        if algorithm != "original":
            continue
        indexed = results[scenario, players, "indexed"]
        gap = indexed["average_rating_difference"]
        rows.append([
            SCENARIO_NAMES[scenario],
            f"{players:,}",
            f"{original['median_ms']:,.2f}",
            f"{indexed['median_ms']:,.2f}",
            f"{original['median_ms'] / indexed['median_ms']:.1f}×",
            f"{original['comparisons']:,}",
            f"{indexed['comparisons']:,}",
            f"{original['peak_memory_kib']:,.0f}",
            f"{indexed['peak_memory_kib']:,.0f}",
            f"{indexed['matches']:,}",
            "–" if gap is None else f"{gap:.1f}",
        ])
    return markdown(
        ["Queue", "Players", "Original (ms)", "Indexed (ms)", "Speed-up", "Original comparisons",
         "Indexed comparisons", "Original peak (KiB)", "Indexed peak (KiB)", "Matches", "Rating gap"],
        rows,
    )


def redis_cycle_table() -> str:
    rows = []
    for old, new in zip(load("redis_cycle_d79b2a9.json"), load("redis_cycle.json")):
        rows.append([
            SCENARIO_NAMES[new["scenario"]],
            f"{new['players']:,}",
            f"{old['median_ms']:,.0f}",
            f"{new['median_ms']:,.0f}",
            f"{old['median_ms'] / new['median_ms']:.1f}×",
        ])
    return markdown(["Queue", "Players", "Before (ms)", "After (ms)", "Speed-up"], rows)


def policy_table() -> str:
    return markdown(
        ["Population", "Policy", "Avg wait (s)", "P95 wait (s)", "Avg rating gap",
         "P95 rating gap", "Forced matches"],
        [
            [
                POPULATION_NAMES[row["population"]],
                POLICY_NAMES[row["policy"]],
                f"{row['average_wait_s']:.2f} ± {row['average_wait_ci95']:.2f}",
                f"{row['p95_wait_s']:.1f}",
                f"{row['average_rating_gap']:.1f} ± {row['average_rating_gap_ci95']:.1f}",
                f"{row['p95_rating_gap']:.0f}",
                f"{row['forced_match_rate']:.1%}",
            ]
            for row in load("policies.json")
        ],
        text_columns=2,
    )


TABLES = {
    "environment": environment_table,
    "load": load_table,
    "matchmaking": matchmaking_table,
    "workers": workers_table,
    "baseline": baseline_table,
    "memory": memory_table,
    "algorithm": algorithm_table,
    "redis-cycle": redis_cycle_table,
    "policies": policy_table,
}


def fill_tables(text: str) -> str:
    return re.sub(
        r"(<!-- table:([\w-]+) -->\n).*?(<!-- /table -->)",
        lambda found: f"{found[1]}{TABLES[found[2]]()}\n{found[3]}",
        text,
        flags=re.DOTALL,
    )


def style(axis: Any, title: str, x_label: str = "") -> None:
    axis.set_title(title, loc="left", fontsize=11, color=INK, pad=10)
    axis.set_xlabel(x_label, color=MUTED, fontsize=9)
    axis.tick_params(colors=MUTED, labelsize=9, length=0)
    axis.grid(axis="y", color=GRID, linewidth=1)
    axis.set_axisbelow(True)
    axis.spines[["top", "right", "left"]].set_visible(False)
    axis.spines["bottom"].set_color(GRID)


def line(axis: Any, xs: Sequence[float], ys: Sequence[float], color: str, label: str) -> None:
    axis.plot(xs, ys, color=color, label=label, linewidth=2, marker="o", markersize=8,
              markeredgecolor="white", markeredgewidth=2, solid_capstyle="round")


def save(figure: Any, name: str) -> None:
    CHARTS.mkdir(parents=True, exist_ok=True)
    figure.savefig(CHARTS / name, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(figure)


def plain_ticks(axis: Any, ticks: Sequence[int]) -> None:
    axis.set_xscale("log")
    axis.set_xticks(ticks, [f"{tick:,}" for tick in ticks])
    axis.minorticks_off()


def draw_load() -> None:
    panels = [
        ("Requests per second", "results.requests_per_second"),
        ("API p95 latency (ms)", "results.p95_response_ms"),
        ("Match wait p95 (s)", "lifecycle.queue_wait_s.p95"),
    ]
    figure, axes = plt.subplots(1, 3, figsize=(11, 3.2))
    for axis, (title, path) in zip(axes, panels):
        values = [median(runs("matrix", 1, users), path) for users in USER_COUNTS]
        line(axis, USER_COUNTS, values, BLUE, title)
        plain_ticks(axis, USER_COUNTS)
        axis.set_ylim(bottom=0)
        style(axis, title, "Simulated users")
    figure.tight_layout(w_pad=3)
    save(figure, "load.png")


def draw_algorithm() -> None:
    results = load("algorithm.json")
    figure, axes = plt.subplots(1, 3, figsize=(11, 3.4), sharey=True)
    for axis, (scenario, name) in zip(axes, SCENARIO_NAMES.items()):
        for algorithm, color, label in (("original", ORANGE, "Original"), ("indexed", BLUE, "Rating-indexed")):
            rows = [r for r in results if (r["scenario"], r["algorithm"]) == (scenario, algorithm)]
            line(axis, [r["players"] for r in rows], [r["median_ms"] for r in rows], color, label)
        plain_ticks(axis, [100, 1000, 10000])
        axis.set_yscale("log")
        axis.set_yticks([0.1, 1, 10, 100, 1000, 10000], ["0.1", "1", "10", "100", "1,000", "10,000"])
        axis.minorticks_off()
        style(axis, name, "Players in the queue")
    axes[0].set_ylabel("Cycle time (ms, log scale)", color=MUTED, fontsize=9)
    figure.tight_layout(w_pad=2)
    figure.legend(*axes[0].get_legend_handles_labels(), loc="upper left", ncols=2,
                  frameon=False, fontsize=9, labelcolor=INK, bbox_to_anchor=(0.04, 1.08))
    save(figure, "algorithm.png")


def draw_policies() -> None:
    results = {(r["population"], r["policy"]): r for r in load("policies.json")}
    figure, axes = plt.subplots(1, 2, figsize=(11, 4))
    colors = dict(zip(POLICY_NAMES, (BLUE, ORANGE, AQUA)))
    for axis, title, field in (
        (axes[0], "Average wait (s)", "average_wait_s"),
        (axes[1], "Average rating gap", "average_rating_gap"),
    ):
        for offset, (policy, name) in enumerate(POLICY_NAMES.items()):
            places = [index + (offset - 1) * 0.26 for index in range(len(POPULATION_NAMES))]
            values = [results[population, policy][field] for population in POPULATION_NAMES]
            axis.bar(places, values, width=0.23, color=colors[policy], label=name)
        axis.set_xticks(range(len(POPULATION_NAMES)),
                        [name.replace(" ", "\n") for name in POPULATION_NAMES.values()])
        style(axis, title)
    figure.tight_layout(w_pad=3)
    figure.legend(*axes[0].get_legend_handles_labels(), loc="upper left", ncols=3,
                  frameon=False, fontsize=9, labelcolor=INK, bbox_to_anchor=(0.02, 1.07))
    save(figure, "policies.png")


def draw_memory() -> None:
    figure, axis = plt.subplots(figsize=(7, 3.2))
    for folder, color, label in (
        ("memory-before", ORANGE, "Before"),
        ("memory-after", BLUE, "After"),
    ):
        minutes, memory = zip(*memory_samples(folder))
        axis.plot(minutes, memory, color=color, linewidth=2, label=label)
        axis.annotate(label, (minutes[-1], memory[-1]), xytext=(6, 0),
                      textcoords="offset points", va="center", fontsize=9, color=INK)
    axis.set_ylim(bottom=0)
    style(axis, "API memory at 200 users (MiB)", "Minutes")
    save(figure, "memory.png")


def main() -> None:
    for draw in (draw_load, draw_algorithm, draw_policies, draw_memory):
        draw()
    for path in DOCUMENTS:
        path.write_text(fill_tables(path.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
