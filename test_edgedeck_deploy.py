"""End-to-end EdgeDeck & local-mode verification across all 6 Trading Strategy web apps."""

from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import io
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
import urllib.error
import urllib.request
import zipfile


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

        # HTML + static assets use relative paths and include date-range downloader UI
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/") as resp:
            html = resp.read().decode("utf-8")
            self.assertIn('href="./styles.css"', html)
            self.assertIn('src="./app.js"', html)
            self.assertIn('id="downloadForm"', html)
            self.assertIn('id="dlStartDate"', html)
            self.assertIn('id="dlEndDate"', html)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/styles.css") as resp:
            self.assertEqual(resp.status, 200)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_path}/app.js") as resp:
            js = resp.read().decode("utf-8")
            self.assertIn("./api/", js)
            self.assertIn("./api/download_bhavcopy_start", js)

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

    def test_download_bhavcopy_range_and_server_endpoint(self) -> None:
        from datetime import date
        from app import AppState
        from app_all_weather import AppStateV3 as AppStateAW
        from app_v2 import AppStateV2
        from app_v3 import AppStateV3
        from app_v3_1 import AppStateV3_1, make_handler as make_v31_handler
        from bhav_downloader import download_bhavcopy_range

        sample_csv = (
            "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
            "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
            "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks\n"
            "2026-11-23,2026-11-23,FO,NSE,IDO,1,,NIFTY,,2026-11-26,2026-11-26,25600,CE,NIFTY26NOV25600CE,210,220,190,205,205,200,25610,205,100000,1000,50000,1000000,100,F1,75,\n"
            "2026-11-23,2026-11-23,FO,NSE,IDO,2,,NIFTY,,2026-11-26,2026-11-26,25600,PE,NIFTY26NOV25600PE,200,215,185,195,195,190,25610,195,100000,1000,50000,1000000,100,F1,75,\n"
        )

        def make_zip(dt_iso: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"BhavCopy_{dt_iso}.csv", sample_csv.replace("2026-11-23", dt_iso))
            return buf.getvalue()

        def fake_fetch(d: date):
            if d.isoformat() == "2026-11-25":
                return ("missing", None, None)  # simulated holiday
            return ("ok", make_zip(d.isoformat()), "UDiFF")

        # 1. Direct range download creates missing directory, skips Sat/Sun, skips existing, handles holiday
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "new_bhav_dir")
            res1 = download_bhavcopy_range(
                target,
                date(2026, 11, 21),  # Sat
                date(2026, 11, 25),  # Wed (holiday)
                downloader=fake_fetch,
                polite_delay=False,
            )
            self.assertEqual(res1["status"], "downloaded")
            self.assertEqual(res1["downloaded_dates"], ["2026-11-23", "2026-11-24"])
            self.assertEqual(res1["missing_or_holiday"], ["2026-11-25"])

            res2 = download_bhavcopy_range(
                target,
                date(2026, 11, 23),
                date(2026, 11, 24),
                downloader=fake_fetch,
                polite_delay=False,
            )
            self.assertEqual(res2["status"], "up_to_date")
            self.assertEqual(res2["skipped_dates"], ["2026-11-23", "2026-11-24"])

        # 2. HTTP /api/download_bhavcopy_start + /api/download_bhavcopy_status under BASE_PATH on missing folder
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_dir = os.path.join(tmpdir, "bhav_not_there")
            cache_db = os.path.join(tmpdir, "v31.sqlite")
            st = AppStateV3_1(missing_dir, cache_db_path=cache_db)
            self.assertIn("warning", st.get_meta())

            with patch("bhav_downloader.NseArchiveClient.fetch_day_zip", side_effect=fake_fetch):
                srv = ThreadingHTTPServer(("127.0.0.1", 0), make_v31_handler(st, base_path="/v3-1"))
                port = srv.server_address[1]
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                try:
                    # Invalid date validation returns 400
                    bad_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v3-1/api/download_bhavcopy_start",
                        data=json.dumps({"start_date": "2026-11-25", "end_date": "2026-11-23"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(bad_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 400)
                    ctx.exception.close()

                    # Valid range download populates folder and clears missing warning
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v3-1/api/download_bhavcopy_start",
                        data=json.dumps({"start_date": "2026-11-23", "end_date": "2026-11-24"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as r:
                        job = json.loads(r.read().decode("utf-8"))
                    deadline = time.time() + 10.0
                    while job.get("status") == "running" and time.time() < deadline:
                        time.sleep(0.05)
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/v3-1/api/download_bhavcopy_status?job_id={job['job_id']}",
                            timeout=5,
                        ) as r:
                            job = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(job.get("status"), "done")
                    self.assertEqual(job["result"]["download"]["downloaded_dates"], ["2026-11-23", "2026-11-24"])
                    self.assertEqual(job["result"]["meta"]["total_files"], 2)
                    self.assertNotIn("warning", job["result"]["meta"])
                finally:
                    srv.shutdown()
                    srv.server_close()

        # 3. Verify V1, V2, V3, All-Weather state classes all expose start_bhavcopy_download/get_download_status
        for cls in (AppState, AppStateV2, AppStateV3, AppStateAW):
            with tempfile.TemporaryDirectory() as tmpdir:
                st_other = cls(os.path.join(tmpdir, "missing"), cache_db_path=os.path.join(tmpdir, "c.sqlite"))
                job = st_other.start_bhavcopy_download(
                    {"start_date": "2026-11-23", "end_date": "2026-11-24"},
                    downloader=fake_fetch,
                    polite_delay=False,
                )
                deadline = time.time() + 10.0
                while job.get("status") == "running" and time.time() < deadline:
                    time.sleep(0.05)
                    job = st_other.get_download_status(job["job_id"]) or {}
                self.assertEqual(job.get("status"), "done")
                self.assertEqual(job["result"]["meta"]["total_files"], 2)

    def test_sync_missing_does_not_skip_inbetween_months(self) -> None:
        from datetime import date
        from app_v3_1 import AppStateV3_1
        from bhav_downloader import plan_sync_weekdays

        # Case 1: Gap > 60 days from latest_existing must NOT clamp/skip intermediate months
        planned_tail, latest = plan_sync_weekdays(["2026-08-28"], end_date=date(2026, 12, 18))
        self.assertEqual(latest, date(2026, 8, 28))
        months_tail = sorted({d.strftime("%Y-%m") for d in planned_tail})
        self.assertEqual(months_tail, ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"])

        # Case 2: Missing in-between month (2026-09 & 2026-10) when 2026-08 and 2026-11 exist
        existing = ["2026-08-28"] + [
            f"2026-11-{day:02d}"
            for day in range(2, 31)
            if date(2026, 11, day).weekday() < 5
        ]
        planned_gap, _ = plan_sync_weekdays(existing, end_date=date(2026, 12, 18))
        months_gap = sorted({d.strftime("%Y-%m") for d in planned_gap})
        self.assertIn("2026-09", months_gap)
        self.assertIn("2026-10", months_gap)
        self.assertIn("2026-12", months_gap)

        # Case 3: AppStateV3_1.sync_missing_bhavcopies heals >60d gap and intermediate missing month
        sample_csv = (
            "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
            "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
            "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks\n"
            "2026-08-28,2026-08-28,FO,NSE,IDO,1,,NIFTY,,2026-12-29,2026-12-29,25600,CE,NIFTY26DEC25600CE,210,220,190,205,205,200,25610,205,100000,1000,50000,1000000,100,F1,75,\n"
            "2026-08-28,2026-08-28,FO,NSE,IDO,2,,NIFTY,,2026-12-29,2026-12-29,25600,PE,NIFTY26DEC25600PE,200,215,185,195,195,190,25610,195,100000,1000,50000,1000000,100,F1,75,\n"
        )

        def make_zip(dt_iso: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"BhavCopy_{dt_iso}.csv", sample_csv.replace("2026-08-28", dt_iso))
            return buf.getvalue()

        with tempfile.TemporaryDirectory() as tmpdir:
            bhav_dir = os.path.join(tmpdir, "bhav")
            os.makedirs(os.path.join(bhav_dir, "2026", "08"), exist_ok=True)
            with open(os.path.join(bhav_dir, "2026", "08", "2026-08-28_fo_bhavcopy.zip"), "wb") as f:
                f.write(make_zip("2026-08-28"))

            st = AppStateV3_1(bhav_dir, cache_db_path=os.path.join(tmpdir, "v31.sqlite"))
            res = st.sync_missing_bhavcopies(
                end_date=date(2026, 12, 4),
                downloader=lambda d: ("ok", make_zip(d.isoformat()), "UDiFF"),
                polite_delay=False,
            )
            self.assertEqual(res["status"], "downloaded")
            dl_months = sorted({d[:7] for d in res["downloaded_dates"]})
            self.assertEqual(dl_months, ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"])


if __name__ == "__main__":
    unittest.main()
