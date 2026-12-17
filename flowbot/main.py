"""Punto de entrada: python -m flowbot [correr|probar|sesion|explorar]."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import logging
import os
import random
import shutil
import sys
import time
import traceback
from pathlib import Path

from . import config as cfgmod
from .guion import ErrorGuion, escribir_episodio, prompt_veo, siguiente_parte, texto_publicacion
from .montaje import montar
from .telegram import Telegram

log = logging.getLogger("flowbot")

SALIDA_OK, SALIDA_ERROR, SALIDA_SESION, SALIDA_OCUPADO = 0, 1, 2, 3


def _json(ruta: Path, defecto):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defecto


def _guardar(ruta: Path, datos) -> None:
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ruta)  # escritura atómica: un apagón no deja el archivo a medias


def _telegram(cfg: dict) -> Telegram:
    return Telegram(cfg["secretos"]["telegram_token"], cfg["secretos"]["telegram_chat"],
                    os.environ.get("FLOWBOT_TELEGRAM_API", "https://api.telegram.org"))


class Candado:
    """Evita que cron arranque dos veces el bot al mismo tiempo."""

    def __init__(self, ruta: Path):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(ruta, "w")

    def __enter__(self):
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(SALIDA_OCUPADO)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def correr(cfg: dict, hoy: str | None = None) -> int:
    from .flow import ErrorFlow, FalloGeneracion, Flow, SinCreditos

    tg = _telegram(cfg)
    faltan = cfgmod.faltan_secretos(cfg)
    if faltan:
        log.error("Faltan en .env: %s", ", ".join(faltan))
        return SALIDA_ERROR

    base = Path(cfg["carpetas"]["salida"])
    hoy = hoy or dt.date.today().isoformat()
    carpeta = base / hoy
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta_estado = carpeta / "estado.json"
    estado = _json(ruta_estado, {"clips": {}, "fallidas": [], "enviado": False})
    if estado.get("enviado"):
        log.info("El episodio de %s ya se envió.", hoy)
        return SALIDA_OK

    n = cfgmod.escenas_por_dia(cfg)
    ruta_hist = base / "historial.json"
    historial = _json(ruta_hist, [])

    if not estado.get("episodio"):
        try:
            plan = siguiente_parte(cfg, historial)
            estado["episodio"] = escribir_episodio(cfg, n, historial, os.environ.get("FLOWBOT_GEMINI_API"), plan)
        except ErrorGuion as e:
            tg.avisar(f"flow-bot: no pude escribir el guion de hoy.\n{e}")
            return SALIDA_ERROR
        _guardar(ruta_estado, estado)
        log.info("Guion: %s", estado["episodio"]["titulo"])
    ep = estado["episodio"]

    pendientes = [i for i in range(len(ep["escenas"])) if str(i) not in estado["clips"]]
    sin_creditos = False
    if pendientes:
        flow = Flow(cfg, str(carpeta / "capturas"), os.environ.get("FLOWBOT_SELECTORES"))
        try:
            flow.abrir()
            if not flow.sesion_activa():
                tg.avisar(
                    "flow-bot: se cerró la sesión de Google en Flow. No gasté nada.\n"
                    "Abre el visor VNC en el Alcatel y corre: bash ~/flow-bot/scripts/login.sh",
                    flow.captura("sin_sesion"),
                )
                return SALIDA_SESION
            flow.nuevo_proyecto()
            flow.ajustar()
            if flow.avisos:
                tg.avisar("flow-bot: aviso con los ajustes de Flow:\n- " + "\n- ".join(flow.avisos)
                          + "\nSigo generando igual.", flow.captura("ajustes"))
            pausa = cfg["flow"]["pausa_entre_clips"]
            for k, i in enumerate(pendientes):
                escena = ep["escenas"][i]
                destino = str(carpeta / "clips" / f"escena_{i + 1:02d}.mp4")
                for intento in range(cfg["flow"]["reintentos_por_escena"] + 1):
                    try:
                        log.info("Generando escena %d (intento %d)", i + 1, intento + 1)
                        flow.generar(prompt_veo(escena, cfg), destino)
                        estado["clips"][str(i)] = destino
                        _guardar(ruta_estado, estado)
                        break
                    except FalloGeneracion as e:
                        log.warning("Escena %d falló: %s", i + 1, e)
                        flow.captura(f"fallo_escena_{i + 1}")
                sin_clip = str(i) not in estado["clips"]
                if sin_clip and i not in estado["fallidas"]:
                    estado["fallidas"].append(i)
                    _guardar(ruta_estado, estado)
                if k < len(pendientes) - 1:
                    time.sleep(random.uniform(*pausa))
        except SinCreditos:
            sin_creditos = True
            log.warning("Sin créditos: se monta con lo que hay")
        except ErrorFlow as e:
            tg.avisar(f"flow-bot: problema con Flow: {e}", flow.captura("error"))
            if not estado["clips"]:
                return SALIDA_ERROR
        finally:
            flow.cerrar()

    orden = sorted(estado["clips"], key=int)
    clips = [(estado["clips"][i], ep["escenas"][int(i)]["dialogo"]) for i in orden
             if Path(estado["clips"][i]).exists()]
    if not clips:
        tg.avisar("flow-bot: hoy no salió ningún clip. Revisa las capturas en el teléfono.")
        return SALIDA_ERROR

    final = str(carpeta / f"{hoy}_babynovela.mp4")
    if ep.get("total", 1) > 1 and not ep.get("final"):
        cierre = f"CONTINUARÁ... PARTE {ep.get('parte', 1) + 1}"
    else:
        cierre = "FIN"
    # si faltó la última escena, el cartel final igual va al cierre del video
    montar(clips, final, cfg, ep.get("gancho_pantalla", ""), cierre)
    faltaron = [str(int(i) + 1) for i in range(len(ep["escenas"])) if str(i) not in estado["clips"]]
    nota = ""
    if faltaron:
        nota = f"\n\n(Faltaron las escenas {', '.join(faltaron)}" + (": se acabaron los créditos)" if sin_creditos else ")")
    tg.video(final, texto_publicacion(ep) + nota)
    if cfg["telegram"]["enviar_clips_sueltos"]:
        for ruta, texto in clips:
            tg.video(ruta, texto)

    estado["enviado"] = True
    estado["video_final"] = final
    _guardar(ruta_estado, estado)
    entrada = {k: ep.get(k) for k in ("historia", "parte", "total", "titulo", "tropo", "resumen", "cliffhanger")}
    if str(len(ep["escenas"]) - 1) not in estado["clips"] and not ep.get("final"):
        # el cliffhanger planeado no salió en video: la próxima parte retoma lo último que sí se vio
        entrada["cliffhanger"] = clips[-1][1] or entrada["cliffhanger"]
    historial.append(entrada)
    _guardar(ruta_hist, historial[-200:])
    log.info("Listo: %s", final)
    return SALIDA_OK


def probar(cfg: dict) -> int:
    """Revisa que todo esté instalado y configurado, sin gastar créditos."""
    ok = True

    def linea(bien: bool, texto: str):
        nonlocal ok
        ok &= bien
        print(("[OK]   " if bien else "[FALLA] ") + texto)

    faltan = cfgmod.faltan_secretos(cfg)
    linea(not faltan, "claves en .env" + (f" (faltan: {', '.join(faltan)})" if faltan else ""))
    linea(bool(shutil.which("ffmpeg")), "ffmpeg instalado")
    exe = cfg["navegador"].get("ejecutable")
    linea(not exe or os.path.exists(exe), f"Chromium en {exe}")
    linea(cfg["navegador"]["sin_ventana"] or bool(os.environ.get("DISPLAY")),
          "pantalla virtual (DISPLAY) activa")
    print(f"       escenas por día con tus créditos: {cfgmod.escenas_por_dia(cfg)}")
    if not faltan:
        tg = _telegram(cfg)
        try:
            tg.mensaje("flow-bot: prueba de conexión OK")
            linea(True, "Telegram (revisa tu chat)")
        except RuntimeError as e:
            linea(False, f"Telegram: {e}")
        try:
            ep = escribir_episodio(cfg, 2, [], os.environ.get("FLOWBOT_GEMINI_API"))
            linea(True, f"Gemini ({ep['modelo']}): '{ep['titulo']}'")
        except ErrorGuion as e:
            linea(False, f"Gemini: {e}")
    return SALIDA_OK if ok else SALIDA_ERROR


def sesion(cfg: dict) -> int:
    from .flow import Flow

    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "diagnostico"
    with Flow(cfg, str(carpeta)) as flow:
        activa = flow.sesion_activa()
        tg.avisar(f"flow-bot: sesión de Flow {'ACTIVA' if activa else 'CERRADA'}", flow.captura("sesion"))
    print("Sesión activa" if activa else "Sesión cerrada")
    return SALIDA_OK if activa else SALIDA_SESION


def explorar(cfg: dict) -> int:
    """Abre Flow, crea un proyecto y manda capturas + lista de botones para calibrar selectores.
    No genera nada, no gasta créditos."""
    from .flow import Flow

    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "diagnostico"
    with Flow(cfg, str(carpeta)) as flow:
        if not flow.sesion_activa():
            tg.avisar("explorar: no hay sesión iniciada", flow.captura("sin_sesion"))
            return SALIDA_SESION
        tg.avisar("explorar: inicio de Flow", flow.captura("inicio"))
        tg.documento(flow.inventario(str(carpeta / "inventario_inicio.json")))
        try:
            flow.nuevo_proyecto()
            tg.avisar("explorar: proyecto nuevo", flow.captura("proyecto"))
            tg.documento(flow.inventario(str(carpeta / "inventario_proyecto.json")))
            boton = flow.buscar("abrir_ajustes", espera=10)
            if boton:
                boton.click()
                time.sleep(1.5)
                tg.avisar("explorar: ajustes abiertos", flow.captura("ajustes"))
                tg.documento(flow.inventario(str(carpeta / "inventario_ajustes.json")))
            else:
                tg.avisar("explorar: no encontré el botón de ajustes")
        except Exception as e:  # noqa: BLE001
            tg.avisar(f"explorar: {e}", flow.captura("error"))
    print(f"Reporte enviado a Telegram. Archivos en {carpeta}")
    return SALIDA_OK


def principal(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flowbot", description="Babynovelas con créditos gratis de Flow")
    ap.add_argument("comando", choices=["correr", "probar", "sesion", "explorar"])
    ap.add_argument("--config")
    ap.add_argument("--env")
    ap.add_argument("--fecha", help="AAAA-MM-DD (solo para pruebas)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = cfgmod.cargar(a.config, a.env)
    except cfgmod.ErrorConfig as e:
        print(e, file=sys.stderr)
        return SALIDA_ERROR
    if a.comando == "probar":
        return probar(cfg)
    if a.comando == "sesion":
        return sesion(cfg)
    if a.comando == "explorar":
        return explorar(cfg)
    with Candado(Path(cfg["carpetas"]["salida"]) / ".candado"):
        try:
            return correr(cfg, a.fecha)
        except Exception as e:  # noqa: BLE001
            log.exception("Error inesperado")
            _telegram(cfg).avisar(f"flow-bot: error inesperado: {e}\n\n{traceback.format_exc()[-1500:]}")
            return SALIDA_ERROR
