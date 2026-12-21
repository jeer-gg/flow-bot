"""Facebook con una sesión abierta (cuenta vieja aparte, no la principal), igual que con Flow.

Paso 1 (este archivo): iniciar sesión por el navegador remoto, revisar que la sesión siga abierta y
explorar la página para subir Reels SIN publicar nada (capturas + inventario para calibrar).
La publicación se arma después de ver las pantallas reales.

  python -m flowbot.facebook sesion     -> 0 abierta, 3 cerrada, 1 error
  python -m flowbot.facebook explorar   -> capturas e inventarios (no publica)
"""
from __future__ import annotations

import copy
import logging
import sys
import time
from pathlib import Path

from . import config as cfgmod

log = logging.getLogger("flowbot.facebook")

URL = "https://www.facebook.com/"
# páginas a revisar en explorar (ninguna publica nada por sí sola)
PAGINAS_EXPLORAR = [
    ("inicio", URL),
    ("crear_reel", "https://www.facebook.com/reels/create/"),
    ("perfil", "https://www.facebook.com/me"),
    ("paginas", "https://www.facebook.com/pages/?category=your_pages"),
]


def ajustes(cfg: dict) -> dict:
    return {"url": URL, "perfil": "", **(cfg.get("facebook") or {})}


def cfg_facebook(cfg: dict) -> dict:
    """La misma configuración, pero con el Chrome de Facebook (perfil propio; su nombre empieza con
    perfil-chromium para que se guarde cifrado junto con las sesiones de Google)."""
    c = copy.deepcopy(cfg)
    base = c["navegador"].get("_perfil_base") or c["navegador"]["perfil"]
    a = ajustes(cfg)
    c["navegador"]["_perfil_base"] = base
    c["navegador"]["perfil"] = a["perfil"] or f"{base}-facebook"
    c["flow"]["url"] = a["url"]          # el login remoto abre esta dirección
    c["_facebook"] = True
    return c


SESION_ABIERTA, SESION_CERRADA, SESION_BLOQUEADA = "abierta", "cerrada", "bloqueada"

# reglas de seguridad para la cuenta vieja (las respeta la publicación)
SEGURIDAD = {
    "publicaciones_por_dia": 1,        # por página; más que eso en una página nueva parece spam
    "horas_entre_publicaciones": 20,
    "dias_calentamiento": 7,           # días desde que creaste la página antes de que el bot publique
    "espera_aleatoria_min": [5, 45],   # no publica siempre a la misma hora exacta
    "etiqueta_ia_obligatoria": True,   # sin la etiqueta "Contenido hecho con IA" NO se publica
}


def seguridad(cfg: dict) -> dict:
    return {**SEGURIDAD, **((cfg.get("facebook") or {}).get("seguridad") or {})}


def puede_publicar(cfg: dict, pagina: str, historial: list[dict], ahora: float, creada: str | None) -> tuple[bool, str]:
    """¿Se puede publicar ahora en esta página sin forzar la cuenta? Devuelve (sí/no, motivo)."""
    import datetime as dt
    s = seguridad(cfg)
    if (cfg.get("facebook") or {}).get("bloqueada"):
        return False, "Facebook pidió verificar la cuenta (checkpoint): el bot no toca la cuenta hasta que la revises"
    if creada:
        dias = (dt.date.fromtimestamp(ahora) - dt.date.fromisoformat(creada)).days
        if dias < int(s["dias_calentamiento"]):
            return False, f"la página tiene {dias} días: espero {s['dias_calentamiento']} días de calentamiento"
    mias = [h for h in historial if h.get("pagina") == pagina]
    hoy = dt.date.fromtimestamp(ahora).isoformat()
    if sum(1 for h in mias if dt.date.fromtimestamp(h["t"]).isoformat() == hoy) >= int(s["publicaciones_por_dia"]):
        return False, "ya publiqué hoy en esta página"
    if mias and (ahora - max(h["t"] for h in mias)) / 3600 < float(s["horas_entre_publicaciones"]):
        return False, "la última publicación fue hace muy poco"
    return True, "ok"


def escribir_como_persona(page, texto: str) -> None:
    """Teclea con pausas variables (no pega el texto de golpe)."""
    import random
    for i, letra in enumerate(texto):
        page.keyboard.type(letra, delay=random.randint(35, 140))
        if letra in ".,!?" or (i and i % random.randint(18, 40) == 0):
            time.sleep(random.uniform(0.2, 0.9))


def estado_sesion(fb) -> str:
    """fb: un Flow abierto con el perfil de Facebook (se usa solo como navegador)."""
    fb.page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
    time.sleep(6)
    url = fb.page.url
    if "checkpoint" in url or "/two_step_verification" in url:
        return SESION_BLOQUEADA     # Facebook pide verificar: NUNCA reintentar solo
    if "/login" in url:
        return SESION_CERRADA
    try:
        if fb.page.locator("input[name=email], input[name=pass]").count():
            return SESION_CERRADA
    except Exception:  # noqa: BLE001
        pass
    cookies = {c["name"] for c in fb.ctx.cookies(URL)}
    return SESION_ABIERTA if "c_user" in cookies else SESION_CERRADA


def _abrir(cfg: dict, carpeta: Path):
    from .flow import Flow
    return Flow(cfg_facebook(cfg), str(carpeta))


def sesion(cfg: dict) -> int:
    carpeta = Path(cfg["carpetas"]["salida"]) / "facebook"
    with _abrir(cfg, carpeta) as fb:
        estado = estado_sesion(fb)
    log.info("Sesión de Facebook: %s", estado)
    return {SESION_ABIERTA: 0, SESION_BLOQUEADA: 4}.get(estado, 3)


def explorar(cfg: dict) -> int:
    """Recorre las páginas de crear Reel, perfil y páginas: capturas + inventario. NO publica nada."""
    from .main import _telegram
    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "facebook"
    carpeta.mkdir(parents=True, exist_ok=True)
    with _abrir(cfg, carpeta) as fb:
        estado = estado_sesion(fb)
        if estado == SESION_BLOQUEADA:
            tg.avisar("facebook: Facebook está pidiendo verificar la cuenta (checkpoint). No hice nada más. "
                      "Entra tú desde el teléfono, verifícala y espera 1 o 2 días antes de volver a usar el bot.",
                      fb.captura("fb_checkpoint"))
            return 4
        if estado != SESION_ABIERTA:
            tg.avisar("facebook: la sesión no está abierta. Corre la acción login_facebook.",
                      fb.captura("fb_sin_sesion"))
            return 3
        for nombre, url in PAGINAS_EXPLORAR:
            try:
                fb.page.goto(url, wait_until="domcontentloaded", timeout=90_000)
                time.sleep(7)
                tg.avisar(f"explorar facebook: {nombre} (no se publicó nada)", fb.captura(f"fb_{nombre}"))
                tg.documento(fb.inventario(str(carpeta / f"inventario_fb_{nombre}.json")))
            except Exception as e:  # noqa: BLE001
                log.warning("explorar facebook %s: %s", nombre, e)
                tg.avisar(f"explorar facebook: no pude abrir {nombre} ({str(e)[:150]})")
    return 0


def principal(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    argv = sys.argv[1:] if argv is None else argv
    import os
    cfg = cfgmod.cargar(os.environ.get("FLOWBOT_CONFIG"))
    if argv[:1] == ["sesion"]:
        return sesion(cfg)
    if argv[:1] == ["explorar"]:
        return explorar(cfg)
    print("uso: python -m flowbot.facebook sesion|explorar")
    return 2


if __name__ == "__main__":
    sys.exit(principal())
