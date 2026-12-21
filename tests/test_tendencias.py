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
    monkeypatch.setattr(tendencias, "subtitulos", lambda url, *a, **k: f"texto de {url}")
    llamadas = []

    def gemini(cfg_, texto, api_base=None, procesar=lambda d: d, temperatura=1.0):
        llamadas.append(texto)
        if "analista de videos virales" in texto:
            return {"videos": [{"url": "https://yt/a3", "premisa": "el primo traiciona"}]}, "g"
        if "jefe de guionistas" in texto:
            return {"tramas": [{"trama": "El primo Brayitan se queda con la troca del Yefer", "por_que": "traición",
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


def test_actualizar_y_usar_en_el_guion(cfg, youtube):
    d = tendencias.actualizar(cfg, "2026-12-20")
    assert d["analista"] == "g"                                     # sin Claude: lo hace Gemini
    assert [t["trama"] for t in d["tramas"]] == ["El primo Brayitan se queda con la troca del Yefer"]  # solo lo repetido
    assert "texto de https://yt/a3" in youtube[0]                   # Gemini leyó lo que dicen los videos
    assert tendencias.actualizar(cfg, "2026-12-21") is None          # no repite antes de cada_dias
    plan = guion.siguiente_parte(cfg, [])
    assert plan["tropo"] == "El primo Brayitan se queda con la troca del Yefer"
    texto = guion._instrucciones(cfg, 5, [], plan)
    assert "LO QUE ESTÁ FUNCIONANDO AHORA" in texto and "un giro cada 15 s" in texto
    hist = [{"historia": "h", "parte": 3, "tropo": plan["tropo"]}]
    assert guion.siguiente_parte(cfg, hist)["tropo"] != plan["tropo"]    # no repite la misma trama


def test_sintesis_con_claude(cfg, youtube, claude_falso, monkeypatch, tmp_path):
    fake = tmp_path / "claude"
    fake.write_text("#!/usr/bin/env python3\nimport json,sys\nsys.stdin.read()\nprint(json.dumps({'result': json.dumps("
                    "{'tramas':[{'trama':'La Yese llega a la fiesta','evidencia':3}],'funciona':['x']})}))\n")
    fake.chmod(0o755)
    import os
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    d = tendencias.actualizar(cfg, "2026-12-20")
    assert d["analista"] == "claude" and d["tramas"][0]["trama"] == "La Yese llega a la fiesta"


def test_si_youtube_bloquea_no_pasa_nada(cfg, youtube, monkeypatch):
    monkeypatch.setattr(tendencias, "_extraer", lambda *a: (_ for _ in ()).throw(RuntimeError("bloqueado")))
    assert tendencias.actualizar(cfg, "2026-12-20") is None
    assert tendencias.leer(cfg) == {}


def test_episodio_con_tendencias_avisa_por_telegram(cfg, sim, monkeypatch):
    # el guion real va al Gemini simulado; las tendencias usan YouTube falso
    cfg["tendencias"] = {"activo": True, "busquedas": ["babynovelas"], "sintesis_con_claude": False,
                         "minimo_videos": 2}
    monkeypatch.setattr(tendencias, "_extraer", _yt_falso)
    monkeypatch.setattr(tendencias, "subtitulos", lambda url, *a, **k: "")
    real = guion.pedir_json

    def mixto(cfg_, texto, api_base=None, procesar=lambda d: d, temperatura=1.0, **kw):
        if "analista de videos virales" in texto:
            return {"videos": []}, "g"
        if "jefe de guionistas" in texto:
            return {"tramas": [{"trama": "La Yuli descubre el celular del Yefer", "evidencia": 3}]}, "g"
        return real(cfg_, texto, api_base, procesar, temperatura, **kw)
    monkeypatch.setattr(guion, "pedir_json", mixto)
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    textos = [json.dumps(x[1], ensure_ascii=False) for x in sim.telegram]
    assert any("La Yuli descubre el celular del Yefer" in t for t in textos)


def test_lecciones_llegan_al_guion(cfg):
    plan = guion.siguiente_parte(cfg, [])
    assert "LECCIONES DE ESTA CUENTA" in guion._instrucciones(cfg, 5, [], plan)


def test_resumen_del_dia_para_la_revision(cfg, sim, capsys):
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    linea = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("RESUMEN_DIA "))
    r = json.loads(linea[len("RESUMEN_DIA "):])
    assert r["escenas_hechas"] == 5 and r["editor"] == "automatico" and r["duracion"] > 5 and r["titulo"]


def test_tramas_de_romance_se_descartan():
    from flowbot.tendencias import _limpiar
    s = _limpiar({"tramas": [{"trama": "la novia lo engaña con el vecino", "evidencia": 3},
                             {"trama": "boda interrumpida", "evidencia": 4},
                             {"trama": "el primo se roba la herencia", "evidencia": 3}],
                  "ganchos": ["ME CASÉ CON TU EX", "¿QUIÉN ROBÓ LA TROCA?"]})
    assert [t["trama"] for t in s["tramas"]] == ["el primo se roba la herencia"]
    assert s["ganchos"] == ["¿QUIÉN ROBÓ LA TROCA?"]
