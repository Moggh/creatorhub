#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-/dev/null}"

CONFIG_PATH="${CREATORHUB_CONFIG_PATH:-/app/data/config.yaml}"
HOST="${CREATORHUB_HOST:-0.0.0.0}"
PORT="${CREATORHUB_PORT:-8000}"
VNC_RES="${VNC_RESOLUTION:-1280x800x24}"
NOVNC_PORT="${NOVNC_PORT:-6080}"
ENABLE_NOVNC_LOWER="$(printf '%s' "${ENABLE_NOVNC:-true}" | tr '[:upper:]' '[:lower:]')"
ALLOW_REMOTE_LOWER="$(printf '%s' "${CREATORHUB_ALLOW_REMOTE:-0}" | tr '[:upper:]' '[:lower:]')"

mkdir -p "$(dirname "$CONFIG_PATH")" /app/data /app/logs /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix || true

if [ ! -f "$CONFIG_PATH" ]; then
    cp /app/config.example.yaml "$CONFIG_PATH"
    echo "[CreatorHub] Initialized default config at $CONFIG_PATH"
fi

# Clean up any stale X11 lock files from an unclean previous exit
DISPLAY_NUM="${DISPLAY#:}"
rm -f "/tmp/.X${DISPLAY_NUM}-lock" "/tmp/.X11-unix/X${DISPLAY_NUM}"

# Clean up stale Chromium profile locks left over from previous container runs/hostnames
if [ -d /app/data/profiles ]; then
    find /app/data/profiles -maxdepth 3 \
        \( -name "SingletonLock" -o -name "SingletonSocket" -o -name "SingletonCookie" -o -name ".creatorhub-cdp-owner.json" \) \
        -delete 2>/dev/null || true
fi

PIDS=()

cleanup() {
    echo "[CreatorHub] Shutting down..."
    for (( idx=${#PIDS[@]}-1 ; idx>=0 ; idx-- )); do
        pid="${PIDS[idx]}"
        if kill -0 "$pid" 2>/dev/null; then
            kill -TERM "$pid" 2>/dev/null || true
        fi
    done
    wait 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT

# 1. Start virtual X11 display (required for headed Chrome / XHS QR login & verification)
echo "[CreatorHub] Starting Xvfb on ${DISPLAY} (${VNC_RES})..."
Xvfb "$DISPLAY" -screen 0 "$VNC_RES" -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &
PIDS+=($!)

for _ in $(seq 1 50); do
    if [ -S "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
        break
    fi
    sleep 0.2
done

if [ ! -S "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
    echo "[CreatorHub] ERROR: Xvfb failed to start. Log:" >&2
    cat /tmp/xvfb.log >&2 || true
    exit 1
fi

# 2. Start lightweight window manager so Chrome windows behave cleanly
fluxbox >/tmp/fluxbox.log 2>&1 &
PIDS+=($!)

# 3. Optional noVNC remote desktop (for scanning QR codes & solving captchas)
if [ "$ENABLE_NOVNC_LOWER" = "1" ] || [ "$ENABLE_NOVNC_LOWER" = "true" ] || [ "$ENABLE_NOVNC_LOWER" = "yes" ] || [ "$ENABLE_NOVNC_LOWER" = "on" ]; then
    VNC_PASS="${VNC_PASSWORD:-${CREATORHUB_AUTH_PASS:-}}"
    VNC_AUTH_ARGS=()
    if [ -n "$VNC_PASS" ]; then
        x11vnc -storepasswd "$VNC_PASS" /tmp/vncpass >/dev/null 2>&1
        chmod 600 /tmp/vncpass
        VNC_AUTH_ARGS=(-rfbauth /tmp/vncpass)
        echo "[CreatorHub] Starting x11vnc + noVNC on port ${NOVNC_PORT} (password protected)"
    else
        VNC_AUTH_ARGS=(-nopw)
        echo "[CreatorHub] WARNING: Starting noVNC on port ${NOVNC_PORT} WITHOUT password! Set VNC_PASSWORD or CREATORHUB_AUTH_PASS." >&2
    fi

    x11vnc \
        -display "$DISPLAY" \
        -listen 127.0.0.1 \
        -rfbport 5900 \
        -forever \
        -shared \
        -noxdamage \
        "${VNC_AUTH_ARGS[@]}" \
        >/tmp/x11vnc.log 2>&1 &
    PIDS+=($!)

    websockify --web=/usr/share/novnc "$NOVNC_PORT" 127.0.0.1:5900 >/tmp/websockify.log 2>&1 &
    PIDS+=($!)
fi

if [ "$ALLOW_REMOTE_LOWER" = "1" ] || [ "$ALLOW_REMOTE_LOWER" = "true" ] || [ "$ALLOW_REMOTE_LOWER" = "yes" ] || [ "$ALLOW_REMOTE_LOWER" = "on" ]; then
    if [ -n "${CREATORHUB_AUTH_PASS:-}" ]; then
        echo "[CreatorHub] Remote access enabled with HTTP Basic Auth (user: ${CREATORHUB_AUTH_USER:-admin})"
    else
        echo "[CreatorHub] WARNING: CREATORHUB_ALLOW_REMOTE is enabled WITHOUT CREATORHUB_AUTH_PASS! Protect port ${PORT} with a reverse proxy or VPN." >&2
    fi
fi

# 4. Launch CreatorHub ASGI server (single worker required by SQLite + in-process scheduler)
echo "[CreatorHub] Starting uvicorn on ${HOST}:${PORT} (config: ${CONFIG_PATH})..."
python -m uvicorn app.main:app \
    --host "$HOST" \
    --port "$PORT" \
    --proxy-headers \
    --forwarded-allow-ips='*' \
    --no-access-log &
UVICORN_PID=$!
PIDS+=($UVICORN_PID)

wait "$UVICORN_PID"
