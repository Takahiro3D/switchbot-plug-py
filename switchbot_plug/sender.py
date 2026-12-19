"""Batch HTTP sender for forwarding SwitchBot Plug Mini telemetry to Cloudflare Worker."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from itertools import islice
from pathlib import Path
from typing import Callable, Optional

from .models import PlugMiniData

logger = logging.getLogger(__name__)

DEFAULT_MAX_BATCH_SIZE = 60
DEFAULT_FLUSH_INTERVAL_SEC = 300.0
DEFAULT_MAX_QUEUE_SIZE = 1000
DEFAULT_TIMEOUT_SEC = 10.0
WORKER_MAX_BATCH_SIZE = 200


def default_queue_db_path() -> Path:
    """Return a persistent, per-user path for the SQLite upload queue."""
    if sys.platform == "darwin":
        state_dir = Path.home() / "Library" / "Application Support" / "SwitchBot Plug"
    elif os.name == "nt":
        state_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        state_dir /= "SwitchBot Plug"
    else:
        state_dir = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
        state_dir /= "switchbot-plug"
    return state_dir / "queue.sqlite3"


def serialize_reading(data: PlugMiniData) -> dict:
    """Convert PlugMiniData into the Worker /v1/readings/batch JSON schema."""
    ts_ms = int(data.timestamp.timestamp() * 1000)
    ble_rssi = data.ble_rssi
    if ble_rssi is not None and not (-128 <= ble_rssi <= 0):
        logger.debug("Ignoring out-of-range ble_rssi=%s; sending null", ble_rssi)
        ble_rssi = None
    return {
        "mac": data.mac,
        "ts_ms": ts_ms,
        "sequence": data.sequence,
        "is_on": data.is_on,
        "power_w": round(float(data.power_w), 1),
        "overload": data.overload,
        "delay_flag": data.delay_flag,
        "timer_flag": data.timer_flag,
        "sync_utc_time_flag": data.sync_utc_time_flag,
        "wifi_rssi": data.wifi_rssi,
        "ble_rssi": ble_rssi,
        "sample_type": data.sample_type,
    }


def _default_post(url: str, token: str, payload: bytes, timeout: float) -> int:
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "switchbot-plug-py/0.1",
        },
    )
    # urllib's default opener follows redirects, which can turn an authentication
    # redirect into a misleading 200 response from a login page.
    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirectHandler)
    with opener.open(req, timeout=timeout) as resp:
        return resp.status


class BatchSender:
    """Buffers PlugMiniData items and flushes them in batches to the Worker."""

    def __init__(
        self,
        worker_url: str,
        token: str,
        max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
        flush_interval_sec: float = DEFAULT_FLUSH_INTERVAL_SEC,
        max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        queue_backend: str = "sqlite",
        queue_path: Optional[str] = None,
        post_fn: Optional[Callable[[str, str, bytes, float], int]] = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if not worker_url or not worker_url.strip():
            raise ValueError("worker_url must not be empty")
        if not token:
            raise ValueError("token must not be empty")
        if not 1 <= max_batch_size <= WORKER_MAX_BATCH_SIZE:
            raise ValueError(
                f"max_batch_size must be between 1 and {WORKER_MAX_BATCH_SIZE}"
            )
        if flush_interval_sec < 0:
            raise ValueError("flush_interval_sec must not be negative")
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be at least 1")
        if timeout_sec <= 0:
            raise ValueError("timeout_sec must be greater than 0")
        if queue_backend not in ("sqlite", "memory"):
            raise ValueError("queue_backend must be 'sqlite' or 'memory'")

        base = worker_url.rstrip("/")
        self.endpoint = f"{base}/v1/readings/batch"
        self.token = token
        self.max_batch_size = max_batch_size
        self.flush_interval_sec = flush_interval_sec
        self.timeout_sec = timeout_sec
        self._post_fn = post_fn or _default_post
        self._clock_fn = clock_fn
        self.queue_backend = queue_backend
        self.max_queue_size = max_queue_size
        self.queue_path: Optional[Path] = None
        self._queue: deque[dict] = deque()
        self._db: Optional[sqlite3.Connection] = None
        if queue_backend == "sqlite":
            self.queue_path = (
                Path(queue_path).expanduser() if queue_path else default_queue_db_path()
            )
            self.queue_path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(self.queue_path))
            self._db.execute("PRAGMA synchronous = FULL")
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    payload TEXT NOT NULL
                )
                """
            )
            self._db.commit()
        self._last_flush_at: float = self._clock_fn()

    def enqueue(self, data: PlugMiniData) -> None:
        """Add a reading to the buffer and flush if batch size or interval is reached."""
        reading = serialize_reading(data)
        if self._db is not None:
            self._db.execute(
                "INSERT INTO pending_readings (payload) VALUES (?)",
                (json.dumps(reading, separators=(",", ":")),),
            )
            self._db.commit()
        else:
            if len(self._queue) >= self.max_queue_size:
                raise OverflowError(
                    f"In-memory upload queue is full ({self.max_queue_size} readings)"
                )
            self._queue.append(reading)

        now = self._clock_fn()
        if (
            self.pending_count >= self.max_batch_size
            or (now - self._last_flush_at) >= self.flush_interval_sec
        ):
            self.flush()

    @property
    def pending_count(self) -> int:
        """Return the number of readings waiting to be uploaded."""
        if self._db is not None:
            row = self._db.execute("SELECT COUNT(*) FROM pending_readings").fetchone()
            return int(row[0])
        return len(self._queue)

    def _next_chunk(self, chunk_size: int) -> tuple[list[dict], list[int]]:
        if self._db is not None:
            rows = self._db.execute(
                "SELECT id, payload FROM pending_readings ORDER BY id LIMIT ?",
                (chunk_size,),
            ).fetchall()
            return [json.loads(row[1]) for row in rows], [int(row[0]) for row in rows]
        return list(islice(self._queue, chunk_size)), []

    def _acknowledge(self, row_ids: list[int], count: int) -> None:
        if self._db is not None:
            placeholders = ",".join("?" for _ in row_ids)
            self._db.execute(
                f"DELETE FROM pending_readings WHERE id IN ({placeholders})",
                row_ids,
            )
            self._db.commit()
            return
        for _ in range(count):
            self._queue.popleft()

    def _post_chunk(self, chunk: list[dict]) -> tuple[Optional[int], Optional[str]]:
        body = json.dumps({"readings": chunk}, separators=(",", ":")).encode("utf-8")
        try:
            status = self._post_fn(self.endpoint, self.token, body, self.timeout_sec)
            return status, None
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:
                detail = ""
            return exc.code, detail or str(exc)

    def _flush_single_items(self, chunk: list[dict], row_ids: list[int]) -> bool:
        """Send a rejected batch one item at a time to isolate 400 Bad Request records."""
        for idx, item in enumerate(chunk):
            item_ids = [row_ids[idx]] if row_ids else []
            status, detail = self._post_chunk([item])
            if status is None:
                return False
            if 200 <= status < 300:
                self._acknowledge(item_ids, 1)
            elif status == 400:
                logger.error(
                    "Dropping invalid reading after HTTP 400 (%s): %s",
                    detail or "Bad Request",
                    json.dumps(item, separators=(",", ":")),
                )
                self._acknowledge(item_ids, 1)
            else:
                logger.warning(
                    "Worker returned HTTP %d%s; keeping %d readings in queue",
                    status,
                    f" ({detail})" if detail else "",
                    self.pending_count,
                )
                return False
        return True

    def flush(self) -> bool:
        """Send buffered readings in chunks up to max_batch_size. Returns True on success."""
        if self.pending_count == 0:
            self._last_flush_at = self._clock_fn()
            return True

        while self.pending_count:
            chunk_size = min(self.pending_count, self.max_batch_size)
            chunk, row_ids = self._next_chunk(chunk_size)

            try:
                status, detail = self._post_chunk(chunk)
                if status is None:
                    self._last_flush_at = self._clock_fn()
                    return False
                if 200 <= status < 300:
                    self._acknowledge(row_ids, chunk_size)
                    logger.debug("Flushed %d readings to %s (status=%d)", chunk_size, self.endpoint, status)
                elif status == 400:
                    logger.warning(
                        "Worker returned HTTP 400 (%s) for batch of %d; isolating invalid reading(s)",
                        detail or "Bad Request",
                        chunk_size,
                    )
                    if not self._flush_single_items(chunk, row_ids):
                        self._last_flush_at = self._clock_fn()
                        return False
                else:
                    logger.warning(
                        "Worker returned HTTP %d%s; keeping %d readings in queue",
                        status,
                        f" ({detail})" if detail else "",
                        self.pending_count,
                    )
                    self._last_flush_at = self._clock_fn()
                    return False
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                logger.warning(
                    "Failed to flush readings (%s); keeping %d in queue",
                    exc,
                    self.pending_count,
                )
                self._last_flush_at = self._clock_fn()
                return False

        self._last_flush_at = self._clock_fn()
        return True

    def close(self) -> None:
        """Close the persistent queue database, if one is in use."""
        if self._db is not None:
            self._db.close()
