"""Una sola forma de abrir Chrome, para el login y para el bot.

Google trata como "otro navegador" a un Chrome abierto con ajustes distintos y vuelve a
pedir la contraseña. Por eso el login y el bot abren Chrome EXACTAMENTE igual, y el bot
solo se conecta después (por el puerto de depuración) para manejarlo.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

SUELTOS = ("SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort")


def ejecutable(cfg: dict) -> str:
    exe = cfg["navegador"].get("ejecutable")
    if exe:
        return exe
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        return pw.chromium.executable_path


def args_base(perfil: str) -> list[str]:
    return [
        f"--user-data-dir={perfil}",
        "--no-sandbox",                      # obligatorio en proot / contenedores
        "--password-store=basic",            # cookies con la misma clave en todas las máquinas
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-dev-shm-usage",
        "--allow-browser-signin=false",      # la sesión vive en cookies, no en la cuenta de Chrome
        "--disable-blink-features=AutomationControlled",
        "--lang=es-419",
        "--accept-lang=es-419,es",
        # con gráficos 3D (WebGL) por software: un navegador sin WebGL delata un servidor
        "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
        # puerto de control solo en el propio equipo: sirve para cerrar Chrome bien (guardando
        # las cookies) y para que el bot lo maneje. Igual en el login y en el bot.
        "--remote-debugging-port=0",
        "--remote-debugging-address=127.0.0.1",
    ]


def limpiar_perfil(perfil: str) -> None:
    Path(perfil).mkdir(parents=True, exist_ok=True)
    for nombre in SUELTOS:
        Path(perfil, nombre).unlink(missing_ok=True)


def entorno(env: dict | None = None) -> dict:
    """Idioma español también para navigator.languages (en Linux Chrome lo toma de LANG/LANGUAGE)."""
    import os
    e = dict(os.environ if env is None else env)
    e.update(LANG="es_419.UTF-8", LANGUAGE="es-419:es", LC_ALL=e.get("LC_ALL") or "C.UTF-8")
    return e


def lanzar(cfg: dict, perfil: str, extra: list[str], log_path: str, env: dict | None = None) -> subprocess.Popen:
    limpiar_perfil(perfil)
    env = entorno(env)
    return subprocess.Popen([ejecutable(cfg)] + args_base(perfil) + extra,
                            stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
                            env=env, start_new_session=True)


def esperar_puerto(perfil: str, proceso: subprocess.Popen, espera: float = 40) -> int:
    archivo = Path(perfil, "DevToolsActivePort")
    fin = time.time() + espera
    while time.time() < fin:
        if proceso.poll() is not None:
            raise RuntimeError(f"Chrome se cerró al arrancar (código {proceso.returncode})")
        try:
            return int(archivo.read_text().splitlines()[0])
        except (OSError, ValueError, IndexError):
            time.sleep(0.3)
    raise RuntimeError("Chrome no abrió el puerto de control a tiempo")


def _cerrar_por_cdp(perfil: str) -> bool:
    """Le pide a Chrome que se cierre él mismo (Browser.close). Es la única forma probada de
    que guarde las cookies: con una señal de apagado (SIGTERM) Chrome sale SIN guardarlas."""
    try:
        puerto = int(Path(perfil, "DevToolsActivePort").read_text().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{puerto}", timeout=15_000)
            b.new_browser_cdp_session().send("Browser.close")
        return True
    except Exception:  # noqa: BLE001
        return False


def cerrar(proceso: subprocess.Popen | None, perfil: str | None = None, espera: float = 25) -> None:
    if proceso is None:
        return
    if proceso.poll() is None and perfil:
        _cerrar_por_cdp(perfil)
    try:
        proceso.wait(timeout=espera)
    except subprocess.TimeoutExpired:
        try:
            os.kill(proceso.pid, signal.SIGTERM)
            proceso.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
    try:  # que no quede ningún proceso suelto del grupo
        os.killpg(proceso.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if proceso.poll() is None:
        proceso.wait(timeout=5)
