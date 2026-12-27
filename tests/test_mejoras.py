"""Pruebas de los arreglos del análisis a fondo."""
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from flowbot import acciones, estado, guion, main, montaje
from flowbot.control import LoginRemoto
from flowbot.flow import SESION_DESCONOCIDA, ErrorFlow, FalloGeneracion, Flow
from tests.conftest import iniciar_sesion


def _videos(sim):
    return [x for x in sim.telegram if x[0] == "sendVideo"]


# ---------- Flow: nunca confundir un clip viejo con el nuevo ----------
@pytest.mark.parametrize("blob", [False, True])
def test_clip_viejo_con_otra_url_no_cuenta(cfg, sim, tmp_path, blob):
    sim.modo.update(duplicar_viejo=True, blob=blob)
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        f.sesion_activa()
        f.nuevo_proyecto()
        f.ajustar()
        a = f.generar("primera escena", str(tmp_path / "1.mp4"))
        b = f.generar("segunda escena", str(tmp_path / "2.mp4"))
    assert Path(a).read_bytes() != Path(b).read_bytes()


# ---------- sesión: página rara no dispara un login ----------
def test_pagina_irreconocible_no_pide_login(cfg, sim, monkeypatch):
    iniciar_sesion(cfg)
    monkeypatch.setattr(Flow, "estado_sesion", lambda self: SESION_DESCONOCIDA)
    assert main.correr(cfg, "2027-03-01") == main.SALIDA_ERROR
    assert sim.generaciones == []
    aviso = sim.telegram[-1][1]["caption"]
    assert "no reconozco la página" in aviso and "explorar" in aviso


def test_mensaje_de_sesion_segun_entorno(cfg, sim, monkeypatch):
    monkeypatch.setenv("FLOWBOT_LOGIN_AUTO", "1")
    assert main.correr(cfg, "2027-03-02") == main.SALIDA_SESION
    assert "te mando el enlace" in sim.telegram[-1][1]["caption"]
    assert "Alcatel" not in sim.telegram[-1][1]["caption"]


# ---------- reintento suave ----------
def test_reintento_con_prompt_suave(cfg, sim):
    iniciar_sesion(cfg)
    from tests.simulador import _respuesta_gemini
    r = _respuesta_gemini(5)
    r["escenas"][2]["accion"] = "Valeria slaps Leonardo angrily in the nursery"
    sim.gemini["respuesta"] = r
    sim.rechazar_si_contiene = r"\bslaps\b"
    assert main.correr(cfg, "2027-03-03") == main.SALIDA_OK
    escena3 = [g["prompt"] for g in sim.generaciones if "nursery" in g["prompt"] and "Valeria" in g["prompt"]
               and ("slaps" in g["prompt"] or "confronts" in g["prompt"])]
    assert len(escena3) == 2 and "slaps" in escena3[0]
    assert "confronts" in escena3[1] and "Wholesome" in escena3[1]
    assert "Faltaron" not in _videos(sim)[0][1]["caption"]


# ---------- Gemini: si los nombres de modelo cambian, busca los que hay ----------
def test_gemini_descubre_modelos_nuevos(cfg, sim):
    sim.gemini["rotos"].update(cfg["guion"]["modelos"])
    sim.gemini["lista"] = ["gemini-9.0-flash", "gemini-9.0-flash-lite", "gemini-9.0-pro",
                           "gemini-9.0-flash-image", "text-embedding-9", "gemini-8.5-flash"]
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert ep["modelo"] == "gemini-9.0-flash"
    assert "gemini-9.0-flash-image" not in sim.gemini["llamadas"]


