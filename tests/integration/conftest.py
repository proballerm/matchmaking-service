"""Real redis-server and real Uvicorn processes for end-to-end tests."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from redis import Redis

ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(condition, timeout: float = 15.0, interval: float = 0.05):
    """Return the first truthy result of ``condition``, or fail the test."""
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        result = condition()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


class RedisServer:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.port = free_port()
        self.url = f"redis://127.0.0.1:{self.port}/0"
        self.process: subprocess.Popen | None = None

    def client(self) -> Redis:
        return Redis.from_url(self.url, decode_responses=True)

    def start(self) -> None:
        self.process = subprocess.Popen(
            [
                "redis-server",
                "--port", str(self.port),
                "--dir", str(self.data_dir),
                "--appendonly", "yes",
                "--appendfsync", "always",
                "--save", "",
            ],
            stdout=subprocess.DEVNULL,
        )
        wait_until(self._responds)

    def _responds(self) -> bool:
        try:
            return bool(self.client().ping())
        except Exception:
            return False

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=10)
            self.process = None


class ApiServer:
    """One Uvicorn instance, optionally with several worker processes."""

    def __init__(self, log_path: Path, redis_url: str, namespace: str, workers: int, **env) -> None:
        self.log_path = log_path
        self.port = free_port()
        self.workers = workers
        self.env = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "REDIS_URL": redis_url,
            "REDIS_NAMESPACE": namespace,
            "TICK_INTERVAL_SECONDS": "0.05",
            **{key: str(value) for key, value in env.items()},
        }
        self.process: subprocess.Popen | None = None
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=15)

    def start(self) -> "ApiServer":
        with self.log_path.open("a") as log:
            self.process = subprocess.Popen(
                [
                    sys.executable, "-m", "uvicorn", "api.app:app",
                    "--host", "127.0.0.1",
                    "--port", str(self.port),
                    "--workers", str(self.workers),
                    "--log-level", "warning",
                ],
                env=self.env,
                stdout=log,
                stderr=log,
            )
        wait_until(self._responds, timeout=30)
        return self

    def _responds(self) -> bool:
        assert self.process.poll() is None, self.log_path.read_text()
        try:
            return self.http.get("/health").status_code == 200
        except httpx.TransportError:
            return False

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None

    def close(self) -> None:
        self.stop()
        self.http.close()

    def enqueue(self, player_id: str, rating: float) -> httpx.Response:
        return self.http.post("/enqueue", json={"player_id": player_id, "rating": rating})

    def pending(self, player_id: str) -> list:
        response = self.http.get(f"/players/{player_id}/matches")
        response.raise_for_status()
        return response.json()["matches"]

    def acknowledge(self, player_id: str, match_id: str) -> httpx.Response:
        return self.http.post(f"/players/{player_id}/matches/ack", json={"match_id": match_id})

    def metrics(self) -> dict:
        return self.http.get("/metrics").json()


@pytest.fixture
def redis_server(tmp_path):
    if shutil.which("redis-server") is None:
        if os.getenv("REQUIRE_INTEGRATION") == "1":
            pytest.fail("redis-server is required but not installed")
        pytest.skip("redis-server is not installed")
    server = RedisServer(tmp_path)
    server.start()
    yield server
    server.stop()


@pytest.fixture
def namespace() -> str:
    return f"it-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def start_api(redis_server, namespace, tmp_path):
    servers = []

    def start(workers: int = 1, **env) -> ApiServer:
        server = ApiServer(
            tmp_path / f"api-{len(servers)}.log", redis_server.url, namespace, workers, **env
        )
        servers.append(server)
        return server.start()

    yield start
    for server in servers:
        server.close()
