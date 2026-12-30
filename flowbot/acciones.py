"""Acciones para GitHub Actions: login remoto (con /listo por Telegram) y avisos sueltos.

  python -m flowbot.acciones ciclo ACCION  correr|login|explorar|sesion (lo que usa el workflow)
  python -m flowbot.acciones login         abre el navegador remoto y espera /listo (máx. 20 min)
  python -m flowbot.acciones avisar "x"    manda un mensaje a tu Telegram
  python -m flowbot.acciones ya_hecho      sale con 0 si el episodio de hoy ya se envió

Códigos de login: 0 sesión lista, 2 no quedó (tiempo, /cancelar o falló), 1 error.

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
from .main import SALIDA_SESION, ya_enviado_hoy

log = logging.getLogger("flowbot.acciones")


def _control(cfg: dict) -> Control:
    return Control(cfg, os.environ.get("FLOWBOT_TELEGRAM_API", "https://api.telegram.org"))


def avisar(cfg: dict, texto: str) -> int:
    _control(cfg).responder(texto)
    return 0


def flowbot(comando: str, modulo: str = "flowbot") -> int:
    """Corre `python -m flowbot COMANDO` (o flowbot.facebook) en su propia pantalla virtual."""
    args = [sys.executable, "-m", modulo, comando]
    if os.environ.get("FLOWBOT_CONFIG"):
        args += ["--config", os.environ["FLOWBOT_CONFIG"]]
    if os.environ.get("FLOWBOT_SIN_XVFB") != "1":
        args = ["xvfb-run", "-a", "-s", "-screen 0 1280x900x24"] + args
    return subprocess.run(args).returncode


def revisar_sesion(cfg: dict | None = None) -> int:
    if cfg and cfg.get("_facebook"):
        return flowbot("sesion", "flowbot.facebook")
    return flowbot("sesion")


def _gancho(variable: str) -> None:
    cmd = os.environ.get(variable)
    if cmd:
        subprocess.run(cmd, shell=True, check=False)


def correr_con_login(cfg: dict) -> int:
    """Corre el episodio; si la sesión de Google se cerró, abre el login, espera /listo
    y vuelve a correr ese mismo día (el guion ya escrito se reutiliza)."""
    codigo = flowbot("correr")
    if codigo != SALIDA_SESION or os.environ.get("FLOWBOT_LOGIN_AUTO") != "1":
        return codigo
    _gancho("FLOWBOT_AL_VOLVER_A_FLOW")  # el login tiene que salir por la casa
    if login(cfg) != 0:
        return SALIDA_SESION
    _gancho("FLOWBOT_AL_VOLVER_A_FLOW")
    return flowbot("correr")


def ciclo(cfg: dict, accion: str) -> int:
    if accion == "correr":
        return correr_con_login(cfg)
    if accion in ("explorar", "sesion", "explorar_personajes", "explorar_omni", "personajes"):
        return flowbot(accion)
    if accion == "login":
        return login(cfg)
    if accion == "login_facebook":
        from .facebook import cfg_facebook
        return login(cfg_facebook(cfg))
    if accion == "explorar_facebook":
        return flowbot("explorar", "flowbot.facebook")
    if accion == "probar_gemini":
        from . import probar_gemini
        return probar_gemini.correr(cfg)
    if accion == "token_claude":
        from . import token_claude
        return 0 if token_claude.generar() else 1
    log.error("Acción desconocida: %s", accion)
    return 1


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
            f"1. Abre este enlace (entra solo, sin contraseña):\n{url}\n\n"
            f"   Si aun así te pide contraseña, es: {remoto.clave}\n\n"
            + (("2. FACEBOOK: inicia sesión con tu cuenta VIEJA de Facebook (nunca la principal). Si te pide "
                "un código o confirmar que eres tú, hazlo ahí mismo.\n"
                "3. Si pregunta si quieres guardar el inicio de sesión, toca Guardar / Aceptar.\n"
                "4. Cuando veas el inicio de Facebook, escribe listo aquí (o cancelar).\n") if cfg.get("_facebook") else
               ("2. Toca Crear con Google Flow e inicia sesión con la cuenta del Android.\n" if cfg.get("_cuenta", 1) <= 1
                else f"2. CUENTA {cfg['_cuenta']}: toca Crear con Google Flow e inicia sesión con tu OTRA cuenta "
                     "de Google (no la del Android).\n") +
               "3. Si sale un cartel de bienvenida, toca Siguiente.\n"
               "4. Cuando veas Mis proyectos, escribe listo aquí (o cancelar).\n") +
            f"Se cierra solo en {minutos} minutos.")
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
                return 2
            if any(x in cmds for x in ("/correr", "/login", "/estado", "/explorar")):
                c.responder("Ahora mismo estoy esperando que inicies sesión. Manda /listo o /cancelar.")
            time.sleep(pausa)
    finally:
        remoto.detener()
    if not listo:
        c.responder("Cerré el navegador remoto por tiempo. Lo intento otra vez en la próxima corrida, "
                    "o corre la acción login cuando quieras.")
        return 2
    c.responder("Cerrado. Revisando la sesión...")
    time.sleep(2)
    codigo = revisar_sesion(cfg)
    c.responder("Sesión lista. El bot ya puede trabajar solo." if codigo == 0 else
                "La sesión no quedó abierta. Vuelve a correr la acción login.")
    return 0 if codigo == 0 else 2


def principal(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("login", "avisar", "ciclo", "ya_hecho"):
        print(__doc__)
        return 2
    cfg = cfgmod.cargar(os.environ.get("FLOWBOT_CONFIG"))
    if argv[0] == "avisar":
        return avisar(cfg, " ".join(argv[1:]))
    if argv[0] == "ya_hecho":
        from .main import motivo_nada_hoy
        motivo = motivo_nada_hoy(cfg)
        if motivo:
            print(motivo)
        return 0 if motivo else 1
    if argv[0] == "ciclo":
        codigo = ciclo(cfg, argv[1] if len(argv) > 1 else "correr")
        # para GitHub: solo "1" es una falla de verdad (2 = sesión cerrada ya avisada, 3 = ocupado)
        return 1 if codigo == 1 else 0
    return login(cfg)


if __name__ == "__main__":
    sys.exit(principal())
