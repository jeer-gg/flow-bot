"""Tendencias: qué está funcionando en el género y cómo lo usa el guionista (sin internet)."""
import json

import pytest

from flowbot import guion, main, tendencias
from tests.conftest import iniciar_sesion

CANAL_A = [{"titulo": f"Bebés novela {i}", "vistas": 10_000 + i, "canal_id": "A", "canal": "Novelitas",
            "url": f"https://yt/a{i}"} for i in range(10)]
CANAL_A[3] = {**CANAL_A[3], "titulo": "Su primo le roba la novia", "vistas": 900_000}   # outlier 90x


def _yt_falso(url, cuantos):
    if url.startswith("ytsearch"):
        return [{"titulo": "Babynovela boda", "vistas": 2_000_000, "canal_id": "B", "canal": "Otro", "url": "https://yt/b1"},
                {"titulo": "Novela chica", "vistas": 5_000, "canal_id": "A", "canal": "Novelitas", "url": "https://yt/a99"}]
    if "/channel/A/" in url:
        return CANAL_A
    raise RuntimeError("Sign in to confirm you're not a bot")


@pytest.fixture
def youtube(monkeypatch, cfg):
    cfg["tendencias"] = {"activo": True, "cada_dias": 3, "busquedas": ["babynovelas"], "vistas_minimas": 300000,
                         "multiplo_minimo": 3, "con_subtitulos": 5, "sintesis_con_claude": True,
                         "minimo_videos": 2}
    monkeypatch.setattr(tendencias, "_extraer", _yt_falso)
    monkeypatch.setattr(tendencias, "medir_ritmo", lambda url, *a, **k: {"plano": 1.3, "duracion": 70})
    monkeypatch.setattr(tendencias, "subtitulos", lambda url, *a, **k: f"texto de {url}")
    llamadas = []

    def gemini(cfg_, texto, api_base=None, procesar=lambda d: d, temperatura=1.0):
        llamadas.append(texto)
        if "analista de videos virales" in texto:
            return {"videos": [{"url": "https://yt/a3", "premisa": "el primo traiciona"}]}, "g"
        if "jefe de guionistas" in texto:
            return {"tramas": [{"trama": "El primo Toño se queda con la troca del Rodrigo", "por_que": "traición",
                                "evidencia": 4},
                               {"trama": "Trama de un solo video", "evidencia": 1}],
                    "ganchos": ["Empezar con una acusación"], "funciona": ["un giro cada 15 s"],
                    "evitar": ["finales felices sin giro"]}, "g"
        return procesar(json.loads('{"titulo": "x", "escenas": []}')), "g"
    monkeypatch.setattr(guion, "pedir_json", gemini)
    return llamadas


def test_outliers_de_canal_primero(cfg, youtube):
    videos = tendencias.buscar(cfg)
    assert videos[0]["titulo"] == "Su primo le roba la novia" and videos[0]["veces"] > 50
    assert {v["url"] for v in videos} == {"https://yt/a3", "https://yt/b1"}    # sin los de pocas vistas


def test_canal_sin_pestana_de_shorts_usa_videos(cfg, youtube, monkeypatch):
    # 22-dic: 4 de los mejores canales fallaron con "This channel does not have a shorts tab"
    pedidas = []

    def yt(url, cuantos):
        pedidas.append(url)
        if url.endswith("/channel/A/shorts"):
            raise RuntimeError("[youtube:tab] A: This channel does not have a shorts tab")
        if url.endswith("/channel/A/videos"):
            return CANAL_A
        return _yt_falso(url, cuantos)
    monkeypatch.setattr(tendencias, "_extraer", yt)
    videos = tendencias.buscar(cfg)
    assert any(u.endswith("/channel/A/videos") for u in pedidas)
    assert videos[0]["titulo"] == "Su primo le roba la novia"
    assert not any(u.endswith("/channel/B/videos") for u in pedidas)   # otros errores no reintentan


def test_actualizar_y_usar_en_el_guion(cfg, youtube, monkeypatch):
    import random
    monkeypatch.setattr(random, "random", lambda: 0.0)   # la mitad de las veces va la trama de moda: aquí sí
    d = tendencias.actualizar(cfg, "2026-12-20")
    assert d["analista"] == "g"                                     # sin Claude: lo hace Gemini
    assert [t["trama"] for t in d["tramas"]] == ["El primo Toño se queda con la troca del Rodrigo"]  # solo lo repetido
    assert "texto de https://yt/a3" in youtube[0]                   # Gemini leyó lo que dicen los videos
    assert tendencias.actualizar(cfg, "2026-12-21") is None          # no repite antes de cada_dias
    plan = guion.siguiente_parte(cfg, [])
    assert plan["tropo"] == "El primo Toño se queda con la troca del Rodrigo"
    texto = guion._instrucciones(cfg, 5, [], plan)
    assert "LO QUE ESTÁ FUNCIONANDO AHORA" in texto and "un giro cada 15 s" in texto
    hist = [{"historia": "h", "parte": 3, "tropo": plan["tropo"]}]
    assert guion.siguiente_parte(cfg, hist)["tropo"] != plan["tropo"]    # no repite la misma trama


