import asyncio
import logging
import os
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from redis.exceptions import RedisError

from api.observability import install_observability
from core.engine import MatchmakingEngine
from core.match_store import RedisMatchStore
from core.matcher import Matchmaker
from core.redis_queue import RedisMatchmakingQueue
from core.state_store import RedisStateStore

logger = logging.getLogger(__name__)
app = FastAPI(title="Matchmaking Service")


def build_engine() -> MatchmakingEngine:
    matchmaker = Matchmaker(
        policy=os.getenv("MATCHMAKING_POLICY", "adaptive"),
        max_failed_claims=int(os.getenv("MAX_FAILED_CLAIMS_PER_TICK", "25")),
    )
    legacy_history = int(os.getenv("LEGACY_MATCH_HISTORY", "0"))

    redis_url = os.getenv("REDIS_URL")
    if not redis_url:
        return MatchmakingEngine(matchmaker=matchmaker, legacy_history=legacy_history)

    namespace = os.getenv("REDIS_NAMESPACE", "matchmaking")
    queue = RedisMatchmakingQueue.from_url(redis_url, namespace=namespace)
    match_store = RedisMatchStore(queue.client, namespace=namespace)
    state_store = RedisStateStore(queue.client, namespace=namespace)
    return MatchmakingEngine(
        matchmaker=matchmaker,
        queue=queue,
        match_store=match_store,
        state_store=state_store,
        legacy_history=legacy_history,
    )


engine = build_engine()
observe_tick = install_observability(app, lambda: engine.get_metrics())

TICK_INTERVAL_SECONDS = float(os.getenv("TICK_INTERVAL_SECONDS", "1.0"))
ENABLE_BACKGROUND_TICK = os.getenv("ENABLE_BACKGROUND_TICK", "1") == "1"

lock = asyncio.Lock()
stop_event = asyncio.Event()
bg_task: asyncio.Task | None = None


class EnqueueRequest(BaseModel):
    player_id: str = Field(..., min_length=1)
    rating: float = Field(..., ge=0)
    timestamp_utc: Optional[str] = None


class DequeueRequest(BaseModel):
    player_id: str = Field(..., min_length=1)


class TickRequest(BaseModel):
    timestamp_utc: Optional[str] = None


class AcknowledgeMatchRequest(BaseModel):
    match_id: str = Field(..., min_length=1)


def parse_time(ts: Optional[str]) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)

    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def tick_loop() -> None:
    while not stop_event.is_set():
        try:
            async with lock:
                started = time.perf_counter()
                engine.run_matchmaking_once(utcnow())
                observe_tick(time.perf_counter() - started)
        except Exception as exc:
            logger.error("matchmaking tick failed, retrying: %s", exc)
        await asyncio.sleep(TICK_INTERVAL_SECONDS)


@app.on_event("startup")
async def on_startup() -> None:
    global bg_task
    if not ENABLE_BACKGROUND_TICK:
        return
    stop_event.clear()
    bg_task = asyncio.create_task(tick_loop())


@app.on_event("shutdown")
async def on_shutdown() -> None:
    stop_event.set()
    if bg_task is not None:
        bg_task.cancel()
        try:
            await bg_task
        except asyncio.CancelledError:
            pass


@app.exception_handler(RedisError)
async def storage_unavailable(_request: Request, exc: RedisError) -> JSONResponse:
    logger.error("storage error: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "matchmaking storage unavailable"},
        headers={"Retry-After": "1"},
    )


@app.get("/")
async def root():
    return {
        "service": "matchmaking",
        "docs": "/docs",
        "health": "/health",
        "prometheus": "/prometheus",
        "queue_backend": "redis" if os.getenv("REDIS_URL") else "memory",
    }


@app.get("/health")
async def health():
    engine.queue.size()  # Raises, and so answers 503, when Redis is unreachable.
    return {"ok": True, "queue_backend": "redis" if os.getenv("REDIS_URL") else "memory"}


@app.post("/enqueue")
async def enqueue(req: EnqueueRequest):
    t = parse_time(req.timestamp_utc)
    async with lock:
        ok = engine.enqueue_player(req.player_id, req.rating, t)
    if not ok:
        raise HTTPException(status_code=409, detail="player already queued")
    return {"enqueued": True, "player_id": req.player_id}


@app.post("/dequeue")
async def dequeue(req: DequeueRequest):
    async with lock:
        ok = engine.dequeue_player(req.player_id)
    if not ok:
        raise HTTPException(status_code=404, detail="player not found in queue")
    return {"dequeued": True, "player_id": req.player_id}


@app.post("/tick")
async def tick(req: TickRequest):
    t = parse_time(req.timestamp_utc)
    async with lock:
        engine.run_matchmaking_once(t)
        metrics = engine.get_metrics()
    return {"ticked": True, "metrics": metrics}


@app.get("/players/{player_id}/matches")
async def player_matches(player_id: str):
    async with lock:
        pending = engine.get_pending_matches(player_id)
    return {"player_id": player_id, "matches": [asdict(match) for match in pending]}


@app.post("/players/{player_id}/matches/ack")
async def acknowledge_player_match(player_id: str, req: AcknowledgeMatchRequest):
    async with lock:
        acknowledged = engine.acknowledge_match(player_id, req.match_id)
    if not acknowledged:
        raise HTTPException(status_code=404, detail="pending match not found for player")
    return {"acknowledged": True, "player_id": player_id, "match_id": req.match_id}


@app.get("/matches")
async def matches():
    """Legacy process-local feed. Prefer /players/{player_id}/matches."""
    if not engine.legacy_enabled:
        raise HTTPException(
            status_code=410,
            detail="legacy feed is disabled, set LEGACY_MATCH_HISTORY to enable it",
        )
    async with lock:
        out = engine.get_and_clear_matches()
    return {"matches": [asdict(match) for match in out]}


@app.get("/metrics")
async def metrics():
    async with lock:
        return engine.get_metrics()
