#!/bin/bash
# Prende la pantalla virtual (VNC) en :1 si no está prendida. Se usa con "source".
# Solo escucha en el propio teléfono (localhost), así que no necesita contraseña.
export DISPLAY=:1
FLOWBOT_VNC_PID=""
if ! pgrep -f "Xvnc :1" >/dev/null; then
  rm -f /tmp/.X1-lock /tmp/.X11-unix/X1
  Xvnc :1 -geometry 1280x900 -depth 24 -SecurityTypes None -localhost yes -rfbport 5901 \
    >/tmp/xvnc.log 2>&1 &
  FLOWBOT_VNC_PID=$!
  for _ in $(seq 1 20); do [ -e /tmp/.X11-unix/X1 ] && break; sleep 0.5; done
fi
apagar_pantalla() { [ -n "$FLOWBOT_VNC_PID" ] && kill "$FLOWBOT_VNC_PID" 2>/dev/null || true; }
