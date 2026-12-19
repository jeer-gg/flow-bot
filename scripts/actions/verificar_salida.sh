#!/bin/bash
# Antes de tocar Flow: confirma que el tráfico sale por el Android (IP de la casa).
# Si no, avisa por Telegram y termina sin gastar créditos.
IP_GITHUB="$1"
TS_RESULTADO="$2"
SALIDA="${GITHUB_OUTPUT:-/dev/stdout}"

fallo() {
  sudo tailscale set --exit-node= >/dev/null 2>&1 || true   # recuperar internet para avisar
  python -m flowbot.acciones avisar "flow-bot ($ACCION): $1 No gasté créditos. Cuando lo arregles, corre la acción otra vez."
  echo "::warning::$1"
  echo "ok=false" >> "$SALIDA"
  exit 0
}

[ "$TS_RESULTADO" = "success" ] || fallo "no pude conectar a Tailscale. Revisa TS_OAUTH_CLIENT_ID, TS_OAUTH_SECRET y la etiqueta tag:ci."
IP_CASA=""
for _ in 1 2 3; do
  IP_CASA="$(curl -fsS -m 20 https://api.ipify.org 2>/dev/null)" && break
  sleep 10
done
[ -n "$IP_CASA" ] || fallo "el Android no da salida a internet. ¿Está prendido, con WiFi y Tailscale en 'Run as exit node'?"
echo "::add-mask::$IP_CASA"   # la IP de tu casa no sale en los registros públicos
[ "$IP_CASA" != "$IP_GITHUB" ] || fallo "el tráfico no está saliendo por el Android (revisa TS_EXIT_NODE)."
# que aguante una descarga de verdad (los clips pesan unos MB)
if ! curl -fsS -m 60 -o /dev/null https://speed.cloudflare.com/__down?bytes=3000000; then
  fallo "el Android está conectado pero muy lento o inestable."
fi
echo "Saliendo por la casa."
echo "ok=true" >> "$SALIDA"
