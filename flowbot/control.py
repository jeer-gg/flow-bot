"""Control del bot por Telegram (pensado para el servidor de Oracle).

Comandos (solo responde a TU chat):
  /estado    sesión de Google + cómo va el episodio de hoy
  /correr    hace el episodio de hoy ahora
  /login     abre un navegador remoto para iniciar sesión en Google desde el iPhone
  /listo     terminaste de iniciar sesión: cierra el navegador remoto y revisa
  /explorar  manda capturas y botones de Flow para calibrar (no gasta créditos)
  /ayuda     esta lista
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import logging
import os
import re
import secrets
import signal
import string
import subprocess
import threading
import time
from pathlib import Path

import requests

from . import chrome
from . import config as cfgmod
from .config import RAIZ

log = logging.getLogger("flowbot.control")
AYUDA = __doc__.split("Comandos (solo responde a TU chat):")[1].strip()
ALFABETO_CLARO = "abcdefghjkmnpqrstuvwxyzACDEFGHJKLMNPQRSTUVWXYZ23456789"
SIN_BARRA = {"listo", "cancelar", "estado", "correr", "login", "explorar", "ayuda"}
RX_TUNEL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
LOGIN_MINUTOS = 35


def url_del_tunel(texto: str) -> str | None:
    m = RX_TUNEL.search(texto)
    return m.group(0) if m else None


def bot_ocupado(cfg: dict) -> bool:
    """True si una corrida tiene tomado el candado (y por tanto el perfil de Chromium)."""
    ruta = Path(cfg["carpetas"]["salida"]) / ".candado"
    if not ruta.exists():
        return False
    with open(ruta, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True


def resumen_hoy(cfg: dict, hoy: str | None = None) -> str:
    hoy = hoy or dt.date.today().isoformat()
    ruta = Path(cfg["carpetas"]["salida"]) / hoy / "estado.json"
    if not ruta.exists():
        return "Hoy todavía no ha corrido."
    try:
        e = json.loads(ruta.read_text(encoding="utf-8"))
    except ValueError:
        return "El estado de hoy está dañado."
    ep = e.get("episodio") or {}
    total = len(ep.get("escenas") or [])
    partes = [f"Hoy: {ep.get('titulo', '(sin guion)')}", f"Clips: {len(e.get('clips', {}))} de {total}"]
    if e.get("fallidas"):
        partes.append("Fallaron: " + ", ".join(str(i + 1) for i in e["fallidas"]))
    partes.append("Enviado a Telegram" if e.get("enviado") else "Sin enviar todavía")
    return "\n".join(partes)


class LoginRemoto:
    """Navegador en una pantalla virtual con contraseña, publicado por un túnel temporal de Cloudflare."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.procesos: list[subprocess.Popen] = []
        self.clave = ""
        self.url = ""
        self._candado = None

    @property
    def activo(self) -> bool:
        return any(p.poll() is None for p in self.procesos)

    def _lanzar(self, args: list[str], log_path: str, env: dict | None = None) -> subprocess.Popen:
        p = subprocess.Popen(args, stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
                             env=env, start_new_session=True)
        self.procesos.append(p)
        return p

    def iniciar(self) -> str:
        nav = self.cfg["navegador"]
        # mientras inicias sesión, la corrida diaria no puede tocar el perfil de Chromium
        ruta = Path(self.cfg["carpetas"]["salida"]) / ".candado"
        ruta.parent.mkdir(parents=True, exist_ok=True)
        self._candado = open(ruta, "a")
        try:
            fcntl.flock(self._candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._candado.close()
            self._candado = None
            raise RuntimeError("el bot está generando ahora mismo")
        tmp = Path("/tmp/flowbot-login")
        tmp.mkdir(exist_ok=True)
        # VNC solo acepta 8 caracteres de contraseña
        # sin letras que se confunden en el teléfono (I/l/1, O/0, etc.)
        self.clave = "".join(secrets.choice(ALFABETO_CLARO) for _ in range(8))
        pw = subprocess.run(["vncpasswd", "-f"], input=self.clave.encode(), capture_output=True, check=True)
        (tmp / "passwd").write_bytes(pw.stdout)
        os.chmod(tmp / "passwd", 0o600)
        for f in ("/tmp/.X2-lock", "/tmp/.X11-unix/X2"):
            Path(f).unlink(missing_ok=True)
        self._lanzar(["Xvnc", ":2", "-geometry", "600x1040", "-depth", "24", "-localhost", "yes",
                      "-rfbport", "5902", "-SecurityTypes", "VncAuth", "-PasswordFile", str(tmp / "passwd")],
                     str(tmp / "xvnc.log"))
        for _ in range(40):
            if Path("/tmp/.X11-unix/X2").exists():
                break
            time.sleep(0.25)
        self._lanzar(["websockify", "--web", "/usr/share/novnc", "127.0.0.1:6080", "127.0.0.1:5902"],
                     str(tmp / "websockify.log"))
        env = dict(os.environ, DISPLAY=":2")
        # mismo Chrome y mismos ajustes que usa el bot después (ver flowbot/chrome.py)
        self.chrome = chrome.lanzar(self.cfg, nav["perfil"],
                                    ["--window-size=600,1040", "--window-position=0,0", self.cfg["flow"]["url"]],
                                    str(tmp / "chromium.log"), env)
        self.procesos.append(self.chrome)
        tunel_log = tmp / "cloudflared.log"
        _tunel_sin_salida_casa()
        # http2 (TCP) aguanta mejor que QUIC (UDP) y la IPv4 coincide con la regla de arriba
        self._lanzar(["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4",
                      "--url", "http://127.0.0.1:6080"], str(tunel_log))
        fin = time.time() + 60
        while time.time() < fin:
            url = url_del_tunel(tunel_log.read_text(errors="ignore") if tunel_log.exists() else "")
            if url:
                # la contraseña va en el enlace: entra solo, sin escribir nada
                self.url = f"{url}/vnc.html?autoconnect=1&resize=scale&password={self.clave}"
                return self.url
            time.sleep(1)
        self.detener()
        raise RuntimeError("No se pudo abrir el túnel de Cloudflare")

    def _parar(self, p: subprocess.Popen, espera: float) -> None:
        if p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=espera)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=5)

    def detener(self) -> None:
        # Chrome PRIMERO y con calma: al cerrarse guarda las cookies de la sesión en disco.
        # Si se apaga antes la pantalla virtual, Chrome muere de golpe y la sesión se pierde.
        proc = getattr(self, "chrome", None)
        if proc is not None:
            chrome.cerrar(proc, self.cfg["navegador"]["perfil"])  # Chrome se cierra solo y guarda cookies
            self.chrome = None
        for p in reversed(self.procesos):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for p in self.procesos:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        self.procesos = []
        Path("/tmp/flowbot-login/passwd").unlink(missing_ok=True)
        if self._candado:
            fcntl.flock(self._candado, fcntl.LOCK_UN)
            self._candado.close()
            self._candado = None