def test_gemini_saturado_con_la_gratis_usa_la_de_pago(cfg, sim, monkeypatch):
    """Caso real del 21-dic: todos los modelos daban 503 con la clave gratis. Con la de pago sale el guion."""
    from flowbot import config as cfgmod
    ruta = cfg["_ruta"]
    monkeypatch.setenv("GEMINI_API_KEY", '"clave-prueba",\n clave-pago\ufeff')   # mismo formato que explicativos-bot
    cfg = cfgmod.cargar(ruta)
    assert cfg["secretos"]["gemini_keys"] == ["clave-prueba", "clave-pago"]
    monkeypatch.setenv("GEMINI_API_KEY", "clave-prueba")
    monkeypatch.setenv("GEMINI_API_KEY_PAGO", "clave-pago")                       # o en un secreto aparte
    cfg = cfgmod.cargar(ruta)
    assert cfg["secretos"]["gemini_keys"] == ["clave-prueba", "clave-pago"]
    sim.gemini["claves_saturadas"] = {"clave-prueba"}
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert ep["escenas"] and sim.gemini["claves"][0] == "clave-prueba" and sim.gemini["claves"][-1] == "clave-pago"
    sim.gemini["claves_saturadas"] = {"clave-prueba", "clave-pago"}   # las dos caídas: avisa de las dos
    with pytest.raises(guion.ErrorGuion) as e:
        guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert "Clave 1 de 2" in str(e.value) and "Clave 2 de 2" in str(e.value) and "saturado (503)" in str(e.value)
    assert "clave-pago" not in str(e.value) and "http" not in str(e.value)   # sin clave ni URLs largas


def test_gemini_caido_con_todas_las_claves_escribe_claude(cfg, sim, claude_falso, monkeypatch):
    """Si Google está saturado con todas las claves, el guion lo escribe Claude y no se pierde el día."""
    monkeypatch.setenv("FAKE_CLAUDE", "guion")
    cfg["claude"]["guion_respaldo"] = True
    sim.gemini["claves_saturadas"] = {"clave-prueba"}
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert len(ep["escenas"]) == 5 and ep["modelo"].startswith("claude")


# ---------- retomar el episodio de ayer ----------
def test_retoma_episodio_de_ayer(cfg, sim, clips_unicos):
    iniciar_sesion(cfg)
    from tests.simulador import _respuesta_gemini
    ayer = Path(cfg["carpetas"]["salida"]) / "2027-03-04"
    (ayer / "clips").mkdir(parents=True)
    (ayer / "clips" / "escena_01.mp4").write_bytes(Path(clips_unicos[-1]).read_bytes())
    ep = guion.validar_episodio(_respuesta_gemini(5), cfg, 5, guion.siguiente_parte(cfg, []))
    (ayer / "estado.json").write_text(json.dumps(
        {"episodio": ep, "clips": {"0": "clips/escena_01.mp4"}, "fallidas": [], "enviado": False}))
    assert main.correr(cfg, "2027-03-05") == main.SALIDA_OK
    assert len(sim.generaciones) == 4 and sim.gemini["llamadas"] == []
    assert "termino primero el episodio del 2027-03-04" in sim.telegram[0][1]["text"]
    assert _videos(sim)[0][2]["video"][4:8] == b"ftyp"
    assert json.loads((ayer / "estado.json").read_text())["enviado"]
    assert main.ya_enviado_hoy(cfg, "2027-03-05")
    # las rutas de los clips quedan relativas: sirven en otra máquina
    assert all(not Path(r).is_absolute() for r in json.loads((ayer / "estado.json").read_text())["clips"].values())


def test_no_retoma_episodios_viejos(cfg, sim, clips):
    viejo = Path(cfg["carpetas"]["salida"]) / "2027-03-01"
    (viejo / "clips").mkdir(parents=True)
    (viejo / "clips" / "escena_01.mp4").write_bytes(b"x")
    (viejo / "estado.json").write_text(json.dumps({"episodio": {"x": 1}, "clips": {"0": "clips/escena_01.mp4"},
                                                   "enviado": False}))
    assert main.episodio_pendiente(Path(cfg["carpetas"]["salida"]), "2027-03-05") is None
    assert main.episodio_pendiente(Path(cfg["carpetas"]["salida"]), "2027-03-03") == "2027-03-01"


# ---------- el Android solo durante Flow ----------
def test_gancho_al_salir_de_flow(cfg, sim, tmp_path, monkeypatch):
    iniciar_sesion(cfg)
    marca = tmp_path / "salida_apagada"
    monkeypatch.setenv("FLOWBOT_AL_SALIR_DE_FLOW", f"touch {marca}")
    monkeypatch.setattr(main, "montar", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("montó antes de apagar la salida")) if not marca.exists() else montaje.montar(*a, **k))
    assert main.correr(cfg, "2027-03-06") == main.SALIDA_OK
    assert marca.exists()


