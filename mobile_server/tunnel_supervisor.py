"""Supervises cloudflared quick tunnel (or named tunnel if CLOUDFLARE_TUNNEL_TOKEN is set)
and records the active HTTPS URL in mobile_server/tunnel_url.txt.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time

LAUNCHER_DIR = os.path.dirname(os.path.abspath(__file__))
TUNNEL_URL_FILE = os.path.join(LAUNCHER_DIR, "tunnel_url.txt")
TUNNEL_LOG_FILE = os.path.join(LAUNCHER_DIR, "cloudflared.log")
TRY_CF_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
IGNORED_HOSTS = {"https://api.trycloudflare.com", "https://www.trycloudflare.com"}


def main() -> None:
    cf_bin = sys.argv[1] if len(sys.argv) > 1 else "cloudflared"
    target_url = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8780"
    token = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN", "").strip()

    stop_flag = False
    current_proc: subprocess.Popen[str] | None = None

    def _handle_sig(*_a):
        nonlocal stop_flag
        stop_flag = True
        if current_proc is not None and current_proc.poll() is None:
            current_proc.terminate()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    while not stop_flag:
        if token:
            cmd = [cf_bin, "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4", "run", "--token", token]
        else:
            cmd = [cf_bin, "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4", "--url", target_url]

        try:
            with open(TUNNEL_LOG_FILE, "a", encoding="utf-8") as logf:
                logf.write(f"\n--- Starting cloudflared at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
                logf.flush()
                current_proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                assert current_proc.stdout is not None
                for line in current_proc.stdout:
                    logf.write(line)
                    logf.flush()
                    m = TRY_CF_RE.search(line)
                    if m and m.group(0) not in IGNORED_HOSTS:
                        url = m.group(0)
                        with open(TUNNEL_URL_FILE, "w", encoding="utf-8") as uf:
                            uf.write(url + "\n")
                current_proc.wait()
        except Exception as exc:
            with open(TUNNEL_LOG_FILE, "a", encoding="utf-8") as logf:
                logf.write(f"Supervisor error: {exc}\n")

        if stop_flag:
            break
        time.sleep(5)


if __name__ == "__main__":
    main()
