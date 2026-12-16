#!/bin/bash
# "explorar" dentro de Debian, con la pantalla virtual prendida.
cd "$(dirname "$0")/.." || exit 1
source scripts/pantalla.sh
trap apagar_pantalla EXIT
.venv/bin/python -m flowbot explorar
