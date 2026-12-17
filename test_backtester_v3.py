"""Tests for V3 Strategy Lab (Phoenix Long Recovery on top of V2) & All-Weather Server."""

import json
import os
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from app_all_weather import AppStateV3 as AppStateAllWeather, make_handler as make_aw_handler
from app_v3 import AppStateV3, make_handler
from backtester_v3 import STRATEGY_PRESETS, run_v3_backtest, run_v3_batch_backtest
from bhavcopy_loader import BhavcopyStore


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BHAV_ALL = os.path.join(BASE_DIR, "nse_fo_bhavcopy")
BHAV_2026 = os.path.join(BHAV_ALL, "2026")


class TestBacktesterV3(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store_all = BhavcopyStore(BHAV_ALL)
        cls.store_2026 = BhavcopyStore(BHAV_2026)

    def test_v2_compatibility_preserved(self) -> None:
        r_short = run_v3_backtest(
            self.store_2026, "NIFTY", "2026-10", "2026-11",
            side="short", lots=1, sl_mult=0.75, use_sl=True,
            entry_timing="dte", dte_target=7, profit_target_pct=40.0,
        )
        self.assertEqual(r_short["summary"]["total_trades"], 2)
        self.assertGreater(r_short["summary"]["net_pnl"], 0)

    def test_phoenix6_exceeds_95_pct_on_indices_2025_2026(self) -> None:
        preset = next(p for p in STRATEGY_PRESETS if p["id"] == "long_phoenix_6")
        kw = {k: v for k, v in preset.items() if k not in ("id", "label")}

        r_nf = run_v3_backtest(self.store_all, "NIFTY", "2025-01", "2026-11", **kw)
        s_nf = r_nf["summary"]
        self.assertGreaterEqual(s_nf["win_rate"], 95.0)
        self.assertGreater(s_nf["net_pnl"], 500_000)

        r_bn = run_v3_backtest(self.store_all, "BANKNIFTY", "2025-01", "2026-11", **kw)
        s_bn = r_bn["summary"]
        self.assertGreaterEqual(s_bn["win_rate"], 95.0)
        self.assertGreater(s_bn["net_pnl"], 800_000)

    def test_same_month_shield_and_nifty50_batch(self) -> None:
        r_sm = run_v3_backtest(
            self.store_all, "NIFTY", "2025-01", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
            mfe_lock_trig=45.0, mfe_lock_floor=2.0, sl_recovery_rounds=1,
            rec_trend_thresh=2.5, rec_r1_cap=3,
        )
        self.assertGreater(r_sm["summary"]["win_rate"], 60.0)
        self.assertGreater(r_sm["summary"]["net_pnl"], 400_000)

        r_batch = run_v3_batch_backtest(
            self.store_2026, "nifty50", "2026-01", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
            mfe_lock_trig=45.0, mfe_lock_floor=2.0, sl_recovery_rounds=6,
            rec_trend_thresh=3.0, rec_r1_cap=3, rec_r2_cap=4,
        )
        self.assertTrue(r_batch["is_batch"])
        self.assertGreater(r_batch["summary"]["win_rate"], 75.0)
        self.assertGreater(r_batch["summary"]["net_pnl"], 3_000_000)

    def test_v3_and_all_weather_http_servers(self) -> None:
        # Reuse warmed cache DB path to keep HTTP integration test brisk
        state = AppStateV3(BHAV_2026, cache_db_path=self.store_2026.cache.db_path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("Straddle Strategy Lab V3", html)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/meta") as resp:
                meta = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(any(p["id"] == "long_phoenix_6" for p in meta["presets"]))
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/backtest",
                data=json.dumps({
                    "scope": "single",
                    "symbol": "NIFTY",
                    "side": "long",
                    "from_month": "2026-01",
                    "to_month": "2026-11",
                    "lots": 1,
                    "entry_timing": "day_of_month",
                    "entry_day": 1,
                    "sl_mult": 0.5,
                    "use_sl": True,
                    "profit_target_pct": 0.0,
                    "mfe_lock_trig": 45.0,
                    "mfe_lock_floor": 2.0,
                    "sl_recovery_rounds": 6,
                    "rec_trend_thresh": 2.5,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(res["summary"]["total_trades"], 11)
                self.assertEqual(res["summary"]["win_rate"], 100.0)
        finally:
            server.shutdown()
            server.server_close()

        # Renamed All-Weather server
        aw_state = AppStateAllWeather(BHAV_2026, cache_db_path=self.store_2026.cache.db_path)
        aw_server = ThreadingHTTPServer(("127.0.0.1", 0), make_aw_handler(aw_state))
        aw_port = aw_server.server_address[1]
        threading.Thread(target=aw_server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{aw_port}/api/meta") as resp:
                aw_meta = json.loads(resp.read().decode("utf-8"))
                self.assertIn("presets", aw_meta)
        finally:
            aw_server.shutdown()
            aw_server.server_close()

    def test_edgedeck_subpath_and_missing_bhavdir(self) -> None:
        import http.client
        import socket
        import subprocess
        import sys
        import tempfile
        import time

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        with tempfile.TemporaryDirectory() as tmpdir:
            missing_dir = os.path.join(tmpdir, "missing_bhav")
            cache_db = os.path.join(tmpdir, "cache.sqlite")
            env = {
                **os.environ,
                "PORT": str(port),
                "BASE_PATH": "/straddle-v3",
                "BHAV_DIR": missing_dir,
                "STRADDLE_CACHE_DB": cache_db,
            }
            proc = subprocess.Popen(
                [sys.executable, os.path.join(BASE_DIR, "app_v3.py"), "--no-browser"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                # Wait for HTTP server to accept connections
                deadline = time.time() + 10.0
                while time.time() < deadline:
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
                        conn.request("GET", "/straddle-v3/api/health")
                        resp = conn.getresponse()
                        body = resp.read().decode("utf-8")
                        conn.close()
                        if resp.status == 200:
                            self.assertEqual(json.loads(body)["base_path"], "/straddle-v3")
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    out = proc.stdout.read() if proc.stdout else ""
                    self.fail(f"app_v3.py did not start in time. Output:\n{out}")

                # 1. Exact subpath without trailing slash redirects to trailing slash
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                conn.request("GET", "/straddle-v3")
                r_redir = conn.getresponse()
                r_redir.read()
                conn.close()
                self.assertEqual(r_redir.status, 302)
                self.assertEqual(r_redir.getheader("Location"), "/straddle-v3/")

                # 2. Trailing slash serves HTML with relative asset paths
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/straddle-v3/") as resp:
                    html = resp.read().decode("utf-8")
                    self.assertIn('href="./styles.css"', html)
                    self.assertIn('src="./app.js"', html)

                # 3. Static assets load under subpath
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/straddle-v3/styles.css") as resp:
                    self.assertEqual(resp.status, 200)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/straddle-v3/app.js") as resp:
                    js = resp.read().decode("utf-8")
                    self.assertIn('fetch("./api/meta")', js)

                # 4. Graceful meta when BHAV_DIR does not exist yet
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/straddle-v3/api/meta") as resp:
                    meta = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(meta["total_files"], 0)
                    self.assertIn("warning", meta)

                # 5. Switch folder via /api/path under subpath and run async backtest job
                req_path = urllib.request.Request(
                    f"http://127.0.0.1:{port}/straddle-v3/api/path",
                    data=json.dumps({"bhav_dir": BHAV_2026}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_path) as resp:
                    updated_meta = json.loads(resp.read().decode("utf-8"))
                    self.assertGreater(updated_meta["total_files"], 0)
                    self.assertNotIn("warning", updated_meta)

                # 6. Run async backtest job via /api/backtest_start + /api/backtest_status under subpath
                req_start = urllib.request.Request(
                    f"http://127.0.0.1:{port}/straddle-v3/api/backtest_start",
                    data=json.dumps({
                        "scope": "single",
                        "symbol": "NIFTY",
                        "side": "short",
                        "from_month": "2026-10",
                        "to_month": "2026-11",
                        "lots": 1,
                        "sl_mult": 0.75,
                        "use_sl": True,
                        "entry_timing": "dte",
                        "dte_target": 7,
                        "profit_target_pct": 40.0,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_start) as resp:
                    job = json.loads(resp.read().decode("utf-8"))
                deadline = time.time() + 45.0
                while job.get("status") == "running" and time.time() < deadline:
                    time.sleep(0.1)
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/straddle-v3/api/backtest_status?job_id={job['job_id']}"
                    ) as resp:
                        job = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(job.get("status"), "done")
                self.assertEqual(job["result"]["summary"]["total_trades"], 2)
                self.assertGreater(job["result"]["summary"]["net_pnl"], 0)
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
