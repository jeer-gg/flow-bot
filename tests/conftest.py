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


def _clip(ruta: Path, w: int, h: int, audio: bool, seg: int = 8, tono: int = 0):
    if ruta.exists():
        return
    fuente = f"testsrc2=size={w}x{h}:rate=24:duration={seg}" + (f",hue=h={tono}" if tono else "")
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", fuente]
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


@pytest.fixture(scope="session")
def clips_unicos(clips):
    """Flow nunca devuelve dos veces el mismo video: el simulador tampoco."""
    d = TMP / "clips"
    extra = []
    for i in range(1, 13):
        r = d / f"unico_{i:02d}.mp4"
        _clip(r, 720, 1280, True, tono=i * 27)
        extra.append(str(r))
    return clips + extra


@pytest.fixture
def sim(clips_unicos):
    estado = Estado(clips_unicos)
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
        "flow": {"url": sim.url + "/fx/tools/flow", "espera_maxima_segundos": 20, "pausa_entre_clips": [0, 0], "pausa_entre_cuentas": [0, 0], "espera_panel_agente": 15,
                 # las pruebas viejas siguen con Veo Lite (10 créditos); Omni tiene sus propias pruebas
                 "modelo": "Veo 3.1 - Lite", "resolucion": "", "duracion_segundos": 0},
        "creditos": {"costo_por_clip": 10},
        "elenco": {"personajes_flow": False},             # las pruebas viejas adjuntan fotos sueltas
        "novelas": {"activo": False},                     # las pruebas viejas: un episodio entre todas las cuentas
        "navegador": {"ejecutable": CHROME, "perfil": str(tmp_path / "perfil"), "sin_ventana": not os.environ.get("FLOWBOT_TEST_CON_VENTANA")},
        "carpetas": {"salida": str(tmp_path / "salida")},
        "telegram": {"enviar_clips_al_momento": False},   # las pruebas cuentan mensajes exactos
        "tendencias": {"activo": False},                   # sin internet real en las pruebas
        "guion": {"pausa_saturado": 0, "escritor": "gemini", "biblia": False},
        "claude": {"guion_respaldo": False},               # se activa solo en su prueba
        "montaje": {"ancho": 720, "alto": 1280},           # más rápido; Full HD tiene su propia prueba
    }
    ruta = tmp_path / "config.yaml"
    ruta.write_text(yaml.safe_dump(datos), encoding="utf-8")
    c = cfgmod.cargar(str(ruta), str(tmp_path / "no-existe.env"))
    c["_ruta"] = str(ruta)
    return c


def iniciar_sesion(cfg):
    """Equivale a hacer login: se abre Chrome IGUAL que en el login real (flowbot.chrome),
    se inicia sesión y se cierra ordenadamente; la sesión debe quedar para el bot."""
    from playwright.sync_api import sync_playwright
    from flowbot import chrome

    perfil = cfg["navegador"]["perfil"]
    proc = chrome.lanzar(cfg, perfil, ["--headless=new", "about:blank"], os.devnull)
    try:
        puerto = chrome.esperar_puerto(perfil, proc)
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{puerto}")
            p = b.contexts[0].new_page()
            p.goto(cfg["flow"]["url"].replace("/fx/tools/flow", f"/login?iniciar=1&cuenta={cfg.get('_cuenta', 1)}"))
            b.close()   # solo se desconecta; Chrome se cierra abajo como en el login real
    finally:
        chrome.cerrar(proc, perfil)   # igual que el login real


@pytest.fixture
def claude_falso(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(Path(__file__).parent / "bin") + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-oat01-prueba")
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.json"))
    return tmp_path / "claude.json"


@pytest.fixture(autouse=True)
def _cuotas_gemini_aisladas(tmp_path, monkeypatch):
    """Cada prueba con su propio registro de bloqueos de claves de Gemini."""
    monkeypatch.setenv("FLOWBOT_GEMINI_CUOTAS", str(tmp_path / "gemini_cuotas.json"))