class Control:
    def __init__(self, cfg: dict, api: str = "https://api.telegram.org", script_dir: Path | None = None):
        self.cfg = cfg
        self.token = cfg["secretos"]["telegram_token"]
        self.chat = str(cfg["secretos"]["telegram_chat"])
        self.api = api.rstrip("/")
        self.scripts = script_dir or RAIZ / "scripts"
        self.offset_ruta = Path(cfg["carpetas"]["salida"]) / ".telegram_offset"
        self.login: LoginRemoto | None = None
        self.login_hasta = 0.0
        self.trabajo: threading.Thread | None = None

    # ---------- telegram ----------
    def _api(self, metodo: str, **datos):
        r = requests.post(f"{self.api}/bot{self.token}/{metodo}", data=datos, timeout=70)
        j = r.json()
        if not j.get("ok"):
            raise RuntimeError(j.get("description"))
        return j["result"]

    def responder(self, texto: str) -> None:
        try:
            self._api("sendMessage", chat_id=self.chat, text=texto[:4000], disable_web_page_preview="true")
        except Exception as e:  # noqa: BLE001
            log.error("No pude responder: %s", e)

    def _offset(self) -> int:
        try:
            return int(self.offset_ruta.read_text())
        except (OSError, ValueError):
            return 0

    def leer_comandos(self, espera: int = 50) -> list[str]:
        updates = self._api("getUpdates", offset=self._offset(), timeout=espera)
        comandos = []
        for u in updates:
            self.offset_ruta.parent.mkdir(parents=True, exist_ok=True)
            self.offset_ruta.write_text(str(u["update_id"] + 1))
            msg = u.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != self.chat:
                continue  # ignora a cualquiera que no seas tú
            texto = (msg.get("text") or "").strip()
            palabra = texto.split()[0].split("@")[0].lower().strip(".!¡¿?") if texto else ""
            if palabra and not palabra.startswith("/") and palabra in SIN_BARRA:
                palabra = "/" + palabra  # "Listo" o "listo" también valen
            if palabra.startswith("/"):
                comandos.append(palabra)
        return comandos

    # ---------- acciones ----------
    @property
    def trabajando(self) -> bool:
        return bool(self.trabajo and self.trabajo.is_alive())

    def _en_segundo_plano(self, nombre: str, script: str, al_terminar) -> None:

        def tarea():
            p = subprocess.run(["bash", str(self.scripts / script)], capture_output=True, text=True)
            al_terminar(p.returncode, (p.stdout + p.stderr)[-1500:])

        self.trabajo = threading.Thread(target=tarea, name=nombre, daemon=True)
        self.trabajo.start()

    def manejar(self, cmd: str) -> None:
        if cmd in ("/correr", "/explorar", "/listo", "/login") and self.trabajando:
            self.responder(f"Ya estoy haciendo otra cosa ({self.trabajo.name}), espera a que termine.")
            return
        if cmd in ("/start", "/ayuda", "/help"):
            self.responder(AYUDA)
        elif cmd == "/estado":
            partes = [resumen_hoy(self.cfg)]
            if bot_ocupado(self.cfg):
                partes.append("Ahora mismo está generando.")
            if self.login and self.login.activo:
                partes.append("Hay un inicio de sesión abierto: manda /listo cuando termines.")
            self.responder("\n".join(partes))
        elif cmd == "/correr":
            if self.login and self.login.activo:
                self.responder("Primero termina el inicio de sesión con /listo.")
                return
            if bot_ocupado(self.cfg):
                self.responder("Ya está corriendo.")
                return
            self.responder("Arrancando el episodio de hoy. Te llega el video cuando termine.")
            self._en_segundo_plano("correr", "correr.sh", lambda c, out: None if c in (0, 2) else
                                   self.responder(f"La corrida terminó con error ({c}):\n{out}"))
        elif cmd == "/explorar":
            if bot_ocupado(self.cfg) or (self.login and self.login.activo):
                self.responder("Ahora no: el navegador está en uso.")
                return
            self.responder("Explorando Flow, no gasta créditos...")
            self._en_segundo_plano("explorar", "explorar.sh", lambda c, out: None if c == 0 else
                                   self.responder(f"Explorar falló ({c}):\n{out}"))
        elif cmd == "/login":
            if bot_ocupado(self.cfg):
                self.responder("Está generando ahora; intenta cuando termine.")
                return
            if self.login and self.login.activo:
                self.responder(f"Ya está abierto:\n{self.login.url}\nContraseña: {self.login.clave}")
                return
            self.responder("Abriendo el navegador remoto...")
            self.login = LoginRemoto(self.cfg)
            try:
                url = self.login.iniciar()
            except Exception as e:  # noqa: BLE001
                self.responder(f"No pude abrir el navegador remoto: {e}")
                return
            self.login_hasta = time.time() + LOGIN_MINUTOS * 60
            self.responder(
                f"1. Abre este enlace (entra solo):\n{url}\n\nSi pide contraseña: {self.login.clave}\n\n"
                "3. Inicia sesión en Flow con la cuenta secundaria de Google.\n"
                f"4. Cuando veas tus proyectos, manda /listo.\n\nSe cierra solo en {LOGIN_MINUTOS} minutos.")
        elif cmd == "/listo":
            if not (self.login and self.login.activo):
                self.responder("No hay ningún inicio de sesión abierto. Usa /login.")
                return
            self.login.detener()
            time.sleep(2)
            self.responder("Cerrado. Revisando la sesión...")
            self._en_segundo_plano("sesion", "sesion.sh", lambda c, out: self.responder(
                "Sesión lista. El bot ya puede trabajar solo." if c == 0 else
                "La sesión no quedó abierta. Vuelve a intentar con /login."))
        else:
            self.responder("No conozco ese comando.\n\n" + AYUDA)

    def vigilar_login(self) -> None:
        if self.login and self.login.activo and time.time() > self.login_hasta:
            self.login.detener()
            self.responder("Cerré el navegador remoto por tiempo. Si no terminaste, manda /login otra vez.")

    def ciclo(self) -> None:
        log.info("Escuchando comandos de Telegram")
        while True:
            try:
                for cmd in self.leer_comandos():
                    log.info("comando %s", cmd)
                    self.manejar(cmd)
            except Exception as e:  # noqa: BLE001
                log.warning("Error leyendo Telegram: %s", e)
                time.sleep(10)
            self.vigilar_login()


