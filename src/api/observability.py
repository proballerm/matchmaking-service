from __future__ import annotations

import os
import time
from typing import Callable

from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.multiprocess import MultiProcessCollector
from redis.exceptions import RedisError
from starlette.responses import Response


class MatchmakingCollector:
    """Collect shared matchmaking state at scrape time."""

    def __init__(self, metrics_fn: Callable[[], dict[str, float]]) -> None:
        self.metrics_fn = metrics_fn

    def collect(self):
        storage_up = GaugeMetricFamily(
            "matchmaking_storage_up", "1 when shared matchmaking state can be read"
        )
        try:
            metrics = self.metrics_fn()
        except RedisError:
            storage_up.add_metric([], 0.0)
            yield storage_up
            return
        storage_up.add_metric([], 1.0)
        yield storage_up

        definitions = {
            "queue_depth": "Players currently waiting in the matchmaking queue",
            "total_enqueues": "Players successfully added to the queue",
            "total_matches": "Matches successfully created",
            "sla_forced_matches": "Matches forced by the wait-time escalation policy",
            "sla_forced_percentage": "Percentage of matches forced by the escalation policy",
            "current_threshold": "Current allowed rating difference",
            "overdue_waiting": "Players still queued beyond the escalation limit",
            "failed_claims": "Claims lost because a player had already left the queue",
            "late_no_opponent": "Players matched late because nobody else was queued",
            "late_processing": "Players matched late although an opponent was queued",
        }
        for key, description in definitions.items():
            gauge = GaugeMetricFamily(f"matchmaking_{key}", description)
            gauge.add_metric([], float(metrics.get(key, 0.0)))
            yield gauge


def install_observability(
    app: FastAPI, metrics_fn: Callable[[], dict[str, float]]
) -> Callable[[float], None]:
    """Add HTTP metrics and ``/prometheus``. Returns the tick duration observer.

    With several Uvicorn workers a scrape reaches only one of them. Setting
    ``PROMETHEUS_MULTIPROC_DIR`` makes the workers share their samples through
    files in that directory, and any worker then reports the sum.
    """
    registry = CollectorRegistry()
    shared_state = MatchmakingCollector(metrics_fn)

    request_count = Counter(
        "matchmaking_http_requests_total",
        "HTTP requests handled by the API process",
        ["method", "route", "status"],
        registry=registry,
    )
    request_duration = Histogram(
        "matchmaking_http_request_duration_seconds",
        "HTTP request duration in seconds",
        ["method", "route"],
        buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
        registry=registry,
    )

    tick_duration = Histogram(
        "matchmaking_tick_duration_seconds",
        "Duration of one matchmaking cycle",
        buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
        registry=registry,
    )

    @app.middleware("http")
    async def observe_request(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)
        request_count.labels(
            method=request.method,
            route=route_path,
            status=str(response.status_code),
        ).inc()
        request_duration.labels(method=request.method, route=route_path).observe(
            time.perf_counter() - started
        )
        return response

    @app.get("/prometheus", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
            process_metrics = CollectorRegistry()
            MultiProcessCollector(process_metrics)
        else:
            process_metrics = registry
        shared_metrics = CollectorRegistry()
        shared_metrics.register(shared_state)
        return Response(
            generate_latest(process_metrics) + generate_latest(shared_metrics),
            media_type=CONTENT_TYPE_LATEST,
        )

    return tick_duration.observe