# ---------- orquestador de GitHub ----------
def test_ciclo_login_automatico(cfg, monkeypatch):
    llamadas = []
    respuestas = iter([main.SALIDA_SESION, main.SALIDA_OK])
    monkeypatch.setattr(acciones, "flowbot", lambda c: llamadas.append(c) or next(respuestas))
    monkeypatch.setattr(acciones, "login", lambda cfg: llamadas.append("login") or 0)
    monkeypatch.setattr(acciones, "_gancho", lambda v: llamadas.append(v))
    monkeypatch.setenv("FLOWBOT_LOGIN_AUTO", "1")
    assert acciones.ciclo(cfg, "correr") == main.SALIDA_OK
    assert llamadas == ["correr", "FLOWBOT_AL_VOLVER_A_FLOW", "login", "FLOWBOT_AL_VOLVER_A_FLOW", "correr"]


def test_ciclo_login_no_hecho(cfg, monkeypatch):
    monkeypatch.setattr(acciones, "flowbot", lambda c: main.SALIDA_SESION)
    monkeypatch.setattr(acciones, "login", lambda cfg: 2)
    monkeypatch.setattr(acciones, "_gancho", lambda v: None)
    monkeypatch.setenv("FLOWBOT_LOGIN_AUTO", "1")
    assert acciones.ciclo(cfg, "correr") == main.SALIDA_SESION
    monkeypatch.delenv("FLOWBOT_LOGIN_AUTO")
    monkeypatch.setattr(acciones, "login", lambda cfg: pytest.fail("no debía abrir login"))
    assert acciones.ciclo(cfg, "correr") == main.SALIDA_SESION


def test_codigos_para_github(cfg, monkeypatch):
    for codigo, esperado in [(0, 0), (1, 1), (2, 0), (3, 0)]:
        monkeypatch.setattr(acciones, "ciclo", lambda cfg, a, c=codigo: c)
        monkeypatch.setenv("FLOWBOT_CONFIG", cfg["_ruta"])
        assert acciones.principal(["ciclo", "correr"]) == esperado


# ---------- login: Chrome se cierra antes que la pantalla ----------
def test_login_cierra_chrome_primero(monkeypatch):
    """Chrome se cierra primero (pidiéndoselo, para que guarde cookies) y la pantalla al final."""
    from flowbot import chrome as chromemod
    orden = []

    class P:
        def __init__(self, nombre):
            self.nombre, self.pid, self.vivo = nombre, hash(nombre) % 10000 + 1, True

        def poll(self):
            return None if self.vivo else 0

        def wait(self, timeout=None):
            self.vivo = False

    procs = {n: P(n) for n in ("xvnc", "websockify", "chrome", "cloudflared")}
    monkeypatch.setattr(chromemod, "cerrar", lambda proc, perfil=None, espera=25: orden.append("chrome"))
    monkeypatch.setattr(os, "killpg", lambda pid, sig: orden.append(
        next(n for n, p in procs.items() if p.pid == pid)) if sig == signal.SIGTERM else None)
    r = LoginRemoto.__new__(LoginRemoto)
    r.cfg = {"navegador": {"perfil": "/tmp/x"}}
    r.procesos = [procs["xvnc"], procs["websockify"], procs["cloudflared"]]
    r.chrome = procs["chrome"]
    r._candado = None
    r.detener()
    assert orden[0] == "chrome" and orden[-1] == "xvnc"


# ---------- Telegram: videos que pesan mucho ----------
def test_video_grande_se_comprime(cfg, clips, tmp_path, monkeypatch):
    monkeypatch.setattr(montaje, "MAX_TELEGRAM", 1_000_000)
    cfg["montaje"]["preset"] = "ultrafast"
    final = montaje.montar([(clips[0], "uno"), (clips[1], "dos")], str(tmp_path / "f.mp4"), cfg)
    assert os.path.getsize(final) < 1_000_000
    assert montaje.info(final)["audio"]


# ---------- qué se guarda ----------
def test_no_guarda_clips_de_episodios_viejos(tmp_path):
    ep = tmp_path / "episodios"
    for i, dia in enumerate(["2027-01-01", "2027-01-08", "2027-01-09", "2027-01-10"]):
        (ep / dia / "clips").mkdir(parents=True)
        (ep / dia / "estado.json").write_text(json.dumps({"enviado": False}))
        (ep / dia / "clips" / "e.mp4").write_bytes(b"v")
    sel = estado.seleccionar(tmp_path)
    assert "episodios/2027-01-10/clips/e.mp4" in sel and "episodios/2027-01-08/clips/e.mp4" in sel
    assert not any("2027-01-01" in s for s in sel)