def principal() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = cfgmod.cargar()
    faltan = cfgmod.faltan_secretos(cfg, ("telegram_token", "telegram_chat"))
    if faltan:
        raise SystemExit("Faltan en .env: " + ", ".join(faltan))
    Control(cfg, os.environ.get("FLOWBOT_TELEGRAM_API", "https://api.telegram.org")).ciclo()


if __name__ == "__main__":
    principal()


# Red de los servidores del túnel de Cloudflare (region1/region2.v2.argotunnel.com)
RED_TUNEL_CLOUDFLARE = "198.41.192.0/20"


def _tunel_sin_salida_casa() -> None:
    """La pantalla remota (túnel de Cloudflare) sale directo desde GitHub y no por el Android: por los
    datos móviles del Android el túnel se corta (error 524). Chrome y Google siguen saliendo por la casa.
    Solo en GitHub Actions; si no se puede (sin sudo, sin Tailscale), no pasa nada."""
    import os
    if os.environ.get("FLOWBOT_ENTORNO") != "actions":
        return
    try:
        subprocess.run(["sudo", "-n", "ip", "rule", "add", "to", RED_TUNEL_CLOUDFLARE, "lookup", "main",
                        "priority", "5200"], capture_output=True, timeout=10)
    except Exception:  # noqa: BLE001
        pass
