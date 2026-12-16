#!/bin/bash
# Se corre DENTRO de Debian (lo llama instalar.sh). Instala Chromium, ffmpeg, VNC y Python.
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip chromium ffmpeg fonts-dejavu-core \
  tigervnc-standalone-server xfonts-base procps nano

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

[ -f config.yaml ] || cp config.example.yaml config.yaml
[ -f .env ] || cp .env.example .env
mkdir -p /root/.flowbot

echo "Chromium: $(chromium --version 2>/dev/null || echo 'NO ENCONTRADO')"
echo "ffmpeg:   $(ffmpeg -version 2>/dev/null | head -1 || echo 'NO ENCONTRADO')"
