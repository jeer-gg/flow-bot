"""29 dic: las novelas pasan de actores a perritos adultos de razas pequeñas (novelas.mundos.perros)."""
import copy
import datetime as dt
import json
import re
from pathlib import Path

import yaml

from flowbot import biblia, director, elenco, estado, guion, main, supervisor
from flowbot import config as cfgmod
from tests.conftest import iniciar_sesion

EJEMPLO = yaml.safe_load(cfgmod.EJEMPLO.read_text(encoding="utf-8"))
PERRITOS = EJEMPLO["novelas"]["mundos"]["perros"]
HOY = dt.date.today().isoformat()


def _con_mundo(cfg):
    cfg["novelas"] = copy.deepcopy(EJEMPLO["novelas"])
    return cfg


def _episodio(cfg, k, temporada, dia=HOY, **extra):
    d = Path(cfg["carpetas"]["salida"]) / f"c{k}" / dia
    d.mkdir(parents=True, exist_ok=True)
    datos = {"clips": {}, "fallidas": [], "enviado": False,
             "episodio": {"titulo": "x", "temporada": temporada, "escenas": []}, **extra}
    (d / "estado.json").write_text(json.dumps(datos), encoding="utf-8")
    return d / "estado.json"


def test_fichas_completas_y_sin_nombres_repetidos():
    g = PERRITOS["guion"]
    nombres = [x for n in PERRITOS["novelas"].values() for x in n["elenco"]]
    assert len(nombres) == len(set(nombres)) == 20
    assert not set(nombres) & set(EJEMPLO["guion"]["personajes"])   # no se confunden con los actores en Flow
    for clave in ("personajes", "perfiles"):
        assert set(g[clave]) == set(nombres), clave
    for clave in ("voces", "voces_flow"):   # los cachorros no hablan
        assert set(g[clave]) == set(nombres) - set(g["cachorros"]), clave
    for n, ficha in g["personajes"].items():   # siempre adultos, nunca cachorros
        if n in g["cachorros"]:
            assert "puppy" in ficha and not re.search(r"\b(adult|senior)\b", ficha), n
        else:
            assert re.search(r"\b(adult|senior)\b", ficha), n
            assert not re.search(r"(?i)pupp|baby|young", ficha), n
        assert not re.search(r"(?i)dress|suit|shirt|jacket|coat|apron|sweater|glasses|human|upright on", ficha), n
        assert re.search(r"collar|bandana|bow", ficha), n
    for n in PERRITOS["novelas"].values():   # dentro de una novela cada voz es distinta
        voces = [g["voces_flow"][x] for x in n["elenco"] if x not in g["cachorros"]]
        assert len(voces) == len(set(voces))


def test_cada_cuenta_cambia_cuando_le_toca(cfg):
    _con_mundo(cfg)
    ruta = _episodio(cfg, 1, "dinero-1")
    _episodio(cfg, 2, "dinero-1-c2")
    c1, c2 = cfgmod.con_novela(cfg, 1), cfgmod.con_novela(cfg, 2)
    assert not c1.get("_mundo") and "Valeria" in c1["guion"]["personajes"]      # termina primero
    assert c2["_mundo"] == "perros" and list(c2["guion"]["personajes"]) == ["Beto", "Renata", "Iván", "Doña Pelusa", "Miga"]
    assert c2["guion"]["temporada"] == "perros-1-c2" and "BILLETE" in c2["guion"]["tema"]
    e = json.loads(ruta.read_text())
    e["enviado"] = True
    ruta.write_text(json.dumps(e))
    assert cfgmod.con_novela(cfg, 1)["_mundo"] == "perros"
    # ya con un episodio de perritos en marcha sigue en perritos
    _episodio(cfg, 1, "perros-1-c1", f"{HOY}-2")
    assert cfgmod.con_novela(cfg, 1)["_mundo"] == "perros"


def test_un_episodio_viejo_detras_del_ultimo_no_frena_el_cambio(cfg):
    _con_mundo(cfg)
    ayer = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    vieja = _episodio(cfg, 4, "dinero-1-c4", ayer)
    _episodio(cfg, 4, "dinero-1-c4", HOY, enviado=True)
    c4 = cfgmod.con_novela(cfg, 4)
    assert c4["_mundo"] == "perros"
    base = Path(c4["carpetas"]["salida"])
    main._apartar_mundo_anterior(c4, base)
    assert json.loads(vieja.read_text())["omitido"]
    assert main._episodio_en_curso(base, HOY, 10) is None


