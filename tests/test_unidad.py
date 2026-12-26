"""Pruebas de las piezas sueltas: config, guion, montaje y Telegram."""
import copy
import os
import subprocess

import pytest
import yaml

from flowbot import config as cfgmod
from flowbot import guion, montaje
from flowbot.telegram import Telegram


# ---------- config ----------
def test_escenas_por_dia_por_defecto(cfg):
    assert cfgmod.escenas_por_dia(cfg) == 5  # 50 créditos / 10 (Lite) = 5


@pytest.mark.parametrize("cambios,esperado", [
    ({"flow": {"salidas_por_prompt": 2}}, 2),       # 2 salidas = 20 por escena
    ({"creditos": {"costo_por_clip": 20}}, 2),      # Veo Fast
    ({"creditos": {"maximo_escenas": 3}}, 3),
    ({"creditos": {"diarios": 1000}}, 9),           # tope de escenas (episodio de más de 1 min)
])
def test_escenas_por_dia_variantes(cfg, cambios, esperado):
    c = copy.deepcopy(cfg)
    for k, v in cambios.items():
        c[k].update(v)
    assert cfgmod.escenas_por_dia(c) == esperado


@pytest.mark.parametrize("cambios,texto", [
    ({"flow": {"formato": "4:3"}}, "formato"),
    ({"flow": {"salidas_por_prompt": 7}}, "salidas"),
    ({"creditos": {"diarios": 5}}, "no alcanza"),
    ({"guion": {"personajes": {}}}, "personajes"),
    ({"montaje": {"musica": "/no/existe.mp3"}}, "música"),
])
def test_config_invalida(tmp_path, cambios, texto):
    ruta = tmp_path / "c.yaml"
    ruta.write_text(yaml.safe_dump(cambios))
    with pytest.raises(cfgmod.ErrorConfig, match=texto):
        cfgmod.cargar(str(ruta), str(tmp_path / "x.env"))


def test_lee_env(tmp_path, monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text('# comentario\nTELEGRAM_BOT_TOKEN="abc:123"\nTELEGRAM_CHAT_ID=55\n')
    c = cfgmod.cargar(str(tmp_path / "no.yaml"), str(env))
    assert c["secretos"]["telegram_token"] == "abc:123"
    assert cfgmod.faltan_secretos(c) == ["GEMINI_API_KEY"]


# ---------- guion ----------
def test_validar_episodio_limpia(cfg):
    ep = {"titulo": "T", "escenas": [
        {"personajes": ["Rodrigo", "Inventado"], "habla": "Valeria",
         "dialogo": 'uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince "dieciseis"',
         "accion": "cries"},
        {"personajes": ["Leonardo"], "dialogo": "", "accion": "laughs"},
    ]}
    out = guion.validar_episodio(ep, cfg, 2)
    e1 = out["escenas"][0]
    assert e1["personajes"] == ["Rodrigo", "Valeria"]        # quita el inventado, agrega a quien habla
    assert len(e1["dialogo"].split()) == 8 and not e1["dialogo"].endswith("...")   # 8 palabras por línea
    assert '"' not in e1["dialogo"]
    assert out["escenas"][1]["habla"] == "Leonardo"


@pytest.mark.parametrize("ep", [
    {"escenas": []},
    {"titulo": "T", "escenas": [{"personajes": ["Nadie"], "accion": "x"}]},
    {"titulo": "T", "escenas": [{"personajes": ["Rodrigo"], "accion": ""}]},
    {"titulo": "T", "escenas": [{"personajes": ["Rodrigo"], "accion": "x"}]},  # pide 2, da 1
])
def test_validar_episodio_rechaza(cfg, ep):
    with pytest.raises(guion.ErrorGuion):
        guion.validar_episodio(ep, cfg, 2)


def test_prompt_veo_usa_fichas_fijas(cfg):
    e = {"personajes": ["Rodrigo", "Valeria"], "habla": "Valeria", "dialogo": "¡Ese biberón es mío!", "accion": "fight"}
    p = guion.prompt_veo(e, cfg)
    assert cfg["guion"]["personajes"]["Rodrigo"].strip() in p
    assert cfg["guion"]["personajes"]["Valeria"].strip() in p
    assert '"¡Ese biberón es mío!"' in p and "no subtitles" in p


def test_gemini_salta_modelo_roto_y_lee_markdown(cfg, sim):
    sim.gemini["rotos"].add("gemini-3.6-flash")
    sim.gemini["envoltura"] = True
    ep = guion.escribir_episodio(cfg, 5, ["Historia vieja"], os.environ["FLOWBOT_GEMINI_API"])
    assert ep["modelo"] == "gemini-3.5-flash"
    assert len(ep["escenas"]) == 5
    assert sim.gemini["llamadas"][:2] == ["gemini-3.6-flash", "gemini-3.5-flash"]


def test_gemini_todo_falla(cfg, sim):
    sim.gemini["rotos"].update(cfg["guion"]["modelos"])
    with pytest.raises(guion.ErrorGuion, match="ningún modelo"):
        guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])