def test_ya_hecho_por_falta_de_creditos(cfg):
    base = Path(cfg["carpetas"]["salida"])
    base.mkdir(parents=True, exist_ok=True)
    assert not main.ya_enviado_hoy(cfg, "2027-04-01")
    (base / main.MARCA_SIN_CREDITOS).write_text("2027-04-01")
    assert main.ya_enviado_hoy(cfg, "2027-04-01")
    assert not main.ya_enviado_hoy(cfg, "2027-04-02")


def test_workflow_lint():
    r = subprocess.run(["actionlint", ".github/workflows/flowbot.yml"], cwd=Path(__file__).parent.parent,
                       capture_output=True, text=True)
    if r.returncode == 127:
        pytest.skip("actionlint no instalado")
    assert r.returncode == 0, r.stdout


# ---------- arreglos de la primera prueba real ----------
def test_cartel_de_bienvenida_se_cierra(cfg, sim, tmp_path):
    sim.modo["bienvenida"] = True
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.sesion_activa()
        f.nuevo_proyecto()
        f.ajustar()
        f.generar("despues del cartel", str(tmp_path / "c.mp4"))
    assert sim.bienvenida == {"mkt": False}   # pasó los dos pasos sin aceptar correos de marketing
    assert sim.salio is False                 # nunca tocó "Salir"
    assert len(sim.generaciones) == 1


def test_sesion_por_mis_proyectos(cfg, sim, tmp_path, monkeypatch):
    """Flow cambió: aunque no encuentre el botón de proyecto nuevo, "Mis proyectos" = sesión abierta."""
    iniciar_sesion(cfg)
    import yaml
    from flowbot import flow as flowmod
    sel = yaml.safe_load((Path(flowmod.RAIZ) / "selectores.yaml").read_text())
    sel["nuevo_proyecto"] = [{"css": "#no-existe"}]
    ruta = tmp_path / "sel.yaml"
    ruta.write_text(yaml.safe_dump(sel, allow_unicode=True))
    with Flow(cfg, str(tmp_path / "cap"), str(ruta)) as f:
        assert f.estado_sesion() == "abierta"


def test_create_with_google_flow_es_sin_sesion(cfg, sim, tmp_path):
    with Flow(cfg, str(tmp_path / "cap")) as f:
        t0 = __import__("time").time()
        assert f.estado_sesion() == "cerrada"
        assert __import__("time").time() - t0 < 30   # lo reconoce enseguida, no espera al límite


def test_listo_sin_barra(cfg, sim):
    from flowbot.control import Control
    for i, texto in enumerate(["Listo", "listo.", "/LISTO", "Cancelar", "hola", "listo por fin"], 1):
        sim.updates.append({"update_id": i, "message": {"chat": {"id": 777}, "text": texto}})
    assert Control(cfg, sim.url).leer_comandos(espera=0) == ["/listo", "/listo", "/listo", "/cancelar", "/listo"]


# ---------- la sesión de Flow se borra al cerrar Chrome, la de Google no ----------
def test_entra_solo_con_la_sesion_de_google(cfg, sim, tmp_path):
    """Lo que pasó en la primera prueba real: Flow muestra la portada tras reabrir Chrome."""
    iniciar_sesion(cfg)   # Chrome se cierra: la cookie de Flow muere, la de Google queda
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()


def test_elige_la_cuenta_guardada(cfg, sim, tmp_path):
    sim.modo["elegir_cuenta"] = True
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"


def test_google_pide_contrasena_es_sesion_cerrada(cfg, sim, tmp_path):
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "cerrada"
        assert "signin" in f.page.url          # se detuvo en la contraseña: no escribe nada
        assert f.page.locator("input[type=password]").input_value() == ""


# ---------- la causa real de "sesión CERRADA": Chrome no guardaba las cookies ----------
def test_cookies_quedan_en_disco_al_cerrar(cfg, sim):
    """Con SIGTERM Chrome salía sin guardar cookies (la sesión de Google se perdía siempre).
    Ahora se cierra pidiéndoselo a él mismo y las cookies quedan en el disco."""
    import shutil
    import sqlite3
    iniciar_sesion(cfg)
    db = Path(cfg["navegador"]["perfil"], "Default", "Cookies")
    copia = db.with_name("copia.db")
    shutil.copy(db, copia)
    nombres = {r[0] for r in sqlite3.connect(copia).execute("select name from cookies")}
    assert "google" in nombres