def test_los_textos_hablan_de_perritos_y_no_de_actores(cfg):
    c = cfgmod.con_novela(_con_mundo(cfg), 3)
    plan = {"historia": "", "parte": 1, "total": 1, "final": True, "tropo": "", "nueva": True}
    txt = guion._instrucciones(c, 9, [], plan)
    b = biblia._pedido(c, None, "")
    for t in (txt, b):
        assert "PERROS REALES ADULTOS" in t and "CUATRO" in t and "MUNDO DE ESTA NOVELA" in t and "Lucía" in t
        assert "actores adultos" not in t and "fotorrealista" not in t and "Valeria" not in t
    escena = {"rol": "gancho", "personajes": ["Lucía", "Perla"], "habla": "Lucía", "dialogo": "¿Quién eres tú?",
              "dialogos": [], "planos": [], "efectos": [], "lugar": "a small living room", "accion": "Lucía stares"}
    p = guion.prompt_veo(escena, c)
    assert "Yorkshire" in p and "only animals in the room" in p and "no puppies" in p.lower() and "on four legs" in p and "outfit" not in p.lower()
    assert "Latina" not in p and "ADULT actor" not in p
    f = elenco._pedido(c, "Lucía")
    assert "four legs" in f and "adult person" not in f and "outfit" not in f
    # y las novelas con actores no cambian
    cfg["novelas"]["mundos"] = {}
    viejo = cfgmod.con_novela(cfg, 3)
    assert "ADULTOS guapos" in guion._instrucciones(viejo, 9, [], plan)
    assert "only people in the room" in guion.prompt_veo({**escena, "personajes": ["Paloma"], "habla": "Paloma"}, viejo)


def test_supervisor_y_director_conocen_el_mundo(cfg, clips, tmp_path, monkeypatch):
    from flowbot import claude
    c = cfgmod.con_novela(_con_mundo(cfg), 2)
    c["calidad"]["ver_video"] = False
    pedidos = []
    monkeypatch.setattr(guion, "_claude_listo", lambda: True)
    monkeypatch.setattr(claude, "preguntar", lambda s, p, *a, **k: pedidos.append(p) or '{"veredicto": "ok"}')
    monkeypatch.setitem(supervisor._FALLOS, "claude", 0)
    supervisor.revisar(c, clips[0], {"personajes": ["Beto"], "dialogos": []}, "x", 1, 9, tmp_path)
    assert "sale un humano" in pedidos[0] and "Dachshund" in pedidos[0]
    monkeypatch.setattr(director, "_ver_episodio", lambda *a: {})
    director.revisar_episodio(c, clips[0], {"titulo": "t", "escenas": []}, tmp_path, HOY)
    assert "PERROS REALES ADULTOS" in pedidos[1]
    assert director._ruta(c).name == "aprendizaje-perros.json"


def test_el_estado_guarda_lo_del_mundo_nuevo(tmp_path):
    d = tmp_path / "episodios" / "c2"
    d.mkdir(parents=True)
    for n in ("proyecto_flow.txt", "proyecto_flow-perros.txt", "aprendizaje.json", "aprendizaje-perros.json"):
        (d / n).write_text("x")
    rutas = {Path(r).name for r in estado.seleccionar(tmp_path)}
    assert {"proyecto_flow-perros.txt", "aprendizaje-perros.json", "aprendizaje.json", "proyecto_flow.txt"} <= rutas


def test_corrida_completa_con_perritos(cfg, sim):
    """La cuenta 2 aparta su episodio de actores y empieza el de perritos en un proyecto nuevo de Flow."""
    _con_mundo(cfg)
    cfg["guion"]["biblia"] = False
    vieja = _episodio(cfg, 2, "dinero-1-c2")
    c1 = _episodio(cfg, 1, "perros-1-c1", "2020-01-01", enviado=True)
    assert c1.exists()
    sim.creditos_cuenta = {"1": 20, "2": 20}
    iniciar_sesion(cfg)
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    assert main.correr(cfg, HOY) == main.SALIDA_OK
    assert "perros" in json.loads(vieja.read_text())["omitido"]
    de2 = [g for g in sim.generaciones if g["cuenta"] == "2" and "error" not in g]
    assert de2 and all("dog" in g["prompt"] and "Fernanda" not in g["prompt"] for g in de2)
    base = Path(cfg["carpetas"]["salida"]) / "c2"
    nuevo = json.loads((base / f"{HOY}-2" / "estado.json").read_text())
    assert nuevo["episodio"]["temporada"] == "perros-1-c2" and nuevo["clips"]