# ---------- montaje ----------
def test_montaje_normaliza_todo(cfg, clips, tmp_path):
    final = montaje.montar([(clips[0], "¡Tú me engañaste con la vecina del piso dos!"),
                            (clips[1], "Horizontal"), (clips[2], "Sin audio {raro}")],
                           str(tmp_path / "final.mp4"), cfg)
    i = montaje.info(final)
    assert (i["ancho"], i["alto"]) == (720, 1280)
    assert i["audio"]
    assert 23.0 <= i["duracion"] <= 25.5


def test_montaje_con_musica(cfg, clips, tmp_path):
    musica = tmp_path / "m.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
                    str(musica)], check=True)
    cfg["montaje"]["musica"] = str(musica)
    final = montaje.montar([(clips[0], "hola"), (clips[2], "")], str(tmp_path / "f.mp4"), cfg)
    i = montaje.info(final)
    assert i["audio"] and 15.0 <= i["duracion"] <= 17.0


def test_subtitulo_se_ve(cfg, clips, tmp_path):
    """Compara un fotograma con y sin subtítulo: tienen que ser distintos."""
    cfg["montaje"]["subtitulos"] = True
    montaje.preparar_clip(clips[0], str(tmp_path / "con.mp4"), "TEXTO GRANDE DE PRUEBA", cfg)
    cfg["montaje"]["subtitulos"] = False
    montaje.preparar_clip(clips[0], str(tmp_path / "sin.mp4"), "TEXTO GRANDE DE PRUEBA", cfg)

    def cuadro(r):
        return subprocess.run(["ffmpeg", "-v", "error", "-ss", "3", "-i", r, "-frames:v", "1",
                               "-vf", "crop=720:300:0:850", "-f", "rawvideo", "-"], capture_output=True).stdout
    assert cuadro(str(tmp_path / "con.mp4")) != cuadro(str(tmp_path / "sin.mp4"))


# ---------- telegram ----------
def test_telegram_video_y_mensaje(sim, clips):
    tg = Telegram("TOKEN-PRUEBA", "777", sim.url)
    tg.mensaje("hola")
    tg.video(clips[0], "titulo")
    metodos = [m for m, _, _ in sim.telegram]
    assert metodos == ["sendMessage", "sendVideo"]
    _, datos, archivos = sim.telegram[1]
    assert datos["caption"] == "titulo" and datos["chat_id"] == "777"
    assert archivos["video"][4:8] == b"ftyp"


def test_telegram_token_malo(sim):
    tg = Telegram("TOKEN-MALO", "777", sim.url)
    with pytest.raises(RuntimeError, match="Unauthorized"):
        tg.mensaje("x")
    tg.avisar("esto no debe lanzar")  # los avisos nunca tumban el bot


def test_formato_maestro_planos_voces_tonos(cfg):
    """Prompt maestro: multi-shot, 1-2 líneas con tono, voz fija del personaje y efectos."""
    ep = {"titulo": "El Rodrigo pone una taquería pero llega la Fernanda", "escenas": [{
        "personajes": ["Rodrigo", "Fernanda", "Inventada"], "lugar": "taco stand at night",
        "planos": [{"tipo": "close-up", "segundos": 2, "accion": "Rodrigo flips a tortilla"},
                   {"tipo": "medium shot", "segundos": "9", "accion": "Fernanda slams the counter"},
                   {"tipo": "x", "accion": ""}, "basura"],
        "dialogos": [{"habla": "Fernanda", "linea": "¿Y esta quién es, Rodrigo?", "tono": "furious, jealous"},
                     {"habla": "Rodrigo", "linea": "Es la del gas, mi reina", "tono": "nervous"},
                     {"habla": "Valeria", "linea": "tercera línea sobra"}],
        "efectos": ["sizzling grill"]}]}
    import copy
    ep2 = copy.deepcopy(ep)
    cfg["guion"]["un_hablante"] = False
    e = guion.validar_episodio(ep, cfg, 1)["escenas"][0]
    assert e["personajes"] == ["Rodrigo", "Fernanda"]
    assert [p["segundos"] for p in e["planos"]] == [4, 4]          # 2 planos válidos, acotados y estirados a 8 s
    assert [l["habla"] for l in e["dialogos"]] == ["Fernanda", "Rodrigo"]  # máximo 2 líneas
    assert e["accion"]                                              # se arma con los planos
    p = guion.prompt_veo(e, cfg)
    assert cfg["guion"]["voces"]["Fernanda"] in p and cfg["guion"]["voces"]["Rodrigo"] in p
    assert "furious, jealous" in p and "[00:04-00:08] Medium shot" in p and "sizzling grill" in p
    assert cfg["guion"]["personajes"]["Fernanda"].strip() in p
    assert "no music" in p
    # 26 dic: una sola voz por clip (Flow fija una voz; la segunda salía distinta cada vez)
    cfg["guion"]["un_hablante"] = True
    e2 = guion.validar_episodio(ep2, cfg, 1)["escenas"][0]
    assert {l["habla"] for l in e2["dialogos"]} == {"Rodrigo"}
    assert "Fernanda" in e2["personajes"]                          # sigue en cuadro, reacciona en silencio
    assert "¿Y esta quién es" not in guion.prompt_veo(e2, cfg)


