"""El supervisor nunca rompe la corrida: con Claude/Gemini caídos el clip se acepta y deja de insistir."""
import shutil
from pathlib import Path

import pytest

from flowbot import supervisor

ESCENA = {"personajes": ["Rodrigo"], "lugar": "taller", "dialogos": [{"habla": "Rodrigo", "linea": "Hola"}]}


@pytest.fixture
def clip(tmp_path):
    import subprocess
    c = tmp_path / "escena_01.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=360x640:d=8:r=24",
                    "-f", "lavfi", "-i", "sine=d=8", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                    str(c)], check=True)
    supervisor._FALLOS.update(claude=0, gemini=0)
    return str(c)


def _cfg(cfg):
    cfg["calidad"] = {"supervisar": True, "ver_video": True}
    return cfg


def test_claude_con_limite_acepta_y_se_apaga(cfg, clip, tmp_path, claude_falso, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", "limite")
    monkeypatch.setattr(supervisor, "ver_video", lambda *a, **k: {})
    r = supervisor.revisar(_cfg(cfg), clip, ESCENA, "prompt", 1, 3, tmp_path)
    assert r["veredicto"] == "ok"
    assert supervisor._FALLOS["claude"] >= supervisor.MAX_FALLOS
    llamadas = []
    monkeypatch.setattr("flowbot.claude.preguntar", lambda *a, **k: llamadas.append(1) or "{}")
    assert supervisor.revisar(_cfg(cfg), clip, ESCENA, "prompt", 2, 3, tmp_path)["veredicto"] == "ok"
    assert llamadas == []        # ya no insiste


def test_respuesta_basura_acepta(cfg, clip, tmp_path, monkeypatch):
    monkeypatch.setattr("flowbot.guion._claude_listo", lambda: True)
    monkeypatch.setattr(supervisor, "ver_video", lambda *a, **k: {})
    monkeypatch.setattr("flowbot.claude.preguntar", lambda *a, **k: "no sé")
    r = supervisor.revisar(_cfg(cfg), clip, ESCENA, "prompt", 1, 3, tmp_path)
    assert r["veredicto"] == "ok" and supervisor._FALLOS["claude"] == 1


def test_gemini_caido_no_frena_y_se_apaga(cfg, clip, tmp_path, monkeypatch):
    from flowbot import guion
    def caido(*a, **k):
        raise guion.ErrorGuion("503")
    monkeypatch.setattr(guion, "pedir_json", caido)
    assert supervisor.ver_video(cfg, clip, "x") == {}
    assert supervisor.ver_video(cfg, clip, "x") == {}
    monkeypatch.setattr(guion, "pedir_json", lambda *a, **k: pytest.fail("no debía llamar"))
    assert supervisor.ver_video(cfg, clip, "x") == {}


def test_veredicto_y_hoja(cfg, clip, tmp_path, monkeypatch):
    vistos = {}
    monkeypatch.setattr("flowbot.guion._claude_listo", lambda: True)
    monkeypatch.setattr(supervisor, "ver_video", lambda *a, **k: {"lo_que_pasa": "x", "problemas": ["logo"]})
    def pregunta(sistema, pedido, carpeta, modelo, **k):
        vistos["pedido"] = pedido
        return '```json\n{"veredicto": "rehacer", "problemas": ["logo visible"], "correccion": "no logo", "nota_continuidad": "Rodrigo left"}\n```'
    monkeypatch.setattr("flowbot.claude.preguntar", pregunta)
    r = supervisor.revisar(_cfg(cfg), clip, ESCENA, "prompt", 1, 3, tmp_path, clip_anterior=clip)
    assert r["veredicto"] == "rehacer" and r["correccion"] == "no logo"
    assert "escena_01_hoja.jpg" in vistos["pedido"] and "previo_01" in vistos["pedido"]
    assert "Gemini vio el clip COMPLETO" in vistos["pedido"]
    supervisor.guardar(tmp_path, 1, r)
    assert supervisor.notas(tmp_path) == ["Rodrigo left"]


def test_elegir_sin_claude_gana_la_mejor_revision(tmp_path, monkeypatch):
    from flowbot import supervisor
    monkeypatch.setattr(supervisor, "_FALLOS", {"claude": 99})
    tomas = [("a.mp4", {"veredicto": "rehacer", "calidad": 9, "problemas": ["extra"]}),
             ("b.mp4", {"veredicto": "ok", "calidad": 6, "problemas": []}),
             ("c.mp4", {"veredicto": "ok", "calidad": 5, "problemas": ["luz"]})]
    j, _ = supervisor.elegir({"guion": {"personajes": {}}}, tomas, {"personajes": []}, 1, tmp_path)
    assert j == 1
    assert supervisor.elegir({}, tomas[:1], {}, 1, tmp_path)[0] == 0
