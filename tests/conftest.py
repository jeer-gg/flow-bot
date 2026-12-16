import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from tests.simulador import Estado, crear_servidor  # noqa: E402

CHROME = os.environ.get("FLOWBOT_TEST_CHROME") or shutil.which("chromium") or shutil.which("google-chrome") or ""
TMP = RAIZ / "tests" / "_tmp"


def _clip(ruta: Path, w: int, h: int, audio: bool, seg: int = 8):
    if ruta.exists():
        return
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=24:duration={seg}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seg}", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-shortest", str(ruta)]
    subprocess.run(args, check=True)


@pytest.fixture(scope="session")
def clips():
    d = TMP / "clips"
    d.mkdir(parents=True, exist_ok=True)
    rutas = [d / "vertical_audio.mp4", d / "horizontal_audio.mp4", d / "vertical_mudo.mp4"]
    _clip(rutas[0], 720, 1280, True)
    _clip(rutas[1], 1280, 720, True)
    _clip(rutas[2], 720, 1280, False)
    return [str(r) for r in rutas]


@pytest.fixture
def sim(clips):
    estado = Estado(clips)
    srv = crear_servidor(estado)
    estado.url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield estado
    srv.shutdown()


@pytest.fixture
def cfg(sim, tmp_path, monkeypatch):
    """Config completa apuntando al simulador."""
    from flowbot import config as cfgmod

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "TOKEN-PRUEBA")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "777")
    monkeypatch.setenv("GEMINI_API_KEY", "clave-prueba")
    monkeypatch.setenv("FLOWBOT_TELEGRAM_API", sim.url)
    monkeypatch.setenv("FLOWBOT_GEMINI_API", sim.url + "/v1beta/models/{modelo}:generateContent")
    datos = {
        "flow": {"url": sim.url + "/fx/tools/flow", "espera_maxima_segundos": 20, "pausa_entre_clips": [0, 0]},
        "navegador": {"ejecutable": CHROME, "perfil": str(tmp_path / "perfil"), "sin_ventana": not os.environ.get("FLOWBOT_TEST_CON_VENTANA")},
        "carpetas": {"salida": str(tmp_path / "salida")},
    }
    ruta = tmp_path / "config.yaml"
    ruta.write_text(yaml.safe_dump(datos), encoding="utf-8")
    c = cfgmod.cargar(str(ruta), str(tmp_path / "no-existe.env"))
    c["_ruta"] = str(ruta)
    return c


def iniciar_sesion(cfg):
    """Equivale a hacer login.sh: deja la cookie de sesión guardada en el perfil."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            cfg["navegador"]["perfil"], headless=True, executable_path=CHROME or None,
            args=["--no-sandbox", "--password-store=basic"])
        p = ctx.new_page()
        p.goto(cfg["flow"]["url"].replace("/fx/tools/flow", "/login"))
        ctx.close()
