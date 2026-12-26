"""Simulaciones con un navegador real (Chromium + Playwright) contra el Flow simulado,
y corridas completas del bot de punta a punta."""
import json
from pathlib import Path

import pytest

from flowbot import main
from flowbot.flow import FalloGeneracion, Flow, SinCreditos
from tests.conftest import iniciar_sesion


def _flow(cfg, tmp_path):
    return Flow(cfg, str(tmp_path / "capturas"))


# ---------- control de Flow ----------
def test_detecta_sesion_cerrada(cfg, tmp_path):
    with _flow(cfg, tmp_path) as f:
        assert f.sesion_activa() is False


def test_ajustes_y_generacion(cfg, sim, tmp_path):
    iniciar_sesion(cfg)
    with _flow(cfg, tmp_path) as f:
        assert f.sesion_activa() is True
        f.nuevo_proyecto()
        f.ajustar()
        assert f.avisos == []
        destino = f.generar("prompt de prueba", str(tmp_path / "c1.mp4"))
        destino2 = f.generar("otro prompt", str(tmp_path / "c2.mp4"))
    g = sim.generaciones
    assert len(g) == 2
    # lo importante: Video, vertical, 1 salida, modelo Lite (10 créditos)
    assert (g[0]["modo"], g[0]["asp"], g[0]["n"], g[0]["modelo"]) == ("Video", "9:16", 1, "Veo 3.1 - Lite")
    assert sim.creditos == 30
    for d in (destino, destino2):
        datos = Path(d).read_bytes()
        assert datos[4:8] == b"ftyp" and len(datos) > 10_000
    # descargó clips distintos (el segundo no repite el primero)
    assert Path(destino).read_bytes() != Path(destino2).read_bytes()


def test_descarga_videos_blob(cfg, sim, tmp_path):
    sim.modo["blob"] = True
    iniciar_sesion(cfg)
    with _flow(cfg, tmp_path) as f:
        f.sesion_activa()
        f.nuevo_proyecto()
        f.ajustar()
        d = f.generar("blob", str(tmp_path / "b.mp4"))
    assert Path(d).read_bytes()[4:8] == b"ftyp"


def test_fallo_y_sin_creditos(cfg, sim, tmp_path):
    iniciar_sesion(cfg)
    sim.creditos = 10
    with _flow(cfg, tmp_path) as f:
        f.sesion_activa()
        f.nuevo_proyecto()
        f.ajustar()
        with pytest.raises(FalloGeneracion):
            f.generar("esto FALLA_SIEMPRE", str(tmp_path / "x.mp4"))
        # un guion que contiene la palabra "failed" no debe confundirse con un error
        f.generar("after the failed wedding the baby cries", str(tmp_path / "ok.mp4"))
        with pytest.raises(SinCreditos):
            f.generar("ya no hay", str(tmp_path / "no.mp4"))


def test_ajuste_imposible_avisa(cfg, sim, tmp_path):
    """Modo NO estricto: si Google cambia un nombre (aquí: un modelo que no existe), avisa y sigue."""
    cfg["flow"]["estricto_ajustes"] = False
    iniciar_sesion(cfg)
    cfg["flow"]["modelo"] = "Veo 9 - Turbo"
    with _flow(cfg, tmp_path) as f:
        f.sesion_activa()
        f.nuevo_proyecto()
        f.ajustar()
        assert any("Veo 9 - Turbo" in a for a in f.avisos)


def test_ajuste_imposible_estricto(cfg, sim, tmp_path):
    from flowbot.flow import ErrorFlow
    iniciar_sesion(cfg)
    cfg["flow"]["modelo"] = "Veo 9 - Turbo"
    cfg["flow"]["estricto_ajustes"] = True
    with _flow(cfg, tmp_path) as f:
        f.sesion_activa()
        f.nuevo_proyecto()
        with pytest.raises(ErrorFlow):
            f.ajustar()


# ---------- bot completo ----------
def _estado(cfg, fecha):
    return json.loads((Path(cfg["carpetas"]["salida"]) / fecha / "estado.json").read_text())