@pytest.mark.skipif(not __import__("shutil").which("Xvnc"), reason="falta Xvnc")
def test_sesion_sobrevive_al_navegador_del_login(cfg, sim, tmp_path, monkeypatch):
    """Lo que falló en la prueba real: abrir y cerrar el Chrome del login no debe borrar la sesión."""
    falso = tmp_path / "bin"
    falso.mkdir()
    (falso / "cloudflared").write_text("#!/bin/bash\necho 'INF https://x-y.trycloudflare.com'\nexec sleep 600\n")
    (falso / "cloudflared").chmod(0o755)
    monkeypatch.setenv("PATH", f"{falso}:{os.environ['PATH']}")
    iniciar_sesion(cfg)
    r = LoginRemoto(cfg)
    r.iniciar()
    __import__("time").sleep(5)
    r.detener()
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"


# ---------- claves nuevas de Gemini "AQ." ----------
def test_clave_aq_que_solo_va_como_parametro(cfg, sim):
    sim.gemini["clave"] = "solo_param"
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert len(ep["escenas"]) == 5


def test_clave_mala_dice_el_motivo_y_no_insiste(cfg, sim):
    sim.gemini["clave"] = "mala"
    with pytest.raises(guion.ErrorClave, match="API_KEY_INVALID"):
        guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert sim.gemini["llamadas"] == ["gemini-3.6-flash", "gemini-3.6-flash"]   # header y ?key=, nada más


# ---------- página de inicio de dic 2026 ----------
def test_inicio_2026_proyecto_nuevo_en_pestana(cfg, sim, tmp_path):
    """'Proyecto nuevo' (orden al revés) vive en la pestaña Proyectos; nunca toca 'Destino del proyecto'."""
    sim.modo["inicio_2026"] = True
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        assert f.page.locator("#proyecto").is_visible()
        assert not f.page.evaluate("window.__destinoPulsado || false")
        f.ajustar()
        f.generar("prueba 2026", str(tmp_path / "c.mp4"))
    assert len(sim.generaciones) == 1


# ---------- Flow con agente (dic 2026) ----------
def test_agente_pone_lite_vertical_y_verifica(cfg, sim, tmp_path):
    sim.modo["agente"] = True
    sim.modo["agente_tarde"] = 6000   # el panel tarda en salir (pasó en la primera corrida real)
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        assert "Veo 3.1 - Lite, 9:16, 1 resultado" in f.resumen_verificado
        assert f.page.evaluate("window.__nunca || false")       # ya no pide confirmación
        f.generar("bebé llorando", str(tmp_path / "c.mp4"))
        assert f.page.locator("#titulo").input_value() == "dic 19 - 17:31"   # el nombre del proyecto intacto
    g = sim.generaciones[-1]
    assert (g["modelo"], g["asp"], g["n"]) == ("Veo 3.1 - Lite", "9:16", 1)
    assert g["prompt"].startswith("Genera exactamente UN video") and g["prompt"].endswith("bebé llorando")


def test_agente_no_genera_si_no_puede_ajustar(cfg, sim, tmp_path):
    """Si Flow no deja poner el modelo barato, NO se gasta ni un crédito (estricto)."""
    sim.modo["agente"] = True
    cfg["flow"]["modelo"] = "Modelo Que No Existe"
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        with pytest.raises(Exception):
            f.ajustar()
        assert not f.page.evaluate("window.__nunca || false")   # sigue pidiendo confirmación
    assert sim.generaciones == []


def test_agente_que_no_recibe_el_prompt_avisa_rapido(cfg, sim, tmp_path):
    """Si el texto se queda en la caja, reintenta 2 veces y avisa en ~1 min (no 10 min por escena) sin gastar."""
    sim.modo["agente"] = True
    sim.modo["agente_sordo"] = True
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        t0 = time.time()
        with pytest.raises(ErrorFlow, match="no la recibió"):
            f.generar("bebé llorando", str(tmp_path / "c.mp4"))
        assert time.time() - t0 < 180
    assert sim.generaciones == []


@pytest.mark.parametrize("variante", ["abrir", "menu"])
def test_agente_baja_el_video_de_la_miniatura(cfg, sim, tmp_path, variante):
    """Flow real (dic 2026): el clip sale como miniatura 'play_circle'; se abre o se baja por Más opciones.
    Dos escenas seguidas: la segunda no debe confundirse con la miniatura de la primera."""
    sim.modo.update(agente=True, retraso=3000, tile_menu=(variante == "menu"))
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        a = f.generar("escena uno", str(tmp_path / "a.mp4"))
        b = f.generar("escena dos", str(tmp_path / "b.mp4"))
        assert not f.page.locator("#editor").count()          # el visor quedó cerrado
    assert Path(a).read_bytes() != Path(b).read_bytes()
    assert len(sim.generaciones) == 2


