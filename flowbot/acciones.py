"""Acciones para GitHub Actions: login remoto (con /listo por Telegram) y avisos sueltos.

  python -m flowbot.acciones login       abre el navegador remoto y espera /listo (máx. 20 min)
  python -m flowbot.acciones avisar "x"  manda un mensaje a tu Telegram

El repositorio es público y sus registros también: aquí nunca se imprime el enlace ni la
contraseña del navegador remoto; solo viajan por Telegram.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time

from . import config as cfgmod
from .control import LOGIN_MINUTOS, Control, LoginRemoto

log = logging.getLogger("flowbot.acciones")


def _control(cfg: dict) -> Control:
    return Control(cfg, os.environ.get("FLOWBOT_TELEGRAM_API", "https://api.telegram.org"))


def avisar(cfg: dict, texto: str) -> int:
    _control(cfg).responder(texto)
    return 0


def revisar_sesion() -> int:
    """Corre `flowbot sesion` en su propia pantalla virtual (manda captura a Telegram)."""
    args = [sys.executable, "-m", "flowbot", "sesion"]
    if os.environ.get("FLOWBOT_CONFIG"):
        args += ["--config", os.environ["FLOWBOT_CONFIG"]]
    if os.environ.get("FLOWBOT_SIN_XVFB") != "1":
        args = ["xvfb-run", "-a", "-s", "-screen 0 1280x900x24"] + args
    return subprocess.run(args).returncode


def login(cfg: dict, minutos: int = LOGIN_MINUTOS, pausa: float = 5.0) -> int:
    c = _control(cfg)
    try:
        c.leer_comandos(espera=0)  # descarta mensajes viejos: un /listo de ayer no cuenta
    except Exception as e:  # noqa: BLE001
        log.warning("No pude leer Telegram: %s", e)
    remoto = LoginRemoto(cfg)
    try:
        url = remoto.iniciar()
    except Exception as e:  # noqa: BLE001
        c.responder(f"No pude abrir el navegador remoto: {e}")
        return 1
    try:
        c.responder(
            f"1. Abre este enlace (Safari o el Chrome del Android):\n{url}\n\n"
            f"2. Contraseña: {remoto.clave}\n\n"
            "3. Inicia sesión en Flow con la cuenta del Android.\n"
            "4. Cuando veas tus proyectos de Flow, manda /listo aquí.\n"
            f"   (o /cancelar). Se cierra solo en {minutos} minutos.")
        log.info("Navegador remoto abierto; esperando /listo")
        fin = time.time() + minutos * 60
        listo = False
        while time.time() < fin and remoto.activo:
            try:
                cmds = c.leer_comandos(espera=0)
            except Exception as e:  # noqa: BLE001
                log.warning("Telegram: %s", e)
                cmds = []
            if "/listo" in cmds:
                listo = True
                break
            if "/cancelar" in cmds:
                c.responder("Cancelado. No se cambió nada.")
                return 0
            if any(x in cmds for x in ("/correr", "/login", "/estado", "/explorar")):
                c.responder("Ahora mismo estoy esperando que inicies sesión. Manda /listo o /cancelar.")
            time.sleep(pausa)
    finally:
        remoto.detener()
    if not listo:
        c.responder("Cerré el navegador remoto por tiempo. Vuelve a correr la acción login cuando quieras.")
        return 0
    c.responder("Cerrado. Revisando la sesión...")
    time.sleep(2)
    codigo = revisar_sesion()
    c.responder("Sesión lista. El bot ya puede trabajar solo." if codigo == 0 else
                "La sesión no quedó abierta. Vuelve a correr la acción login.")
    return 0 if codigo == 0 else 2


def principal(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("login", "avisar"):
        print(__doc__)
        return 2
    cfg = cfgmod.cargar(os.environ.get("FLOWBOT_CONFIG"))
    if argv[0] == "avisar":
        return avisar(cfg, " ".join(argv[1:]))
    return login(cfg)


if __name__ == "__main__":
    sys.exit(principal())