def test_dia_completo(cfg, sim):
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    assert len(sim.generaciones) == 5 and sim.creditos == 0
    videos = [x for x in sim.telegram if x[0] == "sendVideo"]
    assert len(videos) == 1
    _, datos, archivos = videos[0]
    assert datos["caption"].startswith("El biberón de la discordia")
    assert "Faltaron" not in datos["caption"]
    assert archivos["video"][4:8] == b"ftyp"
    # cada prompt lleva la ficha fija del personaje
    assert all(cfg["guion"]["personajes"]["Rodrigo"].strip()[:40] in g["prompt"] or
               cfg["guion"]["personajes"]["Leonardo"].strip()[:40] in g["prompt"] for g in sim.generaciones)
    est = _estado(cfg, "2026-12-20")
    assert est["enviado"] and len(est["clips"]) == 5
    hist = json.loads((Path(cfg["carpetas"]["salida"]) / "historial.json").read_text())
    assert [(h["historia"], h["parte"]) for h in hist] == [("El biberón de la discordia", 1)]
    assert hist[0]["cliffhanger"] == "Secreto pendiente de la parte 1"
    # correr otra vez el mismo día no gasta nada ni reenvía
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    assert len(sim.generaciones) == 5
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1


def test_dia_sin_sesion_no_gasta(cfg, sim):
    assert main.correr(cfg, "2026-12-21") == main.SALIDA_SESION
    assert sim.generaciones == []
    aviso = sim.telegram[-1]
    assert aviso[0] == "sendPhoto" and "login.sh" in aviso[1]["caption"]
    # el guion quedó guardado: mañana no se pierde
    assert _estado(cfg, "2026-12-21")["episodio"]["titulo"]


def test_sin_creditos_no_manda_episodio_cojo(cfg, sim):
    """Si los créditos no alcanzan, NO manda el episodio sin final: lo termina mañana."""
    iniciar_sesion(cfg)
    sim.creditos = 20
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    assert [x for x in sim.telegram if x[0] == "sendVideo"] == []
    assert "Mañana termino" in sim.telegram[-1][1]["text"]
    assert main.ya_enviado_hoy(cfg, "2026-12-22")          # la 2.ª corrida del día no hace nada
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    assert len(sim.generaciones) == 3                        # 2 ok + 1 sin créditos, nada más
    # día siguiente: créditos nuevos, termina las 3 escenas que faltaban y lo manda completo
    sim.creditos = 50
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    videos = [x for x in sim.telegram if x[0] == "sendVideo"]
    assert len(videos) == 1 and "Faltaron" not in videos[0][1]["caption"]
    assert len(sim.generaciones) == 6
    assert _estado(cfg, "2026-12-22")["enviado"]
    assert main.ya_enviado_hoy(cfg, "2026-12-23")            # hoy se usó para terminar el de ayer
    assert sim.gemini["llamadas"].count("gemini-3.6-flash") == 1   # un solo guion para los dos días


def test_dos_dias_sin_creditos_manda_lo_que_hay(cfg, sim):
    """Si tampoco alcanzan al día siguiente, no se queda trabado: manda lo que hay."""
    iniciar_sesion(cfg)
    sim.creditos = 20
    main.correr(cfg, "2027-02-01")
    sim.creditos = 10
    main.correr(cfg, "2027-02-02")
    sim.creditos = 10
    assert main.correr(cfg, "2027-02-03") == main.SALIDA_OK
    cap = [x for x in sim.telegram if x[0] == "sendVideo"][-1][1]["caption"]
    assert "Faltaron las escenas 5: se acabaron los créditos" in cap


def test_escena_fallida_se_salta(cfg, sim):
    iniciar_sesion(cfg)
    from tests.simulador import _respuesta_gemini
    r = _respuesta_gemini(5)
    r["escenas"][1]["accion"] = "FALLA_SIEMPRE scene"
    sim.gemini["respuesta"] = r
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    # escena 2: intento + 1 reintento = 2 pedidos; total 6
    assert len(sim.generaciones) == 6
    cap = [x for x in sim.telegram if x[0] == "sendVideo"][0][1]["caption"]
    assert "Faltaron las escenas 2)" in cap
    assert _estado(cfg, "2026-12-23")["fallidas"] == [1]