def test_instrucciones_usan_el_maestro(cfg):
    plan = guion.siguiente_parte(cfg, [])
    t = guion._instrucciones(cfg, 5, [], plan)
    for clave in ("REGLA DE ORIGINALIDAD", "ACTO 1", "Leonardo", "Todo tiene un precio, cariño", "dialogos", "planos"):
        assert clave in t
    plan3 = {**plan, "parte": 3, "final": True, "nueva": False, "historia": "X"}
    assert "ACTO 4" in guion._instrucciones(cfg, 5, [], plan3)
    plan2 = {**plan, "parte": 2, "final": False, "nueva": False, "historia": "X"}
    assert "ACTO 3" in guion._instrucciones(cfg, 5, [], plan2)


def test_estado_guarda_los_perfiles_de_todas_las_cuentas(tmp_path):
    from flowbot import estado
    for nombre in ("perfil-chromium", "perfil-chromium-2"):
        (tmp_path / nombre / "Default").mkdir(parents=True)
        (tmp_path / nombre / "Default" / "Cookies").write_text("x")
        (tmp_path / nombre / "Default" / "Cache").mkdir()
        (tmp_path / nombre / "Default" / "Cache" / "basura").write_text("y")
    archivos = {str(p.relative_to(tmp_path)) for p in estado._perfil(tmp_path)}
    assert archivos == {"perfil-chromium/Default/Cookies", "perfil-chromium-2/Default/Cookies"}


def test_temporada_nueva_empieza_historia_nueva(cfg):
    """La historia de bebés quedó a medias (parte 2 de 3): con la temporada nueva no se continúa."""
    vieja = [{"historia": "El Impostor de la Guardería", "parte": 2, "tropo": "gemelo"}]
    plan = guion.siguiente_parte(cfg, vieja)
    assert plan["nueva"] and plan["parte"] == 1
    sigue = [{"historia": "Amor en el taller", "parte": 1, "tropo": "x", "temporada": cfg["guion"]["temporada"]}]
    assert guion.siguiente_parte(cfg, sigue)["parte"] == 2


def test_prompt_con_actores_adultos(cfg):
    e = {"personajes": ["Rodrigo", "Valeria"], "habla": "Valeria", "dialogo": "No me hagas esto", "accion": "x"}
    p = guion.prompt_veo(e, cfg)
    assert "handsome Latino man about 30" in p and "beautiful Latina woman about 27" in p
    assert "ADULT actor" in p and "no children" in p.lower()
    assert "toddler" not in p.lower() and "baby" not in p.lower()


def test_video_largo_se_achica_para_telegram(tmp_path):
    """Un episodio de más de 1 min puede pasar de 49 MB: se recomprime para que Telegram lo acepte."""
    ruta = str(tmp_path / "largo.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=12",
                    "-f", "lavfi", "-i", "sine=d=12", "-c:v", "libx264", "-crf", "0", "-preset", "ultrafast",
                    "-shortest", ruta], check=True)
    import os
    assert os.path.getsize(ruta) > 3 * 1024 * 1024
    montaje.ajustar_peso(ruta, max_mb=3)
    assert os.path.getsize(ruta) <= 3 * 1024 * 1024 and montaje.info(ruta)["duracion"] > 11


def test_sin_tiempo(monkeypatch):
    import time
    from flowbot import main
    monkeypatch.delenv("FLOWBOT_LIMITE_MINUTOS", raising=False)
    assert not main._sin_tiempo(time.time() - 10_000)
    monkeypatch.setenv("FLOWBOT_LIMITE_MINUTOS", "320")
    assert not main._sin_tiempo(time.time() - 60 * 200)
    assert main._sin_tiempo(time.time() - 60 * 290)


