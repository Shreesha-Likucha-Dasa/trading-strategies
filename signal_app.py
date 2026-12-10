"""Flagship Straddle Conviction Signal & 2021-2026 Validation Server (Sibling to app_v3_1.py).

Strictly isolated on port 8770 with its own cache (.cache/signal_cache.sqlite) and frontend (static_signal/).
Does not modify app_v3_1.py, backtester_v3_1.py, backtester_v3.py, or static_v3_1/.
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import threading
import urllib.parse
import uuid
import webbrowser
from typing import Any, Callable, Dict, Optional

from signal_engine import (
    LONG_THRESHOLD_DEFAULT,
    LiveResearchEngine,
    SignalBacktester,
    SignalDataStore,
    build_live_signal_analysis,
    build_signal_excel_workbook,
    scan_live_universe,
    sync_missing_bhavcopies,
    trim_heap,
)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static_signal")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class FlagshipSignalState:
    """Thread-safe application state matching app_v3_1.py async job discipline."""

    def __init__(self, bhav_dir: str) -> None:
        self._lock = threading.Lock()
        self.store = SignalDataStore(bhav_dir)
        self.research = LiveResearchEngine(self.store.cache.db_path)
        self.backtester = SignalBacktester(self.store)
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def get_meta(self) -> Dict[str, Any]:
        idx = self.store.refresh_if_needed()
        if not idx:
            return {
                "bhav_dir": self.store.store.root_path,
                "total_files": 0,
                "months": [],
                "symbols": [],
                "dates": [],
                "latest_date": None,
                "default_threshold": LONG_THRESHOLD_DEFAULT,
            }
        dates = sorted(idx.files_by_date.keys())
        return {
            "bhav_dir": idx.root_path,
            "total_files": idx.total_files,
            "months": idx.months,
            "symbols": idx.symbols,
            "dates": dates,
            "latest_date": dates[-1] if dates else None,
            "default_threshold": LONG_THRESHOLD_DEFAULT,
        }

    def start_prewarm(self) -> None:
        """Warm the causal feature panel into RAM in the background so first click is instant."""
        def _warm() -> None:
            try:
                self.store.get_panel()
            except Exception:
                pass
        threading.Thread(target=_warm, daemon=True).start()

    def refresh(self) -> Dict[str, Any]:
        self.store.refresh_if_needed()
        return self.get_meta()

    def start_refresh_sync(self, body: Dict[str, Any]) -> Dict[str, Any]:
        def _run(cb: Callable[[int, int, str], None]) -> Dict[str, Any]:
            sync_res = sync_missing_bhavcopies(self.store, progress_callback=cb)
            if sync_res.get("downloaded_dates"):
                with self._lock:
                    self.backtester._mem_eval_cache.clear()
            meta = self.get_meta()
            return {"sync": sync_res, "meta": meta}

        return self._start_async_job("Checking folder & NSE archives for missing Bhavcopy...", _run)

    def set_path(self, new_path: str) -> Dict[str, Any]:
        self.store.set_path(new_path)
        with self._lock:
            self.backtester._mem_eval_cache.clear()
        return self.get_meta()

    def analyze_live(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return build_live_signal_analysis(
            self.store,
            self.research,
            symbol=str(body.get("symbol") or "NIFTY"),
            strategy_focus=str(body.get("strategy_focus") or "auto"),
            threshold=float(body.get("threshold") if body.get("threshold") is not None else LONG_THRESHOLD_DEFAULT),
            include_news=bool(body.get("include_news", True)),
        )

    def _start_async_job(self, init_msg: str, target_fn: Callable[[Callable[[int, int, str], None]], Dict[str, Any]]) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            done_keys = [k for k, v in self._jobs.items() if v.get("status") != "running"]
            for k in done_keys[:-3]:
                self._jobs.pop(k, None)
            self._jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "pct": 0,
                "done": 0,
                "total": 100,
                "message": init_msg,
            }

        def _on_progress(done: int, total: int, msg: str) -> None:
            pct = int(round((done / max(1, total)) * 100))
            pct = max(0, min(99, pct)) if done < total else 100
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["done"] = done
                    job["total"] = total
                    job["pct"] = pct
                    job["message"] = msg

        def _worker() -> None:
            try:
                res = target_fn(_on_progress)
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        if "error" in res:
                            job["status"] = "error"
                            job["error"] = res["error"]
                        else:
                            job["status"] = "done"
                            job["pct"] = 100
                            job["message"] = "Completed"
                            job["result"] = res
            except Exception as exc:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job["status"] = "error"
                        job["error"] = str(exc)

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id, "status": "running", "pct": 0, "done": 0, "total": 100, "message": init_msg}

    def start_live_analyze(self, body: Dict[str, Any]) -> Dict[str, Any]:
        sym = str(body.get("symbol") or "NIFTY").strip().upper()
        return self._start_async_job(
            f"Checking {sym} signal...",
            lambda cb: build_live_signal_analysis(
                self.store,
                self.research,
                symbol=sym,
                strategy_focus=str(body.get("strategy_focus") or "auto"),
                threshold=float(body.get("threshold") if body.get("threshold") is not None else LONG_THRESHOLD_DEFAULT),
                include_news=bool(body.get("include_news", True)),
                progress_callback=cb,
            ),
        )

    def start_live_scan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._start_async_job(
            "Scanning top liquid F&O universe...",
            lambda cb: scan_live_universe(
                self.store,
                self.research,
                strategy_focus=str(body.get("strategy_focus") or "auto"),
                threshold=float(body.get("threshold") if body.get("threshold") is not None else LONG_THRESHOLD_DEFAULT),
                include_news=bool(body.get("include_news", True)),
                top_limit=int(body.get("top_limit") or 40),
                progress_callback=cb,
            ),
        )

    def start_backtest(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._start_async_job(
            "Starting 2021–2026 validation...",
            lambda cb: self.backtester.run_validation(
                scope=str(body.get("scope") or "nifty50"),
                symbol=str(body.get("symbol") or "NIFTY"),
                from_month=str(body.get("from_month") or "2021-06"),
                to_month=str(body.get("to_month") or "2026-11"),
                lots=int(body.get("lots") or 1),
                strategy_mode=str(body.get("strategy_mode") or "long"),
                exit_mode=str(body.get("exit_mode") or "dynamic"),
                progress_callback=cb,
            ),
        )

    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        released = False
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            snap = dict(job)
            if job.get("status") != "running" and "result" in job:
                job.pop("result", None)
                released = True
        if released:
            trim_heap()
        return snap


def make_handler(state: FlagshipSignalState):
    class RequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            full = os.path.abspath(os.path.join(STATIC_DIR, clean))
            if not full.startswith(STATIC_DIR) or not os.path.isfile(full):
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            ext = os.path.splitext(full)[1].lower()
            ctype = MIME_TYPES.get(ext, "application/octet-stream")
            with open(full, "rb") as f:
                data = f.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/meta":
                self._send_json(HTTPStatus.OK, state.get_meta())
                return
            if parsed.path in ("/api/signal_backtest_status", "/api/live_scan_status", "/api/live_analyze_status", "/api/refresh_sync_status"):
                qs = urllib.parse.parse_qs(parsed.query)
                job_id = (qs.get("job_id") or [""])[0]
                job = state.get_job_status(job_id)
                if job is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                else:
                    self._send_json(HTTPStatus.OK, job)
                return
            if parsed.path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
                return
            self._serve_static(parsed.path)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return

            try:
                if parsed.path == "/api/refresh":
                    self._send_json(HTTPStatus.OK, state.refresh())
                elif parsed.path == "/api/refresh_sync_start":
                    self._send_json(HTTPStatus.OK, state.start_refresh_sync(body))
                elif parsed.path == "/api/path":
                    new_path = str(body.get("bhav_dir") or "").strip()
                    if not new_path:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Path cannot be empty."})
                        return
                    self._send_json(HTTPStatus.OK, state.set_path(new_path))
                elif parsed.path == "/api/live_analyze":
                    res = state.analyze_live(body)
                    self._send_json(HTTPStatus.BAD_REQUEST if "error" in res else HTTPStatus.OK, res)
                elif parsed.path == "/api/live_analyze_start":
                    self._send_json(HTTPStatus.OK, state.start_live_analyze(body))
                elif parsed.path == "/api/live_scan_start":
                    self._send_json(HTTPStatus.OK, state.start_live_scan(body))
                elif parsed.path == "/api/signal_backtest_start":
                    self._send_json(HTTPStatus.OK, state.start_backtest(body))
                elif parsed.path == "/api/export_excel":
                    xlsx = build_signal_excel_workbook(body)
                    strat = re.sub(r"[^a-z0-9]+", "_", str(body.get("strategy_mode") or "signal")).strip("_")
                    fname = f"signal_validation_{strat}.xlsx"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(xlsx)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(xlsx)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return RequestHandler


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def resolve_default_bhav_dir(cli_path: str | None) -> str:
    if cli_path:
        return cli_path if os.path.isabs(cli_path) else os.path.abspath(cli_path)
    candidate = os.path.join(BASE_DIR, DEFAULT_BHAV_REL)
    return candidate if os.path.isdir(candidate) else os.path.abspath(DEFAULT_BHAV_REL)


def main() -> None:
    parser = argparse.ArgumentParser(description="Straddle Signal Engine & Validation App (Sibling to V3.1)")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    parser.add_argument("--port", type=int, default=8770, help="Server port (default: 8770)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    state = FlagshipSignalState(bhav_dir)
    meta = state.get_meta()
    state.start_prewarm()

    server = _ReusableHTTPServer(("127.0.0.1", args.port), make_handler(state))
    url = f"http://127.0.0.1:{args.port}"
    print(f"Straddle Signal Engine running at {url}")
    print(f"Bhavcopy path: {meta['bhav_dir']} ({meta['total_files']} trading days)")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()


if __name__ == "__main__":
    main()
