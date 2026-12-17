"""End-to-end EdgeDeck & local-mode verification across all 6 Trading Strategy web apps."""

from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import urllib.request


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BHAV_2026 = os.path.join(BASE_DIR, "nse_fo_bhavcopy", "2026")
HAS_SIGNAL_DEPS = bool(
    importlib.util.find_spec("numpy") and importlib.util.find_spec("pandas")
)

SUBPROCESS_APPS = [
    ("v1", "app.py", "/v1-straddle"),
    ("v2", "app_v2.py", "/v2-straddle"),
    ("v3", "app_v3.py", "/v3-straddle"),
    ("all_weather", "app_all_weather.py", "/all-weather"),
    ("v3_1", "app_v3_1.py", "/v3-1-straddle"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(port: int, path: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            conn.close()
            if resp.status == 200:
                return json.loads(body)
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"Server on port {port} did not respond 200 at {path} within {timeout}s")


class TestEdgeDeckAllApps(unittest.TestCase):
    def _assert_edgedeck_http_contract(self, port: int, base_path: str, test_path_switch: bool = True) -> None:
        health = _wait_ready(port, f"{base_path}/api/health")
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["base_path"], base_path)

        # Redirect without trailing slash -> trailing slash
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        conn.request("GET", base_path)
        r_redir = conn.getresponse()
        r_redir.read()
        conn.close()
        self.assertEqual(r_redir.status, 302)
        self.assertEqual(r_redir.getheader("Location"), f"{base_path}/")

        # HTML + static assets use relative paths
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/") as resp:
            html = resp.read().decode("utf-8")
            self.assertIn('href="./styles.css"', html)
            self.assertIn('src="./app.js"', html)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/styles.css") as resp:
            self.assertEqual(resp.status, 200)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/app.js") as resp:
            js = resp.read().decode("utf-8")
            self.assertIn("./api/", js)

        # Graceful meta when BHAV_DIR is absent
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/api/meta") as resp:
            meta = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(meta["total_files"], 0)
            self.assertIn("warning", meta)

        if test_path_switch:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{base_path}/api/path",
                data=json.dumps({"bhav_dir": BHAV_2026}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                updated = json.loads(resp.read().decode("utf-8"))
                self.assertGreater(updated["total_files"], 0)
                self.assertNotIn("warning", updated)

    def test_all_apps_edgedeck_subpath_and_missing_bhavdir(self) -> None:
        apps = list(SUBPROCESS_APPS)
        if HAS_SIGNAL_DEPS:
            apps.append(("signal", "signal_app.py", "/signal-engine"))

        for app_id, script, base_path in apps:
            with self.subTest(app=app_id):
                port = _free_port()
                with tempfile.TemporaryDirectory() as tmpdir:
                    missing_dir = os.path.join(tmpdir, "missing_bhav")
                    cache_db = os.path.join(tmpdir, "cache.sqlite")
                    env = {
                        **os.environ,
                        "PORT": str(port),
                        "BASE_PATH": base_path,
                        "BHAV_DIR": missing_dir,
                        "STRADDLE_CACHE_DB": cache_db,
                        "SIGNAL_CACHE_DB": cache_db,
                    }
                    proc = subprocess.Popen(
                        [sys.executable, os.path.join(BASE_DIR, script), "--no-browser"],
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    try:
                        self._assert_edgedeck_http_contract(port, base_path, test_path_switch=True)
                        if app_id == "v3_1":
                            # Verify V3.1 async backtest + Excel export under subpath
                            req_start = urllib.request.Request(
                                f"http://127.0.0.1:{port}{base_path}/api/backtest_start",
                                data=json.dumps({
                                    "scope": "single",
                                    "symbol": "NIFTY",
                                    "from_month": "2026-11",
                                    "to_month": "2026-11",
                                    "lots": 1,
                                }).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            )
                            with urllib.request.urlopen(req_start, timeout=10) as resp:
                                job = json.loads(resp.read().decode("utf-8"))
                            deadline = time.time() + 30.0
                            while job.get("status") == "running" and time.time() < deadline:
                                time.sleep(0.1)
                                with urllib.request.urlopen(
                                    f"http://127.0.0.1:{port}{base_path}/api/backtest_status?job_id={job['job_id']}",
                                    timeout=5,
                                ) as resp:
                                    job = json.loads(resp.read().decode("utf-8"))
                            self.assertEqual(job.get("status"), "done")
                            req_xl = urllib.request.Request(
                                f"http://127.0.0.1:{port}{base_path}/api/export_excel",
                                data=json.dumps({"result": job["result"]}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            )
                            with urllib.request.urlopen(req_xl, timeout=10) as resp:
                                self.assertEqual(resp.status, 200)
                                self.assertEqual(resp.read(2), b"PK")
                    finally:
                        proc.terminate()
                        proc.wait(timeout=5)
                        if proc.stdout:
                            proc.stdout.close()

    def test_signal_app_handler_subpath_without_numpy_pandas(self) -> None:
        if HAS_SIGNAL_DEPS:
            import signal_app  # noqa: F401
        else:
            stub = types.ModuleType("signal_engine")
            stub.LONG_THRESHOLD_DEFAULT = 65
            stub.SIGNAL_CACHE_DB = "/tmp/signal_stub.sqlite"
            stub.LiveResearchEngine = lambda *a, **kw: None
            stub.SignalBacktester = lambda *a, **kw: None
            stub.SignalDataStore = lambda *a, **kw: None
            stub.build_live_signal_analysis = lambda *a, **kw: {}
            stub.build_signal_excel_workbook = lambda *a, **kw: b"PK"
            stub.scan_live_universe = lambda *a, **kw: {}
            stub.sync_missing_bhavcopies = lambda *a, **kw: {}
            stub.trim_heap = lambda: None
            with patch.dict(sys.modules, {"signal_engine": stub}):
                import signal_app

                with tempfile.TemporaryDirectory() as tmpdir:
                    state = signal_app.FlagshipSignalState(os.path.join(tmpdir, "missing_bhav"))
                    server = ThreadingHTTPServer(("127.0.0.1", 0), signal_app.make_handler(state, base_path="/signal-engine"))
                    port = server.server_address[1]
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                    try:
                        self._assert_edgedeck_http_contract(port, "/signal-engine", test_path_switch=False)
                    finally:
                        server.shutdown()
                        server.server_close()

    def test_all_apps_local_mode_unchanged(self) -> None:
        apps = list(SUBPROCESS_APPS)
        if HAS_SIGNAL_DEPS:
            apps.append(("signal", "signal_app.py", "/signal-engine"))

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("PORT", "BASE_PATH", "BHAV_DIR", "BHAVCOPY_DIR", "STRADDLE_CACHE_DB", "SIGNAL_CACHE_DB", "CACHE_DB", "HOST")
        }
        for app_id, script, _ in apps:
            with self.subTest(app=app_id):
                port = _free_port()
                proc = subprocess.Popen(
                    [sys.executable, os.path.join(BASE_DIR, script), "--no-browser", "--port", str(port)],
                    env=clean_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                try:
                    meta = _wait_ready(port, "/api/meta", timeout=20.0)
                    self.assertGreater(meta["total_files"], 0)
                    self.assertNotIn("warning", meta)
                    for path in ("/", "/styles.css", "/app.js"):
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as resp:
                            self.assertEqual(resp.status, 200)
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)
                    if proc.stdout:
                        proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
