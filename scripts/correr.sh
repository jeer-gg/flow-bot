#!/bin/bash
# Corrida diaria (la llama cron). Dentro de Debian.
cd "$(dirname "$0")/.." || exit 1
source scripts/pantalla.sh
trap apagar_pantalla EXIT
echo "===== $(date) ====="
# se actualiza solo: si se ajustan los selectores en GitHub, llegan aquí sin tocar nada
git pull --ff-only -q 2>/dev/null && .venv/bin/pip install -q -r requirements.txt 2>/dev/null || true
.venv/bin/python -m flowbot correr