def test_agente_sin_video_para_al_primer_intento(cfg, sim, tmp_path):
    """Si el agente no hace el video, se para enseguida (no se reintenta a ciegas gastando créditos)."""
    sim.modo.update(agente=True, agente_sin_video=True)
    cfg["flow"]["espera_maxima_segundos"] = 6
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        with pytest.raises(ErrorFlow, match="no creó ningún video"):
            f.generar("escena", str(tmp_path / "a.mp4"))
    assert len(sim.generaciones) == 1


def test_claude_escribe_el_guion(cfg, sim, claude_falso, monkeypatch):
    """Con escritor: claude, el guion lo escribe Claude y Gemini ni se llama."""
    monkeypatch.setenv("FAKE_CLAUDE", "guion")
    cfg["guion"]["escritor"] = "claude"
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert ep["modelo"].startswith("claude") and len(ep["escenas"]) == 5
    assert not sim.gemini["llamadas"]
    monkeypatch.setenv("FAKE_CLAUDE", "basura")                 # Claude falla: lo escribe Gemini
    ep = guion.escribir_episodio(cfg, 5, [], os.environ["FLOWBOT_GEMINI_API"])
    assert ep["modelo"].startswith("gemini")


def test_escenarios_fijos_y_continuidad(cfg):
    """El mismo escenario se repite exacto en cada prompt y las escenas seguidas piden continuidad."""
    from tests.simulador import _respuesta_gemini
    cfg["guion"]["un_escenario"] = False   # aquí se prueba el cambio de escenario
    crudo = _respuesta_gemini(5, 1)
    crudo["escenarios"] = {"cuarto": "bright modern nursery, pale gray walls, white crib with pink blanket",
                           "patio": "small backyard with green grass and a red plastic slide, midday sun"}
    for i, e in enumerate(crudo["escenas"]):
        e["escenario"] = "patio" if i == 4 else "cuarto"
    ep = guion.validar_episodio(crudo, cfg, 5)
    prompts = [guion.prompt_veo(e, cfg) for e in ep["escenas"]]
    assert all("pale gray walls, white crib" in p for p in prompts[:4]) and "red plastic slide" in prompts[4]
    assert "Continuity" not in prompts[0] and "Continuity" in prompts[1] and "Continuity" not in prompts[4]
    for p in prompts:
        assert "TikTok" not in p and "no children" in p.lower() and "no logos" in p.lower()


def test_escena_bloqueada_por_google_se_reintenta_suave_al_momento(cfg, sim, tmp_path):
    """Google bloquea la escena ('minor in an unsafe context'): no se esperan 10 min, se pasa al reintento."""
    sim.modo.update(agente=True, bloquear_si="slaps")
    cfg["flow"]["espera_maxima_segundos"] = 120
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        t0 = time.time()
        with pytest.raises(FalloGeneracion, match="bloqueó"):
            f.generar("Valeria slaps the table", str(tmp_path / "a.mp4"))
        assert time.time() - t0 < 30
        assert f.generar("Valeria confronts him", str(tmp_path / "b.mp4"))   # el suave sí sale


def test_con_dos_cuentas_el_episodio_dura_mas_de_un_minuto(cfg, tmp_path):
    from flowbot import config as cfgmod
    assert cfgmod.escenas_por_dia(cfg) == 5
    Path(cfgmod.perfil_de(cfg, 2)).mkdir(parents=True)
    cfg["creditos"]["maximo_escenas"] = 9
    assert cfgmod.escenas_por_dia(cfg) == 9
    assert len(guion.estructura(9)) == 9 and guion.estructura(9)[-1] == "cliffhanger"


