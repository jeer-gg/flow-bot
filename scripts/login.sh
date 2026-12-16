#!/bin/bash
# Abre Chromium NORMAL (sin automatizar, así Google no lo bloquea) con el perfil del bot,
# para que inicies sesión una vez. Dentro de Debian.
cd "$(dirname "$0")/.." || exit 1
source scripts/pantalla.sh
trap apagar_pantalla EXIT

PERFIL=$(.venv/bin/python -c "from flowbot.config import cargar; print(cargar()['navegador']['perfil'])" 2>/dev/null \
  || echo /root/.flowbot/perfil-chromium)
mkdir -p "$PERFIL"
pkill -f "user-data-dir=$PERFIL" 2>/dev/null || true
rm -f "$PERFIL/SingletonLock"

cat <<EOF

1. Abre la app AVNC (o cualquier visor VNC) y conéctate a:  localhost:5901
2. Verás Chromium con Flow. Inicia sesión con la cuenta SECUNDARIA de Google.
3. Cuando veas tus proyectos de Flow, vuelve aquí y presiona Enter.

EOF
chromium --no-sandbox --password-store=basic --no-first-run --no-default-browser-check \
  --disable-dev-shm-usage --user-data-dir="$PERFIL" --window-size=1280,900 --window-position=0,0 \
  "https://labs.google/fx/tools/flow" >/tmp/chromium-login.log 2>&1 &
CHROME_PID=$!
read -r -p "Presiona Enter cuando hayas iniciado sesión... "
kill "$CHROME_PID" 2>/dev/null || true
sleep 2
echo "Revisando la sesión..."
.venv/bin/python -m flowbot sesion
