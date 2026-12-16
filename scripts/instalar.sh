#!/data/data/com.termux/files/usr/bin/bash
# Instalación completa en el teléfono. Se corre en TERMUX (no dentro de Debian):
#   curl -fsSL https://raw.githubusercontent.com/jeer-gg/flow-bot/main/scripts/instalar.sh | bash
# Opcional: hora diaria, por ejemplo  ... | bash -s -- 10 17   (10:17 a. m.)
set -euo pipefail

HORA="${1:-10}"
MINUTO="${2:-17}"
REPO="https://github.com/jeer-gg/flow-bot.git"

echo "== 1/5 Paquetes de Termux =="
termux-wake-lock 2>/dev/null || true
pkg update -y
pkg install -y proot-distro cronie git

echo "== 2/5 Debian (puede tardar 10-20 min) =="
if ! proot-distro login debian -- true 2>/dev/null; then
  proot-distro install debian
fi

echo "== 3/5 Bot dentro de Debian =="
proot-distro login debian -- bash -c "
  set -e
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y git
  if [ -d /root/flow-bot/.git ]; then git -C /root/flow-bot pull --ff-only; else git clone $REPO /root/flow-bot; fi
  bash /root/flow-bot/scripts/instalar_debian.sh
"

echo "== 4/5 Atajos =="
for cmd in correr login probar explorar sesion; do
  cat > "$HOME/flowbot-$cmd.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
# atajo: corre "$cmd" dentro de Debian
LOG="\$HOME/flowbot.log"
[ -f "\$LOG" ] && [ "\$(stat -c %s "\$LOG")" -gt 5000000 ] && mv "\$LOG" "\$LOG.viejo"
if [ "$cmd" = "correr" ]; then
  proot-distro login debian -- bash /root/flow-bot/scripts/$cmd.sh >> "\$LOG" 2>&1
else
  proot-distro login debian -- bash /root/flow-bot/scripts/$cmd.sh 2>&1 | tee -a "\$LOG"
fi
EOF
  chmod +x "$HOME/flowbot-$cmd.sh"
done

echo "== 5/5 Horario y arranque automático =="
( crontab -l 2>/dev/null | grep -v "flowbot-correr" || true
  echo "$MINUTO $HORA * * * $HOME/flowbot-correr.sh" ) | crontab -
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/flowbot.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
# Termux:Boot lo corre al prender el teléfono
termux-wake-lock
pgrep -x crond >/dev/null || crond
EOF
chmod +x "$HOME/.termux/boot/flowbot.sh"
pgrep -x crond >/dev/null || crond

cat <<EOF

Listo. El bot correrá todos los días a las $HORA:$(printf %02d "$MINUTO").

Falta (solo una vez):
  1. Poner tus claves:   proot-distro login debian -- nano /root/flow-bot/.env
  2. Revisar:            ~/flowbot-probar.sh
  3. Iniciar sesión:     ~/flowbot-login.sh   (y conéctate con AVNC a localhost:5901)
  4. Calibrar Flow:      ~/flowbot-explorar.sh  (manda el reporte de Telegram a Claude)
EOF
