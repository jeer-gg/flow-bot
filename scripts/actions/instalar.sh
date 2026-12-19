#!/bin/bash
# Instala lo necesario en la máquina de GitHub (se hace antes de Tailscale: va más rápido).
set -euo pipefail
pip install -q -r requirements.txt
sudo apt-get update -q
sudo apt-get install -y -q ffmpeg fonts-dejavu-core xvfb
# siempre: si la sesión se cerró, "correr" abre el login remoto solo
sudo apt-get install -y -q tigervnc-standalone-server tigervnc-tools novnc websockify
curl -fsSL -o /tmp/cloudflared.deb \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
sudo dpkg -i /tmp/cloudflared.deb
# Chrome normal (no el de pruebas): Google confía más en él para iniciar sesión
command -v google-chrome >/dev/null || { echo "::error::No hay google-chrome en la máquina"; exit 1; }
google-chrome --version
cat > config.yaml <<CFG
navegador:
  ejecutable: "$(command -v google-chrome)"
CFG
