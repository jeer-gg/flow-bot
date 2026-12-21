#!/bin/bash
# Baja o sube el estado cifrado del bot (sesión de Google, historial, episodio a medias).
#   estado.sh bajar   -> antes de correr
#   estado.sh subir   -> al terminar (aunque haya fallado)
# Se guarda en la rama "estado" del repositorio como un solo archivo cifrado con ESTADO_CLAVE.
set -euo pipefail

ACCION="${1:?uso: estado.sh bajar|subir}"
DIR="${FLOWBOT_HOME:-$HOME/.flowbot}"
RAMA="${ESTADO_RAMA:-estado}"
: "${ESTADO_CLAVE:?Falta el secreto ESTADO_CLAVE}"
if [ -n "${ESTADO_REMOTO:-}" ]; then
  REMOTO="$ESTADO_REMOTO"
else
  REMOTO="https://x-access-token:${GITHUB_TOKEN:?}@github.com/${GITHUB_REPOSITORY:?}.git"
fi
RAIZ_REPO="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
MARCA="$DIR/.estado_bajado"

cifrar()    { openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:ESTADO_CLAVE "$@"; }

case "$ACCION" in
  bajar)
    mkdir -p "$DIR"
    rm -f "$MARCA"
    if ! git ls-remote --exit-code --heads "$REMOTO" "$RAMA" >/dev/null 2>&1; then
      echo "No hay estado guardado todavía (primera corrida)."
      echo nuevo > "$MARCA"
      exit 0
    fi
    git -C "$TMP" init -q
    git -C "$TMP" fetch -q --depth 1 "$REMOTO" "$RAMA"
    if git -C "$TMP" cat-file -e FETCH_HEAD:estado.enc 2>/dev/null; then
      git -C "$TMP" show FETCH_HEAD:estado.enc > "$TMP/estado.enc"
    else   # guardado en pedazos (varias cuentas = estado grande)
      : > "$TMP/estado.enc"
      for parte in $(git -C "$TMP" ls-tree --name-only FETCH_HEAD | grep '^estado\.enc\.parte-' | sort); do
        git -C "$TMP" show "FETCH_HEAD:$parte" >> "$TMP/estado.enc"
      done
    fi
    if ! cifrar -d -in "$TMP/estado.enc" -out "$TMP/estado.tgz" 2>/dev/null; then
      echo "ERROR: ESTADO_CLAVE no coincide con la del estado guardado. No se toca nada."
      exit 1
    fi
    tar -xzf "$TMP/estado.tgz" -C "$DIR"
    echo bajado > "$MARCA"
    echo "Estado restaurado ($(du -sh "$TMP/estado.tgz" | cut -f1))."
    ;;
  subir)
    # Si no se pudo bajar (clave mala, error de red), NO se sube: borraría la sesión buena.
    if [ ! -f "$MARCA" ]; then
      echo "No subo el estado: no se restauró al inicio."
      exit 1
    fi
    python3 "$RAIZ_REPO/flowbot/estado.py" "$DIR" > "$TMP/lista.txt"
    tar -czf "$TMP/estado.tgz" -C "$DIR" -T "$TMP/lista.txt"
    cifrar -in "$TMP/estado.tgz" -out "$TMP/estado.enc"
    mkdir "$TMP/rama"
    # en pedazos de 45 MB: GitHub no acepta archivos de más de 100 MB (con muchas cuentas el estado crece)
    split -b 45m -d -a 3 "$TMP/estado.enc" "$TMP/rama/estado.enc.parte-"
    printf 'Estado cifrado de flow-bot. No editar.\n' > "$TMP/rama/LEEME.txt"
    git -C "$TMP/rama" init -q -b "$RAMA"
    git -C "$TMP/rama" add -A
    git -C "$TMP/rama" -c user.name=flow-bot -c user.email=flow-bot@users.noreply.github.com \
      commit -q -m "estado $(date -u +%Y-%m-%dT%H:%MZ)"
    # una sola versión (force push): el historial no crece
    git -C "$TMP/rama" push -q -f "$REMOTO" "$RAMA"
    echo "Estado guardado ($(wc -l < "$TMP/lista.txt") archivos, $(du -sh "$TMP/estado.enc" | cut -f1))."
    ;;
  *) echo "uso: estado.sh bajar|subir"; exit 2 ;;
esac
