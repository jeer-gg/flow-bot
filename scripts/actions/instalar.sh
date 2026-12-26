#!/bin/bash
# Instala lo necesario en la máquina de GitHub (se hace antes de Tailscale: va más rápido).
set -euo pipefail
pip install -q -r requirements.txt
# 25 dic: el espejo de Ubuntu tardó 27 min; con reintentos y tiempo máximo por descarga se recupera antes
APT="-o Acquire::Retries=4 -o Acquire::http::Timeout=25 -o Acquire::https::Timeout=25"
sudo apt-get $APT update -q
# siempre: si la sesión se cerró, "correr" abre el login remoto solo
sudo apt-get $APT install -y -q ffmpeg fonts-dejavu-core xvfb \
  tigervnc-standalone-server tigervnc-tools novnc websockify
curl -fsSL -o /tmp/cloudflared.deb \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
sudo dpkg -i /tmp/cloudflared.deb
# Claude Code aquí (antes de Tailscale): por los datos móviles del Android tardaba 25 min y fallaba
npm install -g @anthropic-ai/claude-code >/dev/null 2>&1 || sudo npm install -g @anthropic-ai/claude-code >/dev/null 2>&1 \
  || echo "::warning::No pude instalar Claude Code (escribirá Gemini)"
# Que Chrome NO se conecte a la cuenta de Google (sin sincronizar): la sesión queda solo
# en las cookies de la página, que es lo que se guarda y se lleva a la siguiente corrida.
sudo mkdir -p /etc/opt/chrome/policies/managed
echo '{"BrowserSignin": 0, "SyncDisabled": true, "PasswordManagerEnabled": false}' \
  | sudo tee /etc/opt/chrome/policies/managed/flowbot.json >/dev/null
# Chrome normal (no el de pruebas): Google confía más en él para iniciar sesión
command -v google-chrome >/dev/null || { echo "::error::No hay google-chrome en la máquina"; exit 1; }
google-chrome --version
cat > config.yaml <<CFG
navegador:
  ejecutable: "$(command -v google-chrome)"
CFG

# 26 dic: skills de guion (drama-writer y screenwriting-skills, MIT) para el Claude del bot
mkdir -p "$HOME/.claude/skills"
cp -r skills/drama-writer "$HOME/.claude/skills/" 2>/dev/null || true
for s in skills/screenwriting/*/; do cp -r "$s" "$HOME/.claude/skills/" 2>/dev/null || true; done
