#!/bin/bash
# Starts the kiosk browser and makes sure the page really loaded.
# After boot the first tab can stay blank. Restart the whole browser then:
# a tab opened via CDP /json/new would be a normal window (address bar and
# taskbar visible) instead of kiosk mode.
URL=http://127.0.0.1:8000/
ATTEMPTS=3

if pgrep -x chromium >/dev/null 2>&1; then
  echo "Chromium already running, exiting"
  exit 0
fi

for _ in $(seq 1 60); do
  curl -sf -m 5 "$URL" >/dev/null 2>&1 && break
  sleep 1
done

loaded() {
  curl -s -m 3 http://127.0.0.1:9222/json/list 2>/dev/null | grep -q '"title": ".*Presency'
}

for attempt in $(seq 1 "$ATTEMPTS"); do
  chromium --kiosk --start-fullscreen --ozone-platform=wayland --remote-debugging-port=9222 --remote-allow-origins=http://127.0.0.1:9222 --noerrdialogs --disable-infobars --disable-session-crashed-bubble --incognito --no-first-run --no-default-browser-check --disable-pinch --overscroll-history-navigation=0 --disable-features=Translate,WaylandWindowDecorations --user-data-dir=/home/pi/.config/presency-kiosk "$URL" &
  CHROMIUM_PID=$!

  for _ in $(seq 1 60); do
    loaded && break
    sleep 1
  done

  if loaded || [ "$attempt" -eq "$ATTEMPTS" ]; then
    break
  fi
  echo "page not loaded, restarting chromium (attempt $attempt)"
  kill "$CHROMIUM_PID" 2>/dev/null
  wait "$CHROMIUM_PID" 2>/dev/null
  sleep 3
done

wait "$CHROMIUM_PID"
