#!/bin/bash
# Corre la acción elegida. Códigos de flowbot: 0 ok, 1 error, 2 sesión cerrada (ya avisó), 3 ocupado.
set -uo pipefail
PANTALLA=(xvfb-run -a -s "-screen 0 1280x900x24")
case "${ACCION:-correr}" in
  correr|explorar|sesion) "${PANTALLA[@]}" python -m flowbot "$ACCION" ;;
  login) python -m flowbot.acciones login ;;
  *) echo "Acción desconocida: $ACCION"; exit 1 ;;
esac
codigo=$?
[ "$codigo" -eq 1 ] && exit 1
exit 0