def test_flow_crea_los_personajes_sin_foto_y_las_escenas_los_usan(cfg, sim, monkeypatch):
    """29 dic: sin clave de pago de Gemini, Flow genera la imagen de cada perrito (0 créditos), queda guardado con
    su voz y las escenas lo usan. La acción "personajes" no genera videos."""
    _con_mundo(cfg)
    cfg["guion"]["biblia"] = False
    cfg["elenco"] = {"fotos": True, "referencias": True, "aceptar_derechos": True, "personajes_flow": True,
                     "generar_en_flow": True, "espera_imagen": 20}
    monkeypatch.setattr(elenco, "_claves", lambda c: [])          # ninguna clave hace fotos
    sim.modo.update({"agente": True})
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    assert main.crear_personajes(cfgmod.con_cuenta(cfg, 2)) == main.SALIDA_OK
    assert [p["nombre"] for p in sim.personajes] == ["Beto", "Renata", "Iván", "Doña Pelusa", "Miga"]
    assert all(p["voz"] == PERRITOS["guion"]["voces_flow"].get(p["nombre"], "") for p in sim.personajes)
    assert "Dachshund" in sim.personajes[0]["desc"] and not sim.generaciones
    assert elenco.foto(cfgmod.con_novela(cfg, 2), "Beto")
    monkeypatch.setattr(cfgmod, "cuentas_activas", lambda c: [2])
    sim.creditos_cuenta = {"2": 20}
    assert main.correr(cfg, HOY) == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    assert gens and any(a.startswith("pj:") for a in gens[0]["adjuntos"])


def test_forzar_vuelve_a_probar_una_cuenta_marcada_sin_creditos(tmp_path, monkeypatch):
    import os
    main._marca(tmp_path, 2).write_text(HOY)
    os.utime(main._marca(tmp_path, 2), (main._ARRANQUE - 60,) * 2)
    assert main._sin_creditos_cuenta(tmp_path, HOY, 2)
    monkeypatch.setenv("FLOWBOT_FORZAR", "1")
    assert not main._sin_creditos_cuenta(tmp_path, HOY, 2)
    main._marca(tmp_path, 2).write_text(HOY)                     # se acabaron en ESTA corrida: sí cuenta
    os.utime(main._marca(tmp_path, 2), (main._ARRANQUE + 5, main._ARRANQUE + 5))
    assert main._sin_creditos_cuenta(tmp_path, HOY, 2)


def test_marca_sin_creditos_se_vuelve_a_probar_a_las_horas(tmp_path):
    import os
    import time
    m = main._marca(tmp_path, 3)
    m.write_text(HOY)
    assert main._sin_creditos_cuenta(tmp_path, HOY, 3)
    os.utime(m, (time.time() - 3 * 3600,) * 2)
    assert not main._sin_creditos_cuenta(tmp_path, HOY, 3)


def test_la_toma_pendiente_se_revisa_otra_vez_y_se_usa(cfg, sim, clips, monkeypatch):
    """30 dic: la primera toma se mandó a rehacer por la marca de agua de Flow y ya no había créditos."""
    import shutil
    c = cfgmod.con_novela(_con_mundo(cfg), 3)
    base = Path(c["carpetas"]["salida"])
    escena = {"rol": "gancho", "personajes": ["Lucía"], "habla": "Lucía", "dialogo": "x", "dialogos": [], "planos": [],
              "efectos": [], "lugar": "", "accion": "Lucía looks"}
    ruta = _episodio(cfg, 3, "perros-1-c3", tomas={"0": [["clips/escena_01_toma1.mp4", {"veredicto": "rehacer"}]]})
    e = json.loads(ruta.read_text())
    e["episodio"]["escenas"] = [escena]
    ruta.write_text(json.dumps(e))
    (ruta.parent / "clips").mkdir()
    shutil.copyfile(clips[0], ruta.parent / "clips" / "escena_01_toma1.mp4")
    monkeypatch.setattr(supervisor, "revisar", lambda *a, **k: {"veredicto": "rehacer", "problemas": ["humano"]})
    main._reconsiderar_tomas(c, base, HOY)
    e = json.loads(ruta.read_text())
    assert not e["clips"] and e["tomas"]["0"][0][1]["reconsiderada"]
    e["tomas"]["0"][0][1] = {"veredicto": "rehacer"}
    ruta.write_text(json.dumps(e))
    monkeypatch.setattr(supervisor, "revisar", lambda *a, **k: {"veredicto": "ok", "problemas": []})
    main._reconsiderar_tomas(c, base, HOY)
    e = json.loads(ruta.read_text())
    assert e["clips"] == {"0": "clips/escena_01.mp4"} and not e["tomas"]
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 2


