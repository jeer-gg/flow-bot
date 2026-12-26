"""La fórmula viral: estructura de ganchos, historias por partes, textos en pantalla."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from flowbot import guion, main, montaje
from tests.conftest import iniciar_sesion
from tests.simulador import _respuesta_gemini


# ---------- estructura ----------
@pytest.mark.parametrize("n,esperado", [
    (1, ["gancho"]),
    (2, ["gancho", "cliffhanger"]),
    (3, ["gancho", "giro", "cliffhanger"]),
    (5, ["gancho", "pista", "escalada", "giro", "cliffhanger"]),
    (7, ["gancho", "pista", "escalada", "giro", "consecuencia", "pico", "cliffhanger"]),   # 1 giro + pico
    (9, ["gancho", "pista", "escalada", "giro", "consecuencia", "escalada", "pista", "pico", "cliffhanger"]),
])
def test_estructura(n, esperado):
    assert guion.estructura(n) == esperado


def test_estructura_final_resuelve():
    assert guion.estructura(5, final=True)[-1] == "final"


# ---------- historias por partes ----------
def test_primera_historia(cfg):
    plan = guion.siguiente_parte(cfg, [])
    assert plan["nueva"] and plan["parte"] == 1 and plan["total"] == 3 and not plan["final"]
    assert plan["tropo"] in cfg["guion"]["tropos"]


def test_continua_la_historia(cfg):
    h = [{"historia": "El biberón", "parte": 1, "total": 3, "tropo": "t", "resumen": "R1", "cliffhanger": "C1",
          "temporada": cfg["guion"]["temporada"]}]
    plan = guion.siguiente_parte(cfg, h)
    assert (plan["nueva"], plan["parte"], plan["historia"], plan["cliffhanger"]) == (False, 2, "El biberón", "C1")
    h.append({**h[0], "parte": 2, "cliffhanger": "C2"})
    plan = guion.siguiente_parte(cfg, h)
    assert plan["parte"] == 3 and plan["final"]
    h.append({**h[0], "parte": 3})
    plan = guion.siguiente_parte(cfg, h)
    assert plan["nueva"] and plan["parte"] == 1


def test_rota_los_temas(cfg):
    tropos = cfg["guion"]["tropos"]
    h = [{"historia": f"H{i}", "parte": 3, "total": 3, "tropo": t} for i, t in enumerate(tropos[:-1])]
    assert guion.siguiente_parte(cfg, h)["tropo"] == tropos[-1]


def test_sin_serial_y_historial_viejo(cfg):
    cfg["guion"]["serial"] = False
    plan = guion.siguiente_parte(cfg, ["Título viejo en texto"])
    assert plan["final"] and plan["total"] == 1
    assert guion.estructura(5, plan["final"])[-1] == "final"


def test_instrucciones(cfg):
    plan = {"historia": "El biberón", "parte": 2, "total": 3, "final": False, "tropo": "t",
            "resumen": "Valeria descubrió el biberón", "cliffhanger": "Leonardo iba a decir quién fue", "nueva": False}
    txt = guion._instrucciones(cfg, 5, [], plan)
    assert "PARTE 2 de 3" in txt and "Valeria descubrió el biberón" in txt and "Leonardo iba a decir" in txt
    orden = [txt.index(f"Escena {i} ({r})") for i, r in enumerate(guion.estructura(5), 1)]
    assert orden == sorted(orden)
    plan.update(parte=3, final=True)
    assert "ÚLTIMA parte" in guion._instrucciones(cfg, 5, [], plan)


def test_validar_fuerza_la_formula(cfg):
    plan = guion.siguiente_parte(cfg, [])
    ep = _respuesta_gemini(5)
    ep["escenas"][-1]["dialogo"] = "El verdadero dueño del biberón es Leonardo!"
    ep["gancho_pantalla"] = "alguien en esta guardería esconde un secreto muy grande"
    out = guion.validar_episodio(ep, cfg, 5, plan)
    assert [e["rol"] for e in out["escenas"]] == guion.estructura(5)
    assert out["escenas"][-1]["dialogo"] == "El verdadero dueño del biberón es..."  # se corta antes del nombre
    assert out["gancho_pantalla"] == "ALGUIEN EN ESTA GUARDERÍA ESCONDE UN..."
    assert out["cliffhanger"]


def test_prompt_de_cliffhanger(cfg):
    e = {"rol": "cliffhanger", "personajes": ["Valeria"], "habla": "Valeria", "dialogo": "El papá es...", "accion": "x"}
    p = guion.prompt_veo(e, cfg)
    assert "freezes mid-sentence" in p and "cut off mid-sentence" in p
    e["rol"] = "gancho"
    assert "dramatic close-up of a shocked face (whole face in frame)" in guion.prompt_veo(e, cfg)


def test_texto_publicacion():
    ep = {"titulo": "El biberón", "parte": 1, "total": 3, "final": False,
          "pregunta_comentarios": "¿Quién crees que fue?", "descripcion": "#babynovela"}
    t = guion.texto_publicacion(ep)
    assert "El biberón | Parte 1" in t and "¿Quién crees que fue?" in t and "Parte 2 mañana." in t
    ep.update(parte=3, final=True)
    assert "mañana" not in guion.texto_publicacion(ep)


# ---------- textos en pantalla ----------
def _cuadro(ruta, seg, zona):
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", str(seg), "-i", ruta, "-frames:v", "1",
                           "-vf", f"crop={zona}", "-f", "rawvideo", "-"], capture_output=True).stdout


def test_gancho_y_continuara_se_ven(cfg, clips, tmp_path):
    cfg["montaje"]["estilo"] = "simple"   # comparación cuadro a cuadro: sin zooms ni recortes
    con = montaje.montar([(clips[0], "uno"), (clips[0], "dos")], str(tmp_path / "con.mp4"), cfg,
                         "¿QUIÉN ES EL PAPÁ?", "CONTINUARÁ... PARTE 2")
    sin = montaje.montar([(clips[0], "uno"), (clips[0], "dos")], str(tmp_path / "sin.mp4"), cfg)
    arriba, centro = "720:200:0:40", "720:200:0:540"
    assert _cuadro(con, 3, arriba) != _cuadro(sin, 3, arriba)      # gancho arriba en la escena 1
    assert _cuadro(con, 11, arriba) == _cuadro(sin, 11, arriba)    # ya no está en la escena 2
    assert _cuadro(con, 15.5, centro) != _cuadro(sin, 15.5, centro)  # CONTINUARÁ al final
    assert _cuadro(con, 10, centro) == _cuadro(sin, 10, centro)    # pero no antes
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "3", "-i", con, "-frames:v", "1",
                    "-vf", "scale=360:-1", "/tmp/flowbot_gancho.jpg"])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "15.5", "-i", con, "-frames:v", "1",
                    "-vf", "scale=360:-1", "/tmp/flowbot_final.jpg"])


# ---------- tres días seguidos ----------
def test_historia_de_tres_partes(cfg, sim):
    iniciar_sesion(cfg)
    caps = []
    for dia, fecha in enumerate(["2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04"]):
        sim.creditos = 50
        assert main.correr(cfg, fecha) == main.SALIDA_OK
        caps.append([d for m, d, _ in sim.telegram if m == "sendVideo"][-1]["caption"])
    pedidos = sim.gemini["pedidos"]
    assert "HISTORIA NUEVA" in pedidos[0]
    assert "Secreto pendiente de la parte 1" in pedidos[1]   # la parte 2 retoma el cliffhanger
    assert "Secreto pendiente de la parte 2" in pedidos[2] and "ÚLTIMA parte" in pedidos[2]
    assert "HISTORIA NUEVA" in pedidos[3]                    # día 4: arranca otra historia
    assert "| Parte 1" in caps[0] and "Parte 2 mañana." in caps[0]
    assert "| Parte 3" in caps[2] and "mañana" not in caps[2]
    hist = json.loads((Path(cfg["carpetas"]["salida"]) / "historial.json").read_text())
    assert [h["parte"] for h in hist] == [1, 2, 3, 1]
    assert hist[2]["cliffhanger"] == ""  # la última parte no deja suspenso pendiente


def _saturacion(ruta, seg):
    p = subprocess.run(["ffmpeg", "-v", "info", "-ss", str(seg), "-i", ruta, "-frames:v", "1",
                        "-vf", "signalstats,metadata=print:key=lavfi.signalstats.SATAVG", "-f", "null", "-"],
                       capture_output=True, text=True)
    import re
    return float(re.findall(r"SATAVG=([\d.]+)", p.stderr)[-1])


def test_edicion_viral(cfg, tmp_path):
    """Estilo viral: recorta silencios, zoom distinto en cada tramo, final congelado en blanco y negro
    con golpe de sonido, y todo sigue en 720x1280."""
    clip = tmp_path / "c.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x1280:d=8:r=24",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.5", "-f", "lavfi", "-i", "sine=f=300:d=4",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=2.5", "-filter_complex",
                    "[2]aformat=channel_layouts=stereo:sample_rates=44100[s];[1][s][3]concat=n=3:v=0:a=1[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-shortest", str(clip)],
                   check=True)
    cfg["montaje"]["estilo"] = "viral"
    out = montaje.montar([(str(clip), "Valeria tu ex está afuera"), (str(clip), "¿Y esta quién es, Rodrigo?")],
                         str(tmp_path / "v.mp4"), cfg, "¿QUIÉN LLEGÓ?", "CONTINUARÁ... PARTE 2",
                         ["gancho", "cliffhanger"])
    i = montaje.info(out)
    assert (i["ancho"], i["alto"]) == (720, 1280) and i["audio"]
    # cada clip de 8 s pierde el silencio final (el 1.º conserva su inicio): 5.85 + 4.5 + 1.4 congelado
    assert 11 < i["duracion"] < 12.5, i["duracion"]
    assert _saturacion(out, i["duracion"] - 0.4) < 8          # final en blanco y negro (el borde rojo del texto suma un poco)
    assert _saturacion(out, 2) > 20                           # el resto a color


# ---------- Claude como editor ----------
def _clip_con_voz(ruta):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x1280:d=8:r=24",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=1.5", "-f", "lavfi", "-i", "sine=f=300:d=4",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=2.5", "-filter_complex",
                    "[2]aformat=channel_layouts=stereo:sample_rates=44100[s];[1][s][3]concat=n=3:v=0:a=1[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-shortest", str(ruta)],
                   check=True)
    return str(ruta)


def test_claude_edita_con_limites(cfg, tmp_path, claude_falso):
    from flowbot import editor
    c = _clip_con_voz(tmp_path / "c.mp4")
    planes, notas = editor.planear([(c, "Valeria tu ex"), (c, "¿Y esta quién es?")], ["gancho", "cliffhanger"],
                                   cfg, tmp_path / "ed", "CONTINUARÁ")
    llamada = json.loads(claude_falso.read_text())
    assert llamada["token"] == "sk-ant-oat01-prueba"                  # usa tu plan, no la API
    assert llamada["hojas"] == ["clip_1.jpg", "clip_2.jpg"]           # Claude ve cada clip
    assert "--allowedTools" in llamada["argv"] and "Read" in llamada["argv"]
    assert notas == "cortes a las caras"
    p = planes[0]
    assert p["inicio"] <= 1.5                       # no deja cortar la primera frase (la voz empieza en 1.5 s)
    largo = p["fin"] - p["inicio"]
    t = 0.0
    for tr in p["tramos"]:                          # tramos continuos, zoom y foco acotados
        assert abs(tr["desde"] - t) < 0.06 and 1.0 <= tr["zoom"] <= 1.25 and 0 <= tr["foco_x"] <= 1
        t = tr["hasta"]
    assert t >= largo - 0.01
    assert [e["tipo"] for e in p["efectos"]] == ["golpe"]                # "explosion" no existe
    assert planes[1]["congelar"] == 1.4 and planes[1]["efectos"][-1]["tipo"] == "dun"
    out = montaje.montar([(c, "x"), (c, "y")], str(tmp_path / "v.mp4"), cfg, "GANCHO", "CONTINUARÁ",
                         ["gancho", "cliffhanger"], planes)
    i = montaje.info(out)
    esperado = sum(x["fin"] - x["inicio"] for x in planes) + 1.4
    assert abs(i["duracion"] - esperado) < 0.4 and (i["ancho"], i["alto"]) == (720, 1280)


def test_claude_que_responde_basura_falla_claro(cfg, tmp_path, claude_falso, monkeypatch):
    from flowbot import claude, editor
    monkeypatch.setenv("FAKE_CLAUDE", "basura")
    c = _clip_con_voz(tmp_path / "c.mp4")
    with pytest.raises(ValueError):
        editor.planear([(c, "hola")], [""], cfg, tmp_path / "ed")
    monkeypatch.setenv("FAKE_CLAUDE", "limite")
    with pytest.raises(claude.LimiteClaude):
        editor.planear([(c, "hola")], [""], cfg, tmp_path / "ed2")


def test_claude_con_json_con_errores_chicos(cfg, tmp_path, claude_falso, monkeypatch):
    from flowbot import editor
    monkeypatch.setenv("FAKE_CLAUDE", "roto")
    c = _clip_con_voz(tmp_path / "c.mp4")
    planes, notas = editor.planear([(c, "hola primo")], ["gancho"], cfg, tmp_path / "ed")
    assert notas == "cortes a las caras" and planes[0]["tramos"]
