#!/usr/bin/env bash
# Launch the Personal Browser AI Agent Web Chat Interface inside the SAME Edge/Chrome
# browser instance that the agent controls via CDP (Single-Browser Unified Flow).
# Works in Git Bash (Windows), WSL, macOS, and Linux.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST="127.0.0.1"
PORT="${WEB_PORT:-8000}"

# 1. Locate Python inside .venv (Windows or Unix layout)
if [[ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/Scripts/python.exe"
elif [[ -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
else
  echo "Error: Virtual environment not found in $SCRIPT_DIR/.venv" >&2
  echo "Create it with: python -m venv .venv && pip install -r requirements.txt" >&2
  exit 1
fi

# 2. Generate a cryptographically random per-launch session token
SESSION_TOKEN="$("$PYTHON_BIN" -c "import secrets; print(secrets.token_urlsafe(32))")"
LAUNCH_URL="http://${HOST}:${PORT}/?token=${SESSION_TOKEN}"

# 3. Start web_server.py strictly on 127.0.0.1 in the background and clean up on exit
"$PYTHON_BIN" "$SCRIPT_DIR/web_server.py" \
  --host "$HOST" \
  --port "$PORT" \
  --token "$SESSION_TOKEN" \
  --no-browser &
SERVER_PID=$!

cleanup() {
  if kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

# 4. Wait until http://127.0.0.1:<PORT>/ responds
echo "Starting Personal Browser AI Agent Web UI on http://${HOST}:${PORT} ..."
READY=0
for _ in $(seq 1 40); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "Error: web_server.py exited unexpectedly." >&2
    exit 1
  fi
  if "$PYTHON_BIN" -c "import urllib.request; urllib.request.urlopen('http://${HOST}:${PORT}/', timeout=1)" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 0.25
done

if [[ "$READY" -ne 1 ]]; then
  echo "Error: Timed out waiting for http://${HOST}:${PORT}/ to start." >&2
  exit 1
fi

# 5. Open the Web UI inside the agent's SAME Edge/Chrome browser (reusing CDP port & profile dir)
#    and trigger CDP attach so there is only ONE browser window.
echo "Opening Web UI in unified agent browser: $LAUNCH_URL"
"$PYTHON_BIN" - "$LAUNCH_URL" "$HOST" "$PORT" "$SESSION_TOKEN" <<'PYEOF'
import json, sys, time, urllib.request
from config import load_settings
from browser import _is_cdp_http_ready
from web_server import open_web_ui_in_agent_browser

launch_url, host, port, token = sys.argv[1:5]
settings = load_settings()
ok, desc = open_web_ui_in_agent_browser(launch_url, settings)
print(f"Unified browser: {desc}")

# Wait briefly for CDP to respond, then ask web_server.py to attach to this exact browser window
for _ in range(25):
    if _is_cdp_http_ready(settings.cdp_port, timeout=0.5):
        req = urllib.request.Request(
            f"http://{host}:{port}/api/browser/connect",
            data=json.dumps({"mode": "attach", "cdp_port": settings.cdp_port}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "X-Session-Token": token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15):
                print(f"Attached agent to unified browser via CDP :{settings.cdp_port}")
        except Exception as exc:
            print(f"Note: Auto-attach deferred ({exc}); click Connect in UI if needed.")
        break
    time.sleep(0.25)
PYEOF

echo "Web UI is running in your unified agent browser. Press Ctrl+C in this window to stop."
wait "$SERVER_PID"
