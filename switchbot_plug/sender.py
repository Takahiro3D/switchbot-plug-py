"""Batch HTTP sender for forwarding SwitchBot Plug Mini telemetry to Cloudflare Worker."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Callable, Optional

from .models import PlugMiniData

logger = logging.getLogger(__name__)

DEFAULT_MAX_BATCH_SIZE = 60
DEFAULT_FLUSH_INTERVAL_SEC = 300.0
DEFAULT_MAX_QUEUE_SIZE = 1000
DEFAULT_TIMEOUT_SEC = 10.0
WORKER_MAX_BATCH_SIZE = 200


def serialize_reading(data: PlugMiniData) -> dict:
    """Convert PlugMiniData into the Worker /v1/readings/batch JSON schema."""
    ts_ms = int(data.timestamp.timestamp() * 1000)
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
        "ble_rssi": data.ble_rssi,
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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

        base = worker_url.rstrip("/")
        self.endpoint = f"{base}/v1/readings/batch"
        self.token = token
        self.max_batch_size = max_batch_size
        self.flush_interval_sec = flush_interval_sec
        self.timeout_sec = timeout_sec
        self._post_fn = post_fn or _default_post
        self._clock_fn = clock_fn
        self._queue: deque[dict] = deque(maxlen=max_queue_size)
        self._last_flush_at: float = self._clock_fn()

    def enqueue(self, data: PlugMiniData) -> None:
        """Add a reading to the buffer and flush if batch size or interval is reached."""
        self._queue.append(serialize_reading(data))
        now = self._clock_fn()
        if (
            len(self._queue) >= self.max_batch_size
            or (now - self._last_flush_at) >= self.flush_interval_sec
        ):
            self.flush()

    def flush(self) -> bool:
        """Send buffered readings in chunks up to max_batch_size. Returns True on success."""
        if not self._queue:
            self._last_flush_at = self._clock_fn()
            return True

        while self._queue:
            chunk_size = min(len(self._queue), self.max_batch_size)
            chunk = [self._queue[i] for i in range(chunk_size)]
            body = json.dumps({"readings": chunk}, separators=(",", ":")).encode("utf-8")

            try:
                status = self._post_fn(self.endpoint, self.token, body, self.timeout_sec)
                if 200 <= status < 300:
                    for _ in range(chunk_size):
                        self._queue.popleft()
                    logger.debug("Flushed %d readings to %s (status=%d)", chunk_size, self.endpoint, status)
                else:
                    logger.warning("Worker returned HTTP %d; keeping %d readings in queue", status, len(self._queue))
                    self._last_flush_at = self._clock_fn()
                    return False
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                logger.warning("Failed to flush readings (%s); keeping %d in queue", exc, len(self._queue))
                self._last_flush_at = self._clock_fn()
                return False

        self._last_flush_at = self._clock_fn()
        return True