def test_musica_automatica(cfg, clips, tmp_path):
    """Con musica: auto el bot genera un fondo dramático y las voces no bajan de volumen."""
    cfg["montaje"]["musica"] = "auto"
    cfg["montaje"]["estilo"] = "simple"
    final = montaje.montar([(clips[0], "hola"), (clips[1], "adiós")], str(tmp_path / "f.mp4"), cfg)
    assert montaje.info(final)["duracion"] > 3
    assert list((tmp_path).rglob("musica.m4a"))


def test_hasta_diez_cuentas_aunque_falte_alguna(cfg):
    from pathlib import Path as P
    assert cfgmod.cuentas(cfg) == 1
    P(cfgmod.perfil_de(cfg, 3)).mkdir(parents=True)          # inició la 3 sin la 2: igual se usa
    assert cfgmod.cuentas(cfg) == 3
    P(cfgmod.perfil_de(cfg, 10)).mkdir(parents=True)
    assert cfgmod.cuentas(cfg) == 10


def test_episodio_en_full_hd(cfg, clips, tmp_path):
    cfg["montaje"].update(ancho=1080, alto=1920, estilo="viral")
    final = montaje.montar([(clips[0], "hola"), (clips[1], "adiós")], str(tmp_path / "fhd.mp4"), cfg)
    i = montaje.info(final)
    assert (i["ancho"], i["alto"]) == (1080, 1920)


def test_marca_sin_creditos_dura_hasta_la_renovacion(tmp_path):
    """25 dic: la cuenta 1 renovaba a las 22:24 UTC pero la marca por fecha la daba por gastada todo el día."""
    import datetime as dt
    from flowbot import main
    assert main._renovacion("solo te quedan 6 créditos (se renuevan el 2026-12-25 a las 22:24 UTC)") == \
        "2026-12-25T22:24:00+00:00"
    futuro = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).isoformat()
    pasado = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)).isoformat()
    main._marca(tmp_path, 1).write_text(f"2026-12-25\n{futuro}")
    assert main._sin_creditos_cuenta(tmp_path, "2026-12-26", 1)        # aunque cambió la fecha, aún no renueva
    main._marca(tmp_path, 1).write_text(f"2026-12-25\n{pasado}")
    assert not main._sin_creditos_cuenta(tmp_path, "2026-12-25", 1)    # ya renovó: hay créditos el mismo día
    main._marca(tmp_path, 1).write_text("2026-12-25")
    assert main._sin_creditos_cuenta(tmp_path, "2026-12-25", 1) and not main._sin_creditos_cuenta(tmp_path, "2026-12-26", 1)


def test_episodio_editado_no_baja_de_un_minuto():
    """26 dic: los episodios duran al menos 1 minuto; si Claude recorta de más, se devuelve lo recortado."""
    from flowbot import editor
    datos = [{"n": i + 1, "duracion": 8.0, "voz": [[1.0, 6.0]]} for i in range(9)]
    orig = [{"inicio": 0.8, "fin": 6.3, "subtitulos": [{"desde": 0.3, "hasta": 2, "texto": "hola"}]} for _ in range(9)]
    planes = [editor.validar(o, d, d["n"] == 9) for o, d in zip(orig, datos)]
    planes = editor.asegurar_minimo(planes, orig, datos, 61)
    assert sum(p["fin"] - p["inicio"] + p["congelar"] for p in planes) >= 61
    assert planes[0]["subtitulos"][0]["desde"] == 0.3        # los subtítulos siguen con su voz


def test_guion_lee_el_oficio_de_drama_writer_y_screenwriting(cfg, monkeypatch):
    """26 dic: el guionista, el script doctor y la biblia leen las referencias de las skills de guion."""
    from flowbot import claude, guion, oficio
    for paso in ("escritor", "revisor", "biblia"):
        assert len(oficio.archivos(paso)) >= 5
    visto = {}

    def falso(system, texto, carpeta, modelo, imagenes=True, espera=0, lecturas=None):
        visto["texto"], visto["lecturas"] = texto, lecturas
        return '{"ok": 1}'
    monkeypatch.setattr(claude, "preguntar", falso)
    guion._pedir_json_claude(cfg, "PEDIDO", lambda d: d, paso="revisor")
    assert visto["lecturas"] and all(p.exists() for p in visto["lecturas"])
    assert "editorial-review.md" in visto["texto"] and visto["texto"].rstrip().endswith("PEDIDO")
    cfg["guion"]["oficio"] = False
    guion._pedir_json_claude(cfg, "PEDIDO", lambda d: d, paso="revisor")
    assert not visto["lecturas"] and visto["texto"] == "PEDIDO"
