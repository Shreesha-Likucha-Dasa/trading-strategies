"""Shared HTTP routing, static serving, and environment helpers for all Trading Strategy apps."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
import json
import os
from typing import Any, Dict, Optional, Tuple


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
