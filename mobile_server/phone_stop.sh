#!/system/bin/sh
APP_DIR="/data/local/tmp/trading-strategies"
MS_DIR="$APP_DIR/mobile_server"

for pf in "$MS_DIR/tunnel_sup.pid" "$MS_DIR/launcher.pid"; do
  if [ -f "$pf" ]; then
    pid=$(cat "$pf" 2>/dev/null || true)
    if [ -n "$pid" ]; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$pf"
  fi
done

pkill -f "mobile_server/launcher.py" 2>/dev/null || true
pkill -f "mobile_server/tunnel_supervisor.py" 2>/dev/null || true
pkill -f "cloudflared tunnel" 2>/dev/null || true
pkill -f "app_v3_1.py" 2>/dev/null || true
pkill -f "signal_app.py" 2>/dev/null || true
echo "Stopped all mobile server processes."
