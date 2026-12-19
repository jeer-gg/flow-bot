#!/bin/bash
# Revisa que estén todos los secretos (sin imprimir sus valores).
faltan=()
for s in TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID GEMINI_API_KEY ESTADO_CLAVE TS_OAUTH_CLIENT_ID TS_OAUTH_SECRET TS_EXIT_NODE; do
  [ -n "${!s:-}" ] || faltan+=("$s")
done
if [ ${#faltan[@]} -gt 0 ]; then
  echo "::error::Faltan secretos en Settings > Secrets and variables > Actions: ${faltan[*]}"
  exit 1
fi
if [ ${#ESTADO_CLAVE} -lt 20 ]; then
  echo "::error::ESTADO_CLAVE es muy corta: usa al menos 20 caracteres."
  exit 1
fi
echo "Secretos completos."
