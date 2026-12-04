"""V3.1 Straddle Strategy Lab Server (V3 + Multi-Strategy Combiner & Net Profit/Loss Analytics).

Leaves app_v3.py & backtester_v3.py untouched.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
import json
import os
import re
import threading
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

from backtester_v3_1 import (
    V3_1_PRESETS,
    V3_1_SL_MULTIPLIERS,
    _trim_heap,
    leg_signature,
    normalize_leg_spec,
    run_v3_1_backtest,
    run_v3_1_batch_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import DEFAULT_CACHE_DB, PersistentCache, make_backtest_cache_key
from excel_export_v3_1 import build_v3_1_excel_workbook


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static_v3_1")
DEFAULT_BHAV_REL = "nse_fo_bhavcopy"
SHOW_IV_DETAILS = False

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class AppStateV3_1:
    """Thread-safe container for V3.1 single & multi-strategy backtester with persistent cache."""

    def __init__(self, initial_path: str, cache_db_path: str = DEFAULT_CACHE_DB, show_iv_details: bool = SHOW_IV_DETAILS):
        self._lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self.show_iv_details = bool(show_iv_details)
        self.cache = PersistentCache(cache_db_path)
        self.store = BhavcopyStore(initial_path, cache=self.cache, max_days_in_ram=1)
        self._result_cache: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def refresh_if_needed(self) -> None:
        """Re-scan Bhavcopy directory if new files/months were added on disk."""
        with self._scan_lock:
            with self._lock:
                store = self.store
                old_sig = store.index.dir_sig if store.index else ""
            if not os.path.isdir(store.root_path):
                return
            idx = store.scan()
            if idx.dir_sig != old_sig:
                with self._lock:
                    self._result_cache.clear()

    def set_path(self, new_path: str) -> Dict[str, Any]:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache, max_days_in_ram=1)
        with self._lock:
            self.store = new_store
            self._result_cache.clear()
        _trim_heap()
        return self.get_meta()

    def get_meta(self) -> Dict[str, Any]:
        self.refresh_if_needed()
        with self._lock:
            store = self.store
        idx = store.index
        if not idx:
            return {"bhav_dir": store.root_path, "total_files": 0, "months": [], "symbols": [], "dates": [], "presets": V3_1_PRESETS, "sl_multipliers": V3_1_SL_MULTIPLIERS, "show_iv_details": self.show_iv_details}
        return {
            "bhav_dir": idx.root_path,
            "total_files": idx.total_files,
            "months": idx.months,
            "symbols": idx.symbols,
            "dates": sorted(idx.files_by_date.keys()),
            "presets": V3_1_PRESETS,
            "sl_multipliers": V3_1_SL_MULTIPLIERS,
            "show_iv_details": self.show_iv_details,
        }

    def _prepare_backtest(self, params: Dict[str, Any]):
        self.refresh_if_needed()
        with self._lock:
            store = self.store
        idx = store.index
        if not idx or not idx.months:
            return None, {"error": "No Bhavcopy files loaded."}

        scope = str(params.get("scope") or "single")
        symbol = str(params.get("symbol") or "NIFTY").strip().upper()
        from_month = str(params.get("from_month") or idx.months[0]["key"])
        to_month = str(params.get("to_month") or idx.months[-1]["key"])
        base_lots = max(1, int(params.get("lots") or 1))

        raw_legs = params.get("legs")
        if isinstance(raw_legs, list) and len(raw_legs) > 0:
            norm_legs: List[Dict[str, Any]] = [normalize_leg_spec(lg, i) for i, lg in enumerate(raw_legs)]
        else:
            norm_legs = [normalize_leg_spec(params, 0)]

        is_batch = (
            scope in ("nifty50", "all_stocks", "all")
            or symbol in ("ALL NIFTY 50", "ALL F&O STOCKS", "__NIFTY_50__", "__ALL_STOCKS__")
        )
        # If every leg explicitly chose a stock, treat as a cross-stock portfolio rather than batch-looping identical fixed legs
        if norm_legs and all(bool(lg.get("symbol")) for lg in norm_legs):
            is_batch = False
            effective_scope = "single"
            symbol = str(norm_legs[0]["symbol"])
        else:
            effective_scope = (
                scope
                if scope in ("nifty50", "all_stocks", "all")
                else ("nifty50" if ("NIFTY 50" in symbol or "NIFTY_50" in symbol) else ("all_stocks" if is_batch else "single"))
            )

        legs_sig = "|".join(leg_signature(lg) for lg in norm_legs)
        first = norm_legs[0]
        cache_params = {
            "scope": f"v3_1e_{effective_scope}",
            "symbol": f"v3_1e_{effective_scope}" if is_batch else f"v3_1e_{symbol}",
            "from_month": from_month,
            "to_month": to_month,
            "entry_day": first["entry_day"],
            "entry_date": f"n{len(norm_legs)}:{int(self.show_iv_details)}:{legs_sig}",
            "lots": base_lots,
            "sl_mult": first["sl_mult"],
            "sl_mode": first["sl_mode"],
        }
        cache_key = make_backtest_cache_key(idx.root_path, idx.dir_sig, cache_params)

        with self._lock:
            mem_hit = self._result_cache.get(cache_key)
        if mem_hit is not None:
            return None, {**mem_hit, "cached": True}

        disk_hit = self.cache.get_backtest(cache_key, idx.dir_sig)
        if disk_hit is not None:
            with self._lock:
                self._result_cache[cache_key] = disk_hit
            return None, {**disk_hit, "cached": True}

        kw = dict(
            legs=norm_legs,
            base_lots=base_lots,
            include_iv_metrics=self.show_iv_details,
        )
        return (store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw), None

    def _execute_prepared(self, spec, progress_callback: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
        store, idx, is_batch, effective_scope, symbol, from_month, to_month, cache_key, kw = spec
        if is_batch:
            result = run_v3_1_batch_backtest(
                store, effective_scope, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )
        else:
            result = run_v3_1_backtest(
                store, symbol, from_month, to_month,
                progress_callback=progress_callback, **kw,
            )

        if "error" not in result:
            with self._lock:
                self._result_cache[cache_key] = result
                self._result_cache.move_to_end(cache_key)
                while len(self._result_cache) > 2:
                    self._result_cache.popitem(last=False)
            self.cache.put_backtest(cache_key, idx.root_path, idx.dir_sig, result)

        _trim_heap()
        return {**result, "cached": False}

    def run_backtest(self, params: Dict[str, Any], progress_callback: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
        spec, quick = self._prepare_backtest(params)
        if quick is not None:
            return quick
        return self._execute_prepared(spec, progress_callback=progress_callback)

    def start_backtest_job(self, params: Dict[str, Any]) -> Dict[str, Any]:
        spec, quick = self._prepare_backtest(params)
        if quick is not None:
            if "error" in quick:
                return {"status": "error", "pct": 100, "error": quick["error"]}
            return {"status": "done", "pct": 100, "done": 1, "total": 1, "message": "Loaded from cache", "result": quick}

        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            # Prune finished jobs aggressively so large result payloads never pile up
            done_keys = [k for k, v in self._jobs.items() if v.get("status") != "running"]
            for k in done_keys[:-2]:
                self._jobs.pop(k, None)
            self._jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "pct": 0,
                "done": 0,
                "total": 1,
                "message": "Starting backtest...",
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
                res = self._execute_prepared(spec, progress_callback=_on_progress)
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
        return {"job_id": job_id, "status": "running", "pct": 0, "done": 0, "total": 1, "message": "Starting backtest..."}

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
            _trim_heap()
        return snap


def make_handler(state: AppStateV3_1):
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
            if parsed.path == "/api/backtest_status":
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

            if parsed.path == "/api/path":
                new_path = str(body.get("bhav_dir") or "").strip()
                if not new_path:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Path cannot be empty."})
                    return
                try:
                    self._send_json(HTTPStatus.OK, state.set_path(new_path))
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/api/backtest":
                try:
                    self._send_json(HTTPStatus.OK, state.run_backtest(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/api/backtest_start":
                try:
                    self._send_json(HTTPStatus.OK, state.start_backtest_job(body))
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if parsed.path == "/api/export_excel":
                try:
                    res = body.get("result")
                    if not res or "summary" not in res:
                        res = state.run_backtest(body)
                    if "error" in res:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": res["error"]})
                        return
                    xlsx_bytes = build_v3_1_excel_workbook(res, legs=body.get("legs"))
                    sm = res.get("summary") or {}
                    raw_sym = str(sm.get("symbol") or "backtest").lower()
                    safe_sym = re.sub(r"[^a-z0-9]+", "_", raw_sym).strip("_") or "backtest"
                    fname = f"straddle_v3_1_{safe_sym}_{sm.get('from_month', '')}_{sm.get('to_month', '')}.xlsx"
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(xlsx_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(xlsx_bytes)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})

    return RequestHandler


def resolve_default_bhav_dir(cli_path: str | None) -> str:
    if cli_path:
        return cli_path if os.path.isabs(cli_path) else os.path.abspath(cli_path)
    candidate = os.path.join(BASE_DIR, DEFAULT_BHAV_REL)
    if os.path.isdir(candidate):
        return candidate
    return os.path.abspath(DEFAULT_BHAV_REL)


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Straddle V3.1 Strategy Lab (Multi-Strategy Combiner)")
    parser.add_argument("bhav_path", nargs="?", default=None, help="Path to Bhavcopy folder (default: nse_fo_bhavcopy)")
    parser.add_argument("--bhav-dir", dest="bhav_dir", default=None, help="Path to Bhavcopy folder")
    parser.add_argument("--port", type=int, default=8769, help="Server port (default: 8769)")
    parser.add_argument("--show-iv", action="store_true", help="Enable IV, IVP, HV20, and Trend columns")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    bhav_dir = resolve_default_bhav_dir(args.bhav_dir or args.bhav_path)
    state = AppStateV3_1(bhav_dir, show_iv_details=(SHOW_IV_DETAILS or args.show_iv))
    meta = state.get_meta()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    url = f"http://127.0.0.1:{args.port}"
    print(f"Straddle V3.1 Strategy Lab running at {url}")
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
