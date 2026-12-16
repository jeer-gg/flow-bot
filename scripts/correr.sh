#!/bin/bash
# Corrida diaria (la llama cron). Dentro de Debian.
cd "$(dirname "$0")/.." || exit 1
source scripts/pantalla.sh
trap apagar_pantalla EXIT
echo "===== $(date) ====="
.venv/bin/python -m flowbot correr
