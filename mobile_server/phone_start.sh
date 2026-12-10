#!/system/bin/sh
# Starts the lightweight launcher + cloudflared HTTPS tunnel on the Android phone.
set -eu

RUNTIME="/data/local/tmp/runtime/usr"
APP_DIR="/data/local/tmp/trading-strategies"
MS_DIR="$APP_DIR/mobile_server"
PY_BIN="$RUNTIME/bin/python3"
CF_BIN="$RUNTIME/bin/cloudflared"

export LD_LIBRARY_PATH="$RUNTIME/lib"
export PYTHONHOME="$RUNTIME"
export PATH="$RUNTIME/bin:/system/bin:/system/xbin"
export SSL_CERT_FILE="$RUNTIME/etc/tls/cert.pem"
export REQUESTS_CA_BUNDLE="$RUNTIME/etc/tls/cert.pem"
export TMPDIR="/data/local/tmp"
export PYTHONUNBUFFERED=1

sh "$MS_DIR/phone_stop.sh" >/dev/null 2>&1 || true

rm -f "$MS_DIR/tunnel_url.txt"
cd "$APP_DIR"

nohup "$PY_BIN" -u "$MS_DIR/launcher.py" \
  --host 0.0.0.0 \
  --port 8780 \
  --python-bin "$PY_BIN" \
  >"$MS_DIR/launcher.log" 2>&1 </dev/null &
echo $! > "$MS_DIR/launcher.pid"

nohup "$PY_BIN" -u "$MS_DIR/tunnel_supervisor.py" \
  "$CF_BIN" \
  "http://127.0.0.1:8780" \
  >"$MS_DIR/tunnel_sup.log" 2>&1 </dev/null &
echo $! > "$MS_DIR/tunnel_sup.pid"

echo "Started launcher PID=$(cat "$MS_DIR/launcher.pid") and tunnel supervisor PID=$(cat "$MS_DIR/tunnel_sup.pid")"
