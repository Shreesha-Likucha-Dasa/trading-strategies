"""Shared HTTP routing, static serving, and environment helpers for all Trading Strategy apps."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
import json
import os
import threading
import uuid
from typing import Any, Callable, Dict, Optional, Tuple


MIME_TYPES: Dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


def normalize_base_path(raw: Optional[str]) -> str:
    """Normalize an optional URL subpath prefix (e.g. '/straddle-v3_1/' -> '/straddle-v3_1')."""
    if not raw:
        return ""
    cleaned = "/" + raw.strip().strip("/")
    return "" if cleaned == "/" else cleaned


def env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def resolve_bhav_dir(cli_path: Optional[str], default_rel: str, base_dir: str) -> str:
    """Resolve Bhavcopy folder from CLI arg, BHAV_DIR/BHAVCOPY_DIR env var, or repo default."""
    env_path = (os.environ.get("BHAV_DIR") or os.environ.get("BHAVCOPY_DIR") or "").strip() or None
    chosen = cli_path or env_path
    if chosen:
        return chosen if os.path.isabs(chosen) else os.path.abspath(chosen)
    candidate = os.path.join(base_dir, default_rel)
    if os.path.isdir(candidate):
        return candidate
    return os.path.abspath(default_rel)


def resolve_cache_db_path(
    default_db: str,
    env_names: Tuple[str, ...] = ("STRADDLE_CACHE_DB", "CACHE_DB"),
) -> str:
    """Resolve persistent SQLite cache path from env vars or default."""
    for name in env_names:
        raw = (os.environ.get(name) or "").strip()
        if raw:
            return raw if os.path.isabs(raw) else os.path.abspath(raw)
    return default_db


def strip_base_path(req_path: str, norm_base: str) -> Tuple[bool, str]:
    """Return (needs_trailing_slash_redirect, internal_route_path)."""
    if norm_base:
        if req_path == norm_base:
            return True, "/"
        if req_path.startswith(norm_base + "/"):
            return False, req_path[len(norm_base):]
    return False, req_path


def send_redirect(handler: BaseHTTPRequestHandler, location: str) -> None:
    handler.send_response(HTTPStatus.FOUND)
    handler.send_header("Location", location)
    handler.send_header("Content-Length", "0")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()


def send_json(handler: BaseHTTPRequestHandler, status: int, payload: Dict[str, Any]) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def serve_static_file(
    handler: BaseHTTPRequestHandler,
    static_dir: str,
    rel_path: str,
    cache_control: Optional[str] = "no-store",
) -> None:
    clean = rel_path.lstrip("/") or "index.html"
    full = os.path.abspath(os.path.join(static_dir, clean))
    if not full.startswith(static_dir + os.sep) or not os.path.isfile(full):
        handler.send_error(HTTPStatus.NOT_FOUND, "Not Found")
        return
    ext = os.path.splitext(full)[1].lower()
    ctype = MIME_TYPES.get(ext, "application/octet-stream")
    with open(full, "rb") as f:
        data = f.read()
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(data)))
    if cache_control:
        handler.send_header("Cache-Control", cache_control)
    handler.end_headers()
    handler.wfile.write(data)


def should_open_browser(no_browser_flag: bool) -> bool:
    running_under_pm2 = bool(os.environ.get("PM2_HOME") or os.environ.get("pm_id"))
    return not (no_browser_flag or env_bool("NO_BROWSER", False) or running_under_pm2)


def add_deploy_cli_args(parser: argparse.ArgumentParser, default_port: int) -> None:
    parser.add_argument(
        "--host",
        default=(os.environ.get("HOST") or "127.0.0.1"),
        help="Bind host (default: $HOST or 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=env_int("PORT", default_port),
        help=f"Server port (default: $PORT or {default_port})",
    )
    parser.add_argument(
        "--base-path",
        default=os.environ.get("BASE_PATH", ""),
        help="Optional URL base path prefix (default: $BASE_PATH)",
    )
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")


class AsyncJobTracker:
    """Thread-safe background job tracker shared across app servers."""

    def __init__(self, max_retained: int = 8) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._max_retained = max(2, int(max_retained))

    def start(
        self,
        init_msg: str,
        worker_fn: Callable[[Callable[[int, int, str], None]], Dict[str, Any]],
    ) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            done_keys = [k for k, v in self._jobs.items() if v.get("status") != "running"]
            for k in done_keys[: max(0, len(done_keys) - self._max_retained)]:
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

        def _runner() -> None:
            try:
                res = worker_fn(_on_progress)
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

        threading.Thread(target=_runner, daemon=True).start()
        return {
            "job_id": job_id,
            "status": "running",
            "pct": 0,
            "done": 0,
            "total": 100,
            "message": init_msg,
        }

    def get(self, job_id: str, pop_done_result: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            snap = dict(job)
            if pop_done_result and job.get("status") != "running" and "result" in job:
                job.pop("result", None)
            return snap


def resolve_download_params(body: Dict[str, Any], default_bhav_dir: str, base_dir: str) -> Tuple[str, Any, Any]:
    """Parse and validate target folder, start_date, and end_date from /api/download_bhavcopy_start body."""
    from datetime import date
    from bhav_downloader import parse_iso_date

    raw_dir = str(body.get("bhav_dir") or "").strip()
    if raw_dir:
        target_dir = raw_dir if os.path.isabs(raw_dir) else os.path.abspath(os.path.join(base_dir, raw_dir))
    else:
        target_dir = default_bhav_dir
    start_d = parse_iso_date(body.get("start_date"), "start_date")
    end_d = parse_iso_date(body.get("end_date"), "end_date")
    if start_d > date.today():
        raise ValueError(f"Start date ({start_d.isoformat()}) cannot be in the future.")
    if end_d < start_d:
        raise ValueError("End date must be on or after start date.")
    return target_dir, start_d, end_d


def execute_bhavcopy_download(
    target_dir: str,
    start_d: Any,
    end_d: Any,
    reload_fn: Callable[[str], Dict[str, Any]],
    *,
    downloader: Optional[Any] = None,
    polite_delay: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Download a date range into target_dir and reload app metadata."""
    from bhav_downloader import download_bhavcopy_range

    dl_res = download_bhavcopy_range(
        target_dir,
        start_d,
        end_d,
        downloader=downloader,
        polite_delay=polite_delay,
        progress_callback=progress_callback,
    )
    meta = reload_fn(target_dir)
    return {"download": dl_res, "meta": meta}