def test_reanuda_sin_repetir(cfg, sim, clips_unicos):
    """Simula que el teléfono se apagó después de 2 clips: al volver solo genera los 3 que faltan."""
    iniciar_sesion(cfg)
    from tests.simulador import _respuesta_gemini
    from flowbot.guion import validar_episodio
    carpeta = Path(cfg["carpetas"]["salida"]) / "2026-12-24"
    (carpeta / "clips").mkdir(parents=True)
    hechos = {}
    for i in range(2):
        dst = carpeta / "clips" / f"escena_{i + 1:02d}.mp4"
        dst.write_bytes(Path(clips_unicos[-1 - i]).read_bytes())
        hechos[str(i)] = str(dst)
    ep = validar_episodio(_respuesta_gemini(5), cfg, 5)
    (carpeta / "estado.json").write_text(json.dumps(
        {"episodio": ep, "clips": hechos, "fallidas": [], "enviado": False}))
    assert main.correr(cfg, "2026-12-24") == main.SALIDA_OK
    assert len(sim.generaciones) == 3
    assert sim.gemini["llamadas"] == []  # no pidió otro guion
    assert _estado(cfg, "2026-12-24")["enviado"]


def test_comando_principal_y_candado(cfg, sim, monkeypatch):
    """Prueba la entrada real `python -m flowbot correr` y que no corran dos a la vez."""
    import fcntl
    iniciar_sesion(cfg)
    salida = Path(cfg["carpetas"]["salida"])
    salida.mkdir(parents=True, exist_ok=True)
    with open(salida / ".candado", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(SystemExit) as e:
            main.principal(["correr", "--config", cfg["_ruta"], "--fecha", "2026-12-25"])
        assert e.value.code == main.SALIDA_OCUPADO
    assert main.principal(["correr", "--config", cfg["_ruta"], "--fecha", "2026-12-25"]) == main.SALIDA_OK


def test_error_inesperado_avisa(cfg, sim, monkeypatch):
    iniciar_sesion(cfg)

    def explota(*a, **k):
        raise RuntimeError("disco lleno")
    original = main.montar
    monkeypatch.setattr(main, "montar", explota)
    assert main.principal(["correr", "--config", cfg["_ruta"], "--fecha", "2026-12-26"]) == main.SALIDA_ERROR
    assert "disco lleno" in sim.telegram[-1][1]["text"]
    # los clips quedaron guardados: la próxima corrida solo monta y envía
    monkeypatch.setattr(main, "montar", original)
    n = len(sim.generaciones)
    assert main.principal(["correr", "--config", cfg["_ruta"], "--fecha", "2026-12-26"]) == main.SALIDA_OK
    assert len(sim.generaciones) == n


def test_explorar_y_sesion(cfg, sim):
    iniciar_sesion(cfg)
    assert main.explorar(cfg) == main.SALIDA_OK
    docs = [x for x in sim.telegram if x[0] == "sendDocument"]
    nombres = [d[2].get("_nombre", "") for d in docs]
    assert len(docs) >= 3, nombres
    inv = next(json.loads(d[2]["document"]) for d in docs
               if any("Portrait" in (e["texto"] or "") for e in json.loads(d[2]["document"])["elementos"]))
    assert any("Portrait" in (e["texto"] or "") for e in inv["elementos"])
    assert sim.generaciones == []  # explorar no gasta créditos
    assert main.sesion(cfg) == main.SALIDA_OK


def test_vista_previa_de_cada_clip(cfg, sim):
    """Con enviar_clips_al_momento cada clip llega a Telegram apenas sale, y al final el episodio."""
    cfg["telegram"]["enviar_clips_al_momento"] = True
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    videos = [x for x in sim.telegram if x[0] == "sendVideo"]
    assert len(videos) == 6
    assert [v[1]["caption"][:27] for v in videos[:5]] == [f"Vista previa: escena {i} de 5" for i in range(1, 6)]
    assert videos[-1][1]["caption"].startswith("El biberón de la discordia")


def test_claude_edita_el_episodio(cfg, sim, claude_falso):
    cfg["calidad"]["director"] = False   # el registro del Claude falso guarda solo la última llamada
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    llamada = json.loads(claude_falso.read_text())
    assert len(llamada["hojas"]) == 5                       # Claude vio los 5 clips
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1
    assert not [x for x in sim.telegram if "no pudo editar" in json.dumps(x[1], ensure_ascii=False)]


def test_si_claude_falla_el_episodio_sale_igual(cfg, sim, claude_falso, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE", "limite")
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1
    assert [x for x in sim.telegram if "no pudo editar" in json.dumps(x[1], ensure_ascii=False)]


def test_segunda_cuenta_sigue_cuando_la_primera_se_queda_sin_creditos(cfg, sim):
    """Cuenta 1 con créditos para 2 escenas; la cuenta 2 (con su propio perfil y su sesión) hace el resto.
    Ninguna cierra sesión: al día siguiente las dos siguen entrando solas."""
    from flowbot import config as cfgmod
    sim.creditos_cuenta = {"1": 20, "2": 50}
    iniciar_sesion(cfg)
    assert cfgmod.cuentas(cfg) == 1                      # sin login de la cuenta 2, solo hay una
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    assert cfgmod.cuentas(cfg) == 2                      # "auto": se activa sola tras su login
    assert cfgmod.escenas_por_dia(cfg) == 9              # con 2 cuentas: episodio de más de 1 minuto
    cfg["creditos"]["maximo_escenas"] = 5                # aquí: 5 escenas, la cuenta 1 alcanza para 2
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    hechas = [g["cuenta"] for g in sim.generaciones if "error" not in g]
    assert hechas.count("1") >= 2 and "2" in hechas
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1       # episodio completo
    assert any("sigo con la cuenta 2" in json.dumps(x[1], ensure_ascii=False) for x in sim.telegram)
    from flowbot.flow import Flow
    for k in (1, 2):                                     # las dos sesiones siguen abiertas
        with Flow(cfgmod.con_cuenta(cfg, k), str(Path(cfg["carpetas"]["salida"]) / f"cap{k}")) as f:
            assert f.estado_sesion() == "abierta"


def test_forzar_dia_usado_y_empezar_por_la_cuenta_2(cfg, sim, monkeypatch):
    """Caso real del 20-dic: el día quedó marcado como usado (se terminó el episodio anterior).
    Sin forzar no hace nada; con forzar y cuenta 2 hace el episodio empezando por la cuenta 2.
    Forzar nunca repite un episodio de verdad ya enviado."""
    from flowbot import config as cfgmod
    sim.creditos_cuenta = {"1": 50, "2": 50}
    cfg["creditos"]["maximo_escenas"] = 5                # 5 escenas: le alcanza solo a la cuenta 2
    iniciar_sesion(cfg)
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    carpeta = Path(cfg["carpetas"]["salida"]) / "2026-12-20"
    carpeta.mkdir(parents=True)
    (carpeta / "estado.json").write_text(json.dumps(
        {"enviado": True, "omitido": "se terminó el episodio del 2026-12-19", "clips": {}, "fallidas": []}))
    assert main.ya_enviado_hoy(cfg, "2026-12-20")
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK and sim.generaciones == []
    monkeypatch.setenv("FLOWBOT_FORZAR", "1")
    monkeypatch.setenv("FLOWBOT_EMPEZAR_CUENTA", "2")
    assert not main.ya_enviado_hoy(cfg, "2026-12-20")
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    hechas = [g["cuenta"] for g in sim.generaciones if "error" not in g]
    assert hechas and set(hechas) == {"2"}
    assert _estado(cfg, "2026-12-20")["enviado"] and not _estado(cfg, "2026-12-20").get("omitido")
    assert main.ya_enviado_hoy(cfg, "2026-12-20")       # con el episodio real enviado, forzar ya no repite
    n = len(sim.generaciones)
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK and len(sim.generaciones) == n


def test_subtitulos_con_lo_que_de_verdad_se_dice(cfg, sim):
    """Veo cambió las palabras: el subtítulo lleva lo que se oye, no el guion."""
    sim.gemini["dicho"] = "Esto lo dijo distinto el actor"
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2027-02-02") == main.SALIDA_OK
    assert len(sim.gemini["audios"]) >= 4                       # escuchó los clips con audio
    ass = list((Path(cfg["carpetas"]["salida"]) / "2027-02-02").rglob("*.ass"))
    texto = " ".join(a.read_text(encoding="utf-8") for a in ass).upper()
    assert "DISTINTO" in texto


def test_actividad_inusual_para_todo_y_pausa_la_cuenta(cfg, sim):
    """Google avisa 'unusual activity' en la cuenta 1: se para todo (no se salta a la cuenta 2 desde
    la misma casa), se avisa, y la cuenta 1 queda en pausa 48 h; la corrida siguiente usa la 2."""
    from flowbot import config as cfgmod
    sim.creditos_cuenta = {"1": 50, "2": 50}
    cfg["creditos"]["maximo_escenas"] = 3
    iniciar_sesion(cfg)
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    sim.modo["inusual_cuentas"] = ["1"]
    main.correr(cfg, "2027-03-10")
    assert not [g for g in sim.generaciones if g.get("cuenta") == "2"]           # no siguió con la 2
    textos = json.dumps([d for _, d, _ in sim.telegram], ensure_ascii=False)
    assert "actividad inusual" in textos and "48 h" in textos
    assert (Path(cfg["carpetas"]["salida"]) / ".pausa_google-1").exists()
    assert main.correr(cfg, "2027-03-10") == main.SALIDA_OK                     # otra corrida: usa la 2
    assert [g for g in sim.generaciones if g.get("cuenta") == "2" and "error" not in g]


def test_flow_en_ingles_hace_el_episodio(cfg, sim):
    """Cuenta de Google en inglés (Flow: 'Let's make a video', 'Create Video', 'Agent settings', 'Never')."""
    sim.modo.update({"agente": True, "inicio_2026": True, "ingles": True})
    cfg["creditos"]["maximo_escenas"] = 3
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    assert len([g for g in sim.generaciones if "error" not in g]) >= 3
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1


def test_si_una_cuenta_falla_sigue_con_la_siguiente(cfg, sim):
    """Cuenta 1 sin créditos a mitad, cuenta 2 con Flow raro (sin ajustes): la cuenta 3 termina el episodio."""
    from flowbot import config as cfgmod
    sim.modo.update({"agente": True, "sin_ajustes_cuentas": ["2"], "ingles_cuentas": ["3"]})
    sim.creditos_cuenta = {"1": 20, "2": 50, "3": 50}
    for k in (1, 2, 3):
        iniciar_sesion(cfgmod.con_cuenta(cfg, k))
    cfg["creditos"]["maximo_escenas"] = 4
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    hechas = [g["cuenta"] for g in sim.generaciones if "error" not in g]
    assert "2" not in hechas and "3" in hechas
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1   # episodio completo el mismo día
    assert any("sigo con la cuenta 3" in json.dumps(x[1], ensure_ascii=False) for x in sim.telegram)


def test_escenas_llevan_fotos_del_elenco_y_ultimo_cuadro(cfg, sim):
    """Misma cara en todas las escenas: cada escena adjunta la foto de quien sale y, si sigue en el mismo
    lugar, el último cuadro del clip anterior. Las fotos se hacen una sola vez y se reutilizan."""
    cfg["elenco"] = {"fotos": True, "referencias": True, "aceptar_derechos": True}
    sim.modo.update({"agente": True})
    cfg["creditos"]["maximo_escenas"] = 3
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    assert gens and all(g.get("adjuntos") for g in gens), [g.get("adjuntos") for g in gens]
    assert all("Reference images attached" in g["prompt"] for g in gens)
    assert any(any(a.startswith("voz:") for a in g["adjuntos"]) for g in gens)    # voz fija de quien habla
    assert any("Voices attached" in g["prompt"] for g in gens)
    assert any(any("cuadro_" in a for a in g["adjuntos"]) for g in gens[1:])
    fotos = len(sim.gemini.get("fotos", []))
    assert fotos >= 1
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    assert len(sim.gemini.get("fotos", [])) == fotos or len(sim.gemini["fotos"]) <= fotos + 3


def test_sin_fotos_sigue_con_texto(cfg, sim):
    sim.modo.update({"agente": True, "sin_fotos": True})
    cfg["creditos"]["maximo_escenas"] = 2
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1


def test_novela_con_biblia_de_temporada(cfg, sim):
    """La biblia se escribe una vez; cada día es el capítulo siguiente, en el escenario fijo de la biblia,
    retomando el suspenso del anterior, con "CAPÍTULO N" arriba."""
    from flowbot import biblia
    cfg["guion"]["biblia"] = True
    cfg["guion"]["partes_por_historia"] = 3
    cfg["creditos"]["maximo_escenas"] = 2
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    assert len(sim.gemini.get("biblias", [])) == 1                 # se escribe una sola vez
    assert biblia.leer(cfg)[0]["titulo"] == "La herencia del taller"
    pedidos = [p for p in sim.gemini["pedidos"] if "exactamente" in p]
    assert "CAPÍTULO 1 de 6" in pedidos[0] and "CAPÍTULO 2 de 6" in pedidos[-1]
    assert "suspenso" in pedidos[-1] and "mansion" in pedidos[-1]   # capítulo 2 = mansión
    hist = json.loads((Path(cfg["carpetas"]["salida"]) / "historial.json").read_text())
    assert [h["parte"] for h in hist] == [1, 2] and len({h["historia"] for h in hist}) == 1
    prompts = [g["prompt"] for g in sim.generaciones if "error" not in g]
    assert any("luxury living room" in p for p in prompts)


def test_explorar_prueba_adjuntar_sin_gastar(cfg, sim):
    """explorar prueba el + de la caja del agente con una foto gris y no envía nada."""
    sim.modo.update({"agente": True})
    iniciar_sesion(cfg)
    assert main.explorar(cfg) == main.SALIDA_OK
    textos = " ".join(str(v) for x in sim.telegram for v in (x[1] or {}).values() if isinstance(v, str))
    textos += " ".join(str(v) for x in sim.telegram if len(x) > 2 for v in (x[2] or {}).values() if isinstance(v, str))
    assert "foto de prueba adjuntada: SÍ" in textos, textos[-600:]
    assert sim.generaciones == []


def test_supervisor_revisa_cada_clip_y_rehace_lo_grave(cfg, sim, claude_falso, monkeypatch):
    """Claude mira cada clip: el primero tiene un extra → se rehace una vez con la corrección; lo que
    de verdad salió pasa como continuidad a los prompts de las escenas siguientes."""
    monkeypatch.setenv("FAKE_SUPERVISOR", "rehacer_una")
    cfg["creditos"]["maximo_escenas"] = 3
    cfg["guion"]["revisar_guion"] = False
    cfg["montaje"]["editor"] = "viral"
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    assert len(gens) == 4                                      # 3 escenas + 1 rehecha
    assert "Fix from the previous take: Only the two named actors." in gens[1]["prompt"]
    assert "Rodrigo stays left of the bench (3 frames)" in gens[-1]["prompt"]   # hoja + inicio + final
    assert sim.gemini.get("videos_vistos", 0) >= 4                            # Gemini vio cada clip completo
    assert any("rehace la escena 1" in json.dumps(x, ensure_ascii=False, default=str) for x in sim.telegram)
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 1
    # la toma mala no se botó: Claude comparó las 2 tomas (con el clip anterior y la continuidad) y eligió
    import os
    elegir = Path(os.environ.get("FAKE_CLAUDE_LOG", "/tmp/fake_claude.log")).with_suffix(".elegir")
    assert elegir.exists() and "TOMA 1" in elegir.read_text() and "TOMA 2" in elegir.read_text()


def test_director_aprende_y_el_guion_siguiente_lo_usa(cfg, sim, claude_falso):
    """Después de cada capítulo el director (Claude + Gemini viendo el episodio) deja lecciones y una
    indicación; el guion del día siguiente las recibe."""
    from flowbot import director
    cfg["creditos"]["maximo_escenas"] = 2
    cfg["guion"]["revisar_guion"] = False
    cfg["montaje"]["editor"] = "viral"
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    assert sim.gemini.get("episodios_vistos") == 1
    d = director.leer(cfg)
    assert d["lecciones"][0]["regla"] == "Cortar la última escena en el grito, sin pausa"
    assert any("Director: 6/10" in str(x) for x in sim.telegram)
    assert main.correr(cfg, "2026-12-24") == main.SALIDA_OK
    ultimo = [p for p in sim.gemini["pedidos"] if "exactamente" in p][-1]
    assert "LECCIONES DEL DIRECTOR" in ultimo and "Abrir con la cara de Valeria" in ultimo
    assert director.leer(cfg)["lecciones"][0]["veces"] == 2    # se volvió a pedir: sube de peso



def test_sin_permiso_de_derechos_cancela_y_sigue_con_texto(cfg, sim):
    cfg["elenco"] = {"fotos": True, "referencias": True, "aceptar_derechos": False}
    sim.modo.update({"agente": True})
    cfg["creditos"]["maximo_escenas"] = 2
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-23") == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    assert len(gens) == 2 and all(not g.get("adjuntos") for g in gens)
    assert all("Reference images attached" not in g["prompt"] for g in gens)


def test_sin_fotos_de_gemini_usa_la_cara_de_un_clip_bueno(cfg, sim, claude_falso):
    """Si Gemini no puede hacer las fotos, la cara sale del primer clip bueno (el supervisor dice dónde)
    y las escenas siguientes la llevan como referencia."""
    from flowbot import elenco
    cfg["elenco"] = {"fotos": True, "referencias": True, "aceptar_derechos": True}
    cfg["guion"]["revisar_guion"] = False
    cfg["calidad"]["director"] = False
    cfg["montaje"]["editor"] = "viral"
    cfg["creditos"]["maximo_escenas"] = 3
    sim.modo.update({"agente": True, "sin_fotos": True})
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-24") == main.SALIDA_OK
    assert elenco.foto(cfg, "Rodrigo")
    gens = [g for g in sim.generaciones if "error" not in g]
    assert any(any("rodrigo" in a for a in g.get("adjuntos", [])) for g in gens[1:])


def test_bloqueos_seguidos_paran_el_dia(cfg, sim):
    """25 dic: Flow 'bloqueó' 13 intentos seguidos en las cuentas 2 y 3. Ahora, con bloqueos en 2 escenas
    distintas, el bot para el día y avisa con el texto de Flow, en vez de seguir gastando."""
    sim.modo.update({"agente": True, "bloquear_si": "Cast"})   # todas las escenas
    cfg["creditos"]["maximo_escenas"] = 4
    cfg["flow"]["espera_maxima_segundos"] = 120
    iniciar_sesion(cfg)
    main.correr(cfg, "2026-12-22")
    avisos = " ".join(str(x) for x in sim.telegram)
    assert "Paro por hoy" in avisos and "unsafe context" in avisos
    assert len(sim.generaciones) <= 4


def test_explorar_personajes_no_envia_nada(cfg, sim):
    """Recorre la sección Personajes con capturas, sin mandar nada al agente ni gastar créditos."""
    sim.modo.update({"agente": True})
    iniciar_sesion(cfg)
    assert main.explorar_personajes(cfg) == main.SALIDA_OK
    assert len(sim.generaciones) == 0
    assert any("personajes:" in str(x) for x in sim.telegram)


def test_personajes_de_flow_se_crean_una_vez_y_van_en_cada_escena(cfg, sim):
    """25 dic: cada personaje se crea en la sección Personajes de Flow (foto + nombre + voz) y las escenas
    lo adjuntan por nombre; la voz va dentro del personaje (no suelta)."""
    cfg["elenco"] = {"fotos": True, "referencias": True, "aceptar_derechos": True, "personajes_flow": True}
    sim.modo.update({"agente": True})
    cfg["creditos"]["maximo_escenas"] = 3
    iniciar_sesion(cfg)
    assert main.correr(cfg, "2026-12-22") == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    creados = [p["nombre"] for p in sim.personajes]
    assert creados and len(creados) == len(set(creados))                 # cada uno una sola vez
    voces = cfg["guion"]["voces_flow"]
    assert all(p["voz"] == voces.get(p["nombre"], "") for p in sim.personajes)
    assert any(any(a.startswith("pj:") for a in g["adjuntos"]) for g in gens)
    assert all(not any(a.startswith("voz:") for a in g["adjuntos"]) for g in gens if
               any(a.startswith("pj:") for a in g["adjuntos"]))
    assert any("Characters attached" in g["prompt"] for g in gens)
    # tras un personaje, el último cuadro igual se sube (el panel quedaba en la pestaña Personajes)
    assert any(any("cuadro_" in a for a in g["adjuntos"]) and any(a.startswith("pj:") for a in g["adjuntos"])
               for g in gens[1:])


def test_cada_cuenta_hace_su_propia_novela_en_varios_dias(cfg, sim):
    """26 dic: cada cuenta hace su novela (su elenco, su temporada, su carpeta) con sus créditos; un episodio
    de 9 escenas tarda varios días y al terminarse se manda. Una cuenta sin créditos no frena a la otra."""
    from flowbot import config as cfgmod
    cfg["novelas"] = {"activo": True, "escenas_por_episodio": 9, "dias_maximos": 10,
                      "elencos": {1: ["Rodrigo", "Valeria", "Leonardo"], 2: ["Fernanda", "Bruno", "Paloma"]}}
    cfg["guion"]["biblia"] = False
    sim.creditos_cuenta = {"1": 50, "2": 50}
    iniciar_sesion(cfg)
    iniciar_sesion(cfgmod.con_cuenta(cfg, 2))
    assert main.correr(cfg, "2026-12-20") == main.SALIDA_OK
    gens = [g for g in sim.generaciones if "error" not in g]
    hechas1, hechas2 = [g["cuenta"] for g in gens].count("1"), [g["cuenta"] for g in gens].count("2")
    assert 3 <= hechas1 < 9 and 3 <= hechas2 < 9
    assert not [x for x in sim.telegram if x[0] == "sendVideo"]            # 5 de 9: todavía no se manda
    textos = " ".join(json.dumps(x[1], ensure_ascii=False) for x in sim.telegram)
    assert "novela de la cuenta 1" in textos and "novela de la cuenta 2" in textos
    for g in gens:   # cada novela con su elenco
        otros = ("Fernanda", "Bruno", "Paloma") if g["cuenta"] == "1" else ("Rodrigo", "Valeria", "Leonardo")
        assert not any(f"{n}:" in g["prompt"] for n in otros), g["prompt"][:300]
    base = Path(cfg["carpetas"]["salida"])
    assert (base / "c1" / "2026-12-20" / "estado.json").exists() and (base / "c2" / "2026-12-20" / "estado.json").exists()
    # al otro día se renuevan los créditos: cada una termina su episodio y se mandan los dos
    sim.creditos_cuenta = {"1": 50, "2": 50}
    assert main.correr(cfg, "2026-12-21") == main.SALIDA_OK
    assert len([x for x in sim.telegram if x[0] == "sendVideo"]) == 2
    for k in (1, 2):
        e = json.loads((base / f"c{k}" / "2026-12-20" / "estado.json").read_text())
        assert e["enviado"] and len(e["clips"]) == 9