# ---------- Facebook con sesión abierta (cuenta vieja) ----------
def test_facebook_perfil_propio_y_sesion(cfg, sim, tmp_path, monkeypatch):
    """Facebook usa su propio perfil de Chrome (se guarda cifrado con los demás) y detecta la sesión
    por la cookie c_user o el formulario de login. Explorar nunca publica nada."""
    from flowbot import config as cfgmod, estado as estadomod, facebook
    fbcfg = facebook.cfg_facebook(cfg)
    assert fbcfg["navegador"]["perfil"].endswith("perfil-facebook") or "facebook" in fbcfg["navegador"]["perfil"]
    assert Path(fbcfg["navegador"]["perfil"]).name.startswith(Path(cfg["navegador"]["perfil"]).name)
    assert cfgmod.cuentas(cfg) == 1                      # no cuenta como cuenta de Google
    monkeypatch.setattr(facebook, "URL", sim.url + "/fb/")
    monkeypatch.setattr(facebook, "PAGINAS_EXPLORAR", [("inicio", sim.url + "/fb/"), ("crear_reel", sim.url + "/fb/")])
    sim.modo["fb_sesion"] = False
    assert facebook.sesion(cfg) == 3
    sim.modo["fb_sesion"] = True
    assert facebook.sesion(cfg) == 0
    assert facebook.explorar(cfg) == 0
    fotos = [d for m, d, _ in sim.telegram if m == "sendPhoto"]
    assert any("no se publicó nada" in json.dumps(f, ensure_ascii=False) for f in fotos)


def test_facebook_checkpoint_no_toca_la_cuenta(cfg, sim, monkeypatch):
    """Si Facebook pide verificar la identidad, el bot se detiene y avisa: nunca reintenta solo."""
    from flowbot import facebook
    monkeypatch.setattr(facebook, "URL", sim.url + "/fb/")
    sim.modo.update(fb_sesion=True, fb_checkpoint=True)
    assert facebook.sesion(cfg) == 4
    assert facebook.explorar(cfg) == 4
    textos = json.dumps([d for _, d, _ in sim.telegram], ensure_ascii=False)
    assert "checkpoint" in textos and "No hice nada más" in textos


def test_facebook_reglas_de_seguridad(cfg):
    """Una publicación por día por página, 20 h entre publicaciones, 7 días de calentamiento."""
    import datetime as dt
    from flowbot import facebook
    t0 = dt.datetime(2027, 1, 20, 9, 0).timestamp()
    assert facebook.puede_publicar(cfg, "P", [], t0, "2027-01-17")[0] is False          # 3 días
    assert facebook.puede_publicar(cfg, "P", [], t0, "2027-01-10")[0] is True
    h = [{"pagina": "P", "t": t0 - 3600}]
    assert facebook.puede_publicar(cfg, "P", h, t0, "2027-01-10")[0] is False           # ya hoy
    assert facebook.puede_publicar(cfg, "Q", h, t0, "2027-01-10")[0] is True            # otra página
    h = [{"pagina": "P", "t": t0 - 3600 * 15}]                                          # ayer, hace 15 h
    assert facebook.puede_publicar(cfg, "P", h, t0, "2027-01-10")[0] is False
    h = [{"pagina": "P", "t": t0 - 3600 * 24}]
    assert facebook.puede_publicar(cfg, "P", h, t0, "2027-01-10")[0] is True
    cfg["facebook"] = {"bloqueada": True}
    assert facebook.puede_publicar(cfg, "P", [], t0, "2027-01-10")[0] is False


def test_navegador_no_delata_automatizacion(cfg, tmp_path):
    """Lo que ve una página: sin webdriver, idioma español, con WebGL, zona horaria de RD."""
    from flowbot import facebook
    from flowbot.flow import Flow
    with Flow(facebook.cfg_facebook(cfg), str(tmp_path / "cap")) as f:
        f.page.goto("data:text/html,<p>x</p>")
        h = f.page.evaluate("""() => ({wd: navigator.webdriver, langs: navigator.languages,
            ua: navigator.userAgent, webgl: !!document.createElement('canvas').getContext('webgl')})""")
    # (en las pruebas Chrome va sin ventana; en GitHub va con pantalla virtual y sin "Headless" en el agente)
    assert h["wd"] is False and h["langs"][0].startswith("es")


def test_agente_que_ignora_el_primer_clic_recibe_por_enter_sin_pagar_doble(cfg, sim, tmp_path):
    """23 dic: la flecha no mandaba el texto. El bot prueba Enter y la escena sale UNA sola vez."""
    sim.modo.update({"agente": True, "ignora_clics": 5})
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        f.generar("Rodrigo mira a Valeria", str(tmp_path / "c.mp4"))
    assert len(sim.generaciones) == 1


