#!/bin/bash
# =====================================================================
#  flow-bot en Oracle Cloud (Ubuntu 24.04, Ampere ARM, plan gratis)
#
#  Pega TODO este archivo en "Show advanced options > Management >
#  Initialization script > Paste cloud-init script" al crear la instancia.
#  Antes, rellena estas 3 claves. No hace falta nada más: al terminar
#  (unos 15 minutos) te llega un mensaje a Telegram.
# =====================================================================
TELEGRAM_BOT_TOKEN="PEGA_AQUI_EL_TOKEN_DE_BOTFATHER"
TELEGRAM_CHAT_ID="PEGA_AQUI_TU_CHAT_ID"
GEMINI_API_KEY="PEGA_AQUI_TU_CLAVE_DE_AISTUDIO"
HORA=10            # hora diaria del episodio (0-23)
MINUTO=17
ZONA="America/Santo_Domingo"
REPO="${FLOWBOT_REPO:-https://github.com/jeer-gg/flow-bot.git}"
# =====================================================================

USUARIO="${FLOWBOT_USUARIO:-ubuntu}"
CASA="/home/$USUARIO"
DIR="$CASA/flow-bot"
LOG=/var/log/flowbot-instalacion.log
exec > >(tee -a "$LOG") 2>&1
set -euo pipefail

avisar() {
  curl -fsS -m 20 "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/sendMessage" \
    --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" --data-urlencode "text=$1" >/dev/null || true
}
trap 'avisar "flow-bot: la instalación en Oracle falló en la línea $LINENO. Detalles en $LOG"' ERR

case "$TELEGRAM_BOT_TOKEN$TELEGRAM_CHAT_ID$GEMINI_API_KEY" in
  *PEGA_AQUI*) echo "Faltan las claves al inicio del script"; exit 1 ;;
esac

echo "== Zona horaria y memoria de intercambio =="
timedatectl set-timezone "$ZONA" 2>/dev/null || ln -sf "/usr/share/zoneinfo/$ZONA" /etc/localtime
if ! grep -q /swapfile < <(swapon --show 2>/dev/null); then
  if fallocate -l 4G /swapfile 2>/dev/null && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile; then
    grep -q /swapfile /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
  else
    rm -f /swapfile; echo "(sin swap: no se pudo crear, se sigue igual)"
  fi
fi

echo "== Paquetes =="
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y git curl python3-venv python3-pip ffmpeg fonts-dejavu-core xfonts-base \
  tigervnc-standalone-server tigervnc-tools novnc websockify

echo "== cloudflared (túnel temporal para iniciar sesión desde el iPhone) =="
if ! command -v cloudflared >/dev/null; then
  ARCH=$(dpkg --print-architecture)
  curl -fsSL -o /tmp/cloudflared.deb \
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$ARCH.deb"
  dpkg -i /tmp/cloudflared.deb
fi

echo "== Bot =="
id "$USUARIO" >/dev/null 2>&1 || useradd -m -s /bin/bash "$USUARIO"
if [ -d "$DIR/.git" ]; then
  sudo -u "$USUARIO" git -C "$DIR" pull --ff-only
else
  sudo -u "$USUARIO" git clone "$REPO" "$DIR"
fi
sudo -u "$USUARIO" python3 -m venv "$DIR/.venv"
sudo -u "$USUARIO" "$DIR/.venv/bin/pip" install -q --upgrade pip
sudo -u "$USUARIO" "$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
"$DIR/.venv/bin/playwright" install-deps chromium
sudo -u "$USUARIO" "$DIR/.venv/bin/playwright" install chromium

umask 077
cat > "$DIR/.env" <<EOF
TELEGRAM_BOT_TOKEN=$TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID=$TELEGRAM_CHAT_ID
GEMINI_API_KEY=$GEMINI_API_KEY
EOF
umask 022
[ -f "$DIR/config.yaml" ] || cat > "$DIR/config.yaml" <<'EOF'
# Lo que no está aquí se toma de config.example.yaml
navegador:
  ejecutable: ""   # en Oracle se usa el Chromium que instala Playwright
EOF
chown "$USUARIO:$USUARIO" "$DIR/.env" "$DIR/config.yaml"
sudo -u "$USUARIO" mkdir -p "$CASA/.flowbot"

echo "== Servicios =="
cat > /etc/systemd/system/flowbot-pantalla.service <<EOF
[Unit]
Description=flow-bot pantalla virtual :1
[Service]
User=$USUARIO
ExecStartPre=+/bin/sh -c 'mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix && rm -f /tmp/.X1-lock /tmp/.X11-unix/X1'
ExecStart=/usr/bin/Xvnc :1 -geometry 1280x900 -depth 24 -SecurityTypes None -localhost yes -rfbport 5901
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/flowbot-control.service <<EOF
[Unit]
Description=flow-bot control por Telegram
After=network-online.target flowbot-pantalla.service
Wants=network-online.target
[Service]
User=$USUARIO
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m flowbot.control
Restart=always
RestartSec=15
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/flowbot-diario.service <<EOF
[Unit]
Description=flow-bot episodio diario
After=network-online.target flowbot-pantalla.service
[Service]
Type=oneshot
User=$USUARIO
ExecStart=/bin/bash $DIR/scripts/correr.sh
StandardOutput=append:$CASA/flowbot.log
StandardError=append:$CASA/flowbot.log
EOF
cat > /etc/systemd/system/flowbot-diario.timer <<EOF
[Unit]
Description=flow-bot todos los días a las $HORA:$(printf %02d "$MINUTO")
[Timer]
OnCalendar=*-*-* $HORA:$(printf %02d "$MINUTO"):00
Persistent=true
[Install]
WantedBy=timers.target
EOF

if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable --now flowbot-pantalla.service flowbot-control.service flowbot-diario.timer
else
  echo "(sin systemd: servicios escritos pero no activados)"
fi

trap - ERR
avisar "flow-bot instalado en Oracle. Episodio diario a las $HORA:$(printf %02d "$MINUTO").

Siguiente paso: manda /login para iniciar sesión en Google desde el iPhone.
Luego /explorar para calibrar Flow, y /correr para probar.

Comandos: /estado /correr /login /listo /explorar /ayuda"
echo "== LISTO =="
