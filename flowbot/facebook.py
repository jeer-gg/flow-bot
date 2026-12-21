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


SESION_ABIERTA, SESION_CERRADA = "abierta", "cerrada"


def estado_sesion(fb) -> str:
    """fb: un Flow abierto con el perfil de Facebook (se usa solo como navegador)."""
    fb.page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
    time.sleep(6)
    url = fb.page.url
    if "/login" in url or "checkpoint" in url:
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
    return 0 if estado == SESION_ABIERTA else 3


def explorar(cfg: dict) -> int:
    """Recorre las páginas de crear Reel, perfil y páginas: capturas + inventario. NO publica nada."""
    from .main import _telegram
    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "facebook"
    carpeta.mkdir(parents=True, exist_ok=True)
    with _abrir(cfg, carpeta) as fb:
        if estado_sesion(fb) != SESION_ABIERTA:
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
