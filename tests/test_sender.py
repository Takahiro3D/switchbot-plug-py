import json
import threading
import tempfile
import urllib.error
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from switchbot_plug.models import PlugMiniData
from switchbot_plug.sender import BatchSender


def _make_sample(seq: int = 1, power_w: float = 12.3) -> PlugMiniData:
    return PlugMiniData(
        mac="0C:4E:A0:36:08:46",
        ble_rssi=-55,
        sequence=seq,
        is_on=True,
        delay_flag=False,
        timer_flag=False,
        sync_utc_time_flag=True,
        wifi_rssi=80,
        overload=False,
        power_w=power_w,
        timestamp=datetime(2026, 11, 27, 12, 0, seq, tzinfo=timezone.utc),
    )


class TestBatchSender(unittest.TestCase):
    def test_default_post_does_not_follow_redirect_and_retains_sqlite_queue(self) -> None:
        requests: list[str] = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                requests.append(self.command)
                self.send_response(302)
                self.send_header("Location", "/login")
                self.end_headers()

            def do_GET(self) -> None:
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"login page")

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                sender = BatchSender(
                    worker_url=f"http://127.0.0.1:{server.server_port}",
                    token="tok",
                    queue_path=str(Path(temp_dir) / "queue.sqlite3"),
                    flush_interval_sec=300.0,
                    clock_fn=lambda: 100.0,
                )
                sender.enqueue(_make_sample())

                self.assertFalse(sender.flush())
                self.assertEqual(sender.pending_count, 1)
                self.assertEqual(requests, ["POST"])
                sender.close()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_rejects_invalid_configuration(self) -> None:
        with self.assertRaises(ValueError):
            BatchSender(worker_url="", token="tok")
        with self.assertRaises(ValueError):
            BatchSender(worker_url="https://example.workers.dev", token="")
        with self.assertRaises(ValueError):
            BatchSender(
                worker_url="https://example.workers.dev",
                token="tok",
                max_batch_size=201,
            )

    def test_memory_queue_rejects_overflow_without_dropping_data(self) -> None:
        sender = BatchSender(
            worker_url="http://localhost:8787",
            token="tok",
            max_queue_size=1,
            queue_backend="memory",
            clock_fn=lambda: 100.0,
        )
        sender.enqueue(_make_sample(seq=1))
        with self.assertRaises(OverflowError):
            sender.enqueue(_make_sample(seq=2))
        self.assertEqual(sender.pending_count, 1)

    def test_flushes_when_batch_size_reached(self) -> None:
        calls: list[tuple[str, str, dict]] = []

        def fake_post(url: str, token: str, payload: bytes, timeout: float) -> int:
            calls.append((url, token, json.loads(payload.decode("utf-8"))))
            return 200

        sender = BatchSender(
            worker_url="https://example.workers.dev/",
            token="secret-token",
            max_batch_size=2,
            flush_interval_sec=300.0,
            queue_backend="memory",
            post_fn=fake_post,
            clock_fn=lambda: 100.0,
        )

        sender.enqueue(_make_sample(seq=1, power_w=10.0))
        self.assertEqual(len(calls), 0)

        sender.enqueue(_make_sample(seq=2, power_w=20.0))
        self.assertEqual(len(calls), 1)
        url, token, body = calls[0]
        self.assertEqual(url, "https://example.workers.dev/v1/readings/batch")
        self.assertEqual(token, "secret-token")
        self.assertEqual(len(body["readings"]), 2)
        self.assertEqual(body["readings"][0]["sequence"], 1)
        self.assertEqual(body["readings"][1]["power_w"], 20.0)

    def test_retains_queue_on_failure_and_retries(self) -> None:
        attempt = 0

        def flaky_post(url: str, token: str, payload: bytes, timeout: float) -> int:
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                raise urllib.error.URLError("network down")
            return 200

        sender = BatchSender(
            worker_url="http://localhost:8787",
            token="tok",
            max_batch_size=2,
            flush_interval_sec=300.0,
            queue_backend="memory",
            post_fn=flaky_post,
            clock_fn=lambda: 100.0,
        )

        sender.enqueue(_make_sample(seq=1))
        sender.enqueue(_make_sample(seq=2))
        self.assertEqual(attempt, 1)
        self.assertEqual(sender.pending_count, 2)

        ok = sender.flush()
        self.assertTrue(ok)
        self.assertEqual(attempt, 2)
        self.assertEqual(sender.pending_count, 0)
        sender.close()

    def test_sqlite_queue_survives_sender_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = str(Path(temp_dir) / "queue.sqlite3")
            first = BatchSender(
                worker_url="http://localhost:8787",
                token="tok",
                queue_path=queue_path,
                max_batch_size=2,
                flush_interval_sec=300.0,
                clock_fn=lambda: 100.0,
            )
            first.enqueue(_make_sample(seq=1))
            self.assertEqual(first.pending_count, 1)
            first.close()

            rejected = BatchSender(
                worker_url="http://localhost:8787",
                token="tok",
                queue_path=queue_path,
                post_fn=lambda url, token, payload, timeout: 503,
                clock_fn=lambda: 100.0,
            )
            self.assertFalse(rejected.flush())
            self.assertEqual(rejected.pending_count, 1)
            rejected.close()

            calls: list[dict] = []

            def fake_post(url: str, token: str, payload: bytes, timeout: float) -> int:
                calls.append(json.loads(payload.decode("utf-8")))
                return 200

            restarted = BatchSender(
                worker_url="http://localhost:8787",
                token="tok",
                queue_path=queue_path,
                post_fn=fake_post,
                clock_fn=lambda: 100.0,
            )
            self.assertEqual(restarted.pending_count, 1)
            self.assertTrue(restarted.flush())
            self.assertEqual(calls[0]["readings"][0]["sequence"], 1)
            self.assertEqual(restarted.pending_count, 0)
            restarted.close()

    def test_serialize_reading_normalizes_out_of_range_ble_rssi(self) -> None:
        from switchbot_plug.sender import serialize_reading

        invalid_rssi = _make_sample()
        invalid_rssi.sequence = 10
        invalid_rssi.ble_rssi = 127
        self.assertIsNone(serialize_reading(invalid_rssi)["ble_rssi"])

        valid_rssi = _make_sample()
        valid_rssi.sequence = 11
        valid_rssi.ble_rssi = -45
        self.assertEqual(serialize_reading(valid_rssi)["ble_rssi"], -45)

    def test_flush_isolates_and_drops_400_bad_request_without_blocking_valid_items(self) -> None:
        import io
        import urllib.error

        sent_batches: list[list[int]] = []

        def fake_post(url: str, token: str, payload: bytes, timeout: float) -> int:
            readings = json.loads(payload.decode("utf-8"))["readings"]
            if any(r.get("ble_rssi") == 127 for r in readings):
                raise urllib.error.HTTPError(
                    url,
                    400,
                    "Bad Request",
                    {},
                    io.BytesIO(b'{"error":"readings[0].ble_rssi must be an integer between -128 and 0"}'),
                )
            sent_batches.append([r["sequence"] for r in readings])
            return 200

        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = str(Path(temp_dir) / "queue.sqlite3")
            sender = BatchSender(
                worker_url="http://localhost:8787",
                token="tok",
                max_batch_size=10,
                queue_path=queue_path,
                post_fn=fake_post,
                clock_fn=lambda: 100.0,
            )
            # Directly insert a legacy poisoned record with ble_rssi=127
            assert sender._db is not None
            bad_payload = json.dumps(
                {
                    "mac": "0C:4E:A0:36:08:46",
                    "ts_ms": 1797139344145,
                    "sequence": 1,
                    "is_on": True,
                    "power_w": 48.0,
                    "overload": False,
                    "delay_flag": False,
                    "timer_flag": False,
                    "sync_utc_time_flag": False,
                    "wifi_rssi": 40,
                    "ble_rssi": 127,
                }
            )
            sender._db.execute("INSERT INTO pending_readings (payload) VALUES (?)", (bad_payload,))
            sender._db.commit()
            valid_sample = _make_sample()
            valid_sample.sequence = 2
            sender.enqueue(valid_sample)

            with self.assertLogs("switchbot_plug.sender", level="WARNING") as cm:
                self.assertTrue(sender.flush())

            self.assertEqual(sender.pending_count, 0)
            self.assertEqual(sent_batches, [[2]])
            self.assertTrue(
                any("readings[0].ble_rssi must be an integer between -128 and 0" in msg for msg in cm.output)
            )
            sender.close()


if __name__ == "__main__":
    unittest.main()