def test_sintesis_con_claude(cfg, youtube, claude_falso, monkeypatch, tmp_path):
    fake = tmp_path / "claude"
    fake.write_text("#!/usr/bin/env python3\nimport json,sys\nsys.stdin.read()\nprint(json.dumps({'result': json.dumps("
                    "{'tramas':[{'trama':'La Fernanda llega a la fiesta','evidencia':3}],'funciona':['x']})}))\n")
    fake.chmod(0o755)
    import os
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    d = tendencias.actualizar(cfg, "2026-12-20")
    assert d["analista"] == "claude" and d["tramas"][0]["trama"] == "La Fernanda llega a la fiesta"


def test_si_youtube_bloquea_no_pasa_nada(cfg, youtube, monkeypatch):
    monkeypatch.setattr(tendencias, "_extraer", lambda *a: (_ for _ in ()).throw(RuntimeError("bloqueado")))
    assert tendencias.actualizar(cfg, "2026-12-20") is None
    assert tendencias.leer(cfg) == {}


def test_episodio_con_tendencias_avisa_por_telegram(cfg, sim, monkeypatch):
    # el guion real va al Gemini simulado; las tendencias usan YouTube falso
    cfg["tendencias"] = {"activo": True, "busquedas": ["babynovelas"], "sintesis_con_claude": False,
                         "minimo_videos": 2}
    monkeypatch.setattr(tendencias, "_extraer", _yt_falso)
    monkeypatch.setattr(tendencias, "medir_ritmo", lambda url, *a, **k: {"plano": 1.3, "duracion": 70})
    monkeypatch.setattr(tendencias, "subtitulos", lambda url, *a, **k: "")
    real = guion.pedir_json

    def mixto(cfg_, texto, api_base=None, procesar=lambda d: d, temperatura=1.0, **kw):
        if "analista de videos virales" in texto:
            return {"videos": []}, "g"
        if "jefe de guionistas" in texto:
            return {"tramas": [{"trama": "La Valeria descubre el celular del Rodrigo", "evidencia": 3}]}, "g"
        return real(cfg_, texto, api_base, procesar, temperatura, **kw)
    monkeypatch.setattr(guion, "pedir_json", mixto)
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    textos = [json.dumps(x[1], ensure_ascii=False) for x in sim.telegram]
    assert any("La Valeria descubre el celular del Rodrigo" in t for t in textos)


def test_lecciones_llegan_al_guion(cfg):
    plan = guion.siguiente_parte(cfg, [])
    assert "LECCIONES DE ESTA CUENTA" in guion._instrucciones(cfg, 5, [], plan)


def test_resumen_del_dia_para_la_revision(cfg, sim, capsys):
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    linea = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("RESUMEN_DIA "))
    r = json.loads(linea[len("RESUMEN_DIA "):])
    assert r["escenas_hechas"] == 5 and r["editor"] == "automatico" and r["duracion"] > 5 and r["titulo"]



def test_ritmo_de_los_exitos_llega_al_editor(cfg, tmp_path):
    """Se mide cada cuánto cortan los videos que funcionan y el editor usa ese ritmo."""
    import subprocess
    from flowbot import tendencias
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x568:d=4:r=30",
                    "-f", "lavfi", "-i", "color=red:s=320x568:d=4:r=30", "-f", "lavfi",
                    "-i", "smptebars=s=320x568:d=4:r=30", "-filter_complex", "[0][1][2]concat=n=3:v=1",
                    str(video)], check=True)
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(video), "-an", "-vf", "scale=180:-2,scdet=threshold=12",
                        "-f", "null", "-"], capture_output=True, text=True)
    assert r.stderr.count("lavfi.scd.time") == 2                     # 3 planos = 2 cortes
    assert tendencias.ritmo_promedio([{"plano": 1.2, "duracion": 70}, {"plano": 1.0, "duracion": 65},
                                      {"plano": 30, "duracion": 60}, None])["plano"] == 1.2
    tendencias.ruta(cfg).parent.mkdir(parents=True, exist_ok=True)
    tendencias.ruta(cfg).write_text('{"tramas": [], "ritmo": {"plano": 1.1, "duracion": 72, "videos": 4}}')
    b = tendencias.bloque_editor(cfg)
    assert "1.1 s" in b and "4 novelas" in b and "72 s" in b
    tendencias.ruta(cfg).write_text('{"tramas": []}')
    assert tendencias.bloque_editor(cfg) == ""