def test_agente_que_tarda_en_vaciar_la_caja_no_se_reenvia(cfg, sim, tmp_path):
    """22 dic: Flow recibió la escena pero tardó en vaciar la caja y el reenvío pagó el clip dos veces."""
    sim.modo.update({"agente": True, "borra_tarde": True})
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        f.generar("Rodrigo mira a Valeria", str(tmp_path / "c.mp4"))
    assert len(sim.generaciones) == 1


def test_agente_que_pregunta_recibe_respuesta_y_genera(cfg, sim, tmp_path):
    """24 dic: el agente preguntó qué hacer con las voces y el bot esperó 10 min. Ahora le contesta una vez."""
    sim.modo.update({"agente": True, "agente_pregunta": True})
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        f.generar("Rodrigo mira a Valeria", str(tmp_path / "c.mp4"))
    assert len(sim.generaciones) == 1
    assert "genera ahora 1 solo video" in sim.generaciones[0]["prompt"]


def test_agente_sin_creditos_suficientes_no_acepta_otro_modelo(cfg, sim, tmp_path):
    """25 dic: el agente dijo que solo quedaban 6 créditos y ofreció Omni 360p. No se contesta: se pasa de cuenta."""
    from flowbot.flow import SinCreditos
    sim.modo.update({"agente": True, "agente_pocos_creditos": True})
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        with pytest.raises(SinCreditos):
            f.generar("Rodrigo mira a Valeria", str(tmp_path / "c.mp4"))
    assert len(sim.generaciones) == 0


def test_aviso_que_parece_bloqueo_pero_termina_en_video_se_baja(cfg, sim, tmp_path):
    """25 dic: en las cuentas 2 y 3 el bot tomó por "bloqueados" videos que sí se hicieron y gastó todo."""
    sim.modo.update({"agente": True, "aviso_falso": True})
    cfg["flow"]["espera_maxima_segundos"] = 120
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        assert f.generar("Valeria confronts him", str(tmp_path / "a.mp4"))
    assert len(sim.generaciones) == 1


def _cfg_omni(cfg):
    cfg["flow"].update({"modelo": "Omni 1.2 Flash", "resolucion": "720p", "duracion_segundos": 8})
    cfg["creditos"]["costo_por_clip"] = 24


def test_omni_720p_se_pone_y_se_verifica(cfg, sim, tmp_path):
    """25 dic: Jeremi pasó a Omni 1.2 Flash. El panel no tiene resolución: el bot le pide 720p y 8 s al agente."""
    _cfg_omni(cfg)
    sim.modo.update({"agente": True, "chip_omni": True})   # con la sugerencia "Generar con Omni…" a la vista
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        f.generar("Valeria confronts him", str(tmp_path / "a.mp4"))
    assert not any(g.get("prompt") == "CHIP" for g in sim.generaciones)   # nunca tocó la sugerencia
    g = sim.generaciones[0]
    assert g["modelo"] == "Omni 1.2 Flash" and g["res"] == "720p" and g["asp"] == "9:16" and g["n"] == 1
    assert "8 segundos" in g["prompt"] and "nunca 360p" in g["prompt"]


def test_error_del_agente_usa_reintentar(cfg, sim, tmp_path):
    """26 dic: el agente dijo "Se produjo un error. Vuelve a intentarlo": se toca Reintentar (no se le contesta
    "genera con el prompt anterior", porque pierde el prompt) y sale 1 solo video."""
    sim.modo.update({"agente": True, "agente_error": True})
    cfg["flow"]["espera_maxima_segundos"] = 120
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        assert f.generar("Valeria mira a Don Aurelio", str(tmp_path / "a.mp4"))
    assert len(sim.generaciones) == 1


def test_falla_de_audio_no_es_bloqueo(cfg, sim, tmp_path):
    """27 dic: "No se pudo generar el audio" (cuenta 1, escena 7) no es un bloqueo de la escena."""
    from flowbot.flow import FalloAudio
    sim.modo.update({"agente": True, "bloquear_si": "Valeria", "falla_audio": True})
    cfg["flow"]["espera_maxima_segundos"] = 60
    iniciar_sesion(cfg)
    with Flow(cfg, str(tmp_path / "cap")) as f:
        assert f.estado_sesion() == "abierta"
        f.nuevo_proyecto()
        f.ajustar()
        with pytest.raises(FalloAudio):
            f.generar("Valeria confronts him", str(tmp_path / "a.mp4"))
