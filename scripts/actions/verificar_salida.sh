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
# Solo Chrome/Google Flow necesita salir por la casa. Telegram, Claude (Anthropic) y el túnel de la
# pantalla remota salen directo desde GitHub: por los datos del Android se caían o tardaban muchísimo.
for red in 149.154.160.0/20 91.108.4.0/22 91.108.8.0/22 91.108.12.0/22 91.108.16.0/22 91.108.56.0/22 \
           160.79.104.0/21 198.41.192.0/20; do
  sudo ip rule add to "$red" lookup main priority 5200 2>/dev/null || true
done
echo "ok=true" >> "$SALIDA"