def test_el_cachorro_solo_cambia_el_estilo_de_sus_escenas(cfg):
    c = cfgmod.con_novela(_con_mundo(cfg), 2)
    g = c["guion"]
    assert g["cachorros"] == ["Miga"] and "Miga" not in g["principales"]
    escena = {"rol": "pista", "personajes": ["Beto", "Miga"], "habla": "Beto", "dialogo": "", "dialogos": [], "planos": [],
              "efectos": [], "lugar": "", "accion": "Miga drops a torn envelope"}
    con, sin = guion.prompt_veo(escena, c), guion.prompt_veo({**escena, "personajes": ["Beto"]}, c)
    assert "no puppies" not in con and "Miga is a real tiny baby puppy" in con and "ADULT" not in con
    assert "no puppies" in sin and "baby puppy" not in sin
    assert "healthy puppy" in elenco._pedido(c, "Miga") and "not a puppy" not in elenco._pedido(c, "Miga")
    assert "not a puppy" in elenco._pedido(c, "Beto")
    m = guion._mundo(g)
    assert "CACHORROS: Miga" in m and "Nunca participa del romance" in m
    assert "CACHORROS" not in guion._mundo({**g, "cachorros": []})


def test_el_cachorro_entra_en_los_capitulos_que_faltan(cfg, monkeypatch):
    c = cfgmod.con_novela(_con_mundo(cfg), 2)
    c["guion"]["biblia"] = True
    caps = [{"n": i, "escenario": "panaderia", "personajes": ["Beto", "Renata"], "sinopsis": f"cap {i}", "termina_en": "x"}
            for i in range(1, 13)]
    vieja = {"titulo": "El Billete", "premisa": "p", "conflicto_central": "c", "escenarios": {"panaderia": "a bakery"},
             "personajes": {"Beto": {"quiere": "a", "secreto": "b", "relaciones": "c"}}, "capitulos": caps}
    biblia._guardar(c, [vieja])
    hist = [{"historia": "El Billete", "temporada": "perros-1-c2", "resumen": "r", "cliffhanger": "k"}]
    nuevos = [dict(x, sinopsis=x["sinopsis"] + " nuevo", personajes=["Beto", "Miga"] if x["n"] in (4, 8) else x["personajes"])
              for x in caps[1:]]
    monkeypatch.setattr(guion, "_claude_listo", lambda: True)
    pedidos = []

    def falso(cfg_, texto, procesar, paso=""):
        pedidos.append(texto)
        return procesar({"personajes": {"Miga": {"quiere": "a", "secreto": "b", "relaciones": "c"}}, "capitulos": nuevos}), "m"
    monkeypatch.setattr(guion, "_pedir_json_claude", falso)
    p = biblia.plan(c, hist)
    b = biblia.leer(c)[-1]
    assert p["capitulo"] == 2 and b["capitulos"][0]["sinopsis"] == "cap 1" and "Miga" in b["capitulos"][3]["personajes"]
    assert "Miga" in b["personajes"] and len(pedidos) == 1
    biblia.plan(c, hist)
    assert len(pedidos) == 1                                      # una sola vez
    # si sale en todos los capítulos no se acepta, y la novela sigue con su plan de antes
    biblia._guardar(c, [vieja])
    nuevos[:] = [dict(x, personajes=["Beto", "Miga"]) for x in nuevos]
    monkeypatch.setattr(guion, "pedir_json", lambda *a, **k: (_ for _ in ()).throw(guion.ErrorGuion("no")))
    assert biblia.plan(c, hist)["capitulo"] == 2 and "Miga" not in biblia.leer(c)[-1]["personajes"]


def test_los_cachorros_no_hablan(cfg):
    c = cfgmod.con_novela(_con_mundo(cfg), 2)
    ep = {"titulo": "t", "escenarios": {"x": "a bakery"}, "escenas": [
        {"escenario": "x", "personajes": ["Miga", "Beto"], "habla": "Miga", "accion": "Miga sleeps",
         "planos": [{"tipo": "close-up", "segundos": 4, "accion": "a", "dice": 0}, {"tipo": "close-up", "segundos": 4, "accion": "b", "dice": 1}],
         "dialogos": [{"habla": "Miga", "linea": "papá"}, {"habla": "Beto", "linea": "Ven aquí, chiquito"}]}]}
    e = guion.validar_episodio(ep, c, 1)["escenas"][0]
    assert [d["habla"] for d in e["dialogos"]] == ["Beto"] and e["habla"] == "Beto"
    assert [p["dice"] for p in e["planos"]] == [None, 0]
