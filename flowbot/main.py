"""Punto de entrada: python -m flowbot [correr|probar|sesion|explorar]."""
from __future__ import annotations

import copy
import argparse
import datetime as dt
import fcntl
import json
import logging
import os
import random
import shlex
import shutil
import subprocess
import re
import sys
import hashlib
import time
import traceback
from pathlib import Path

from . import config as cfgmod
from .guion import ErrorGuion, escribir_episodio, prompt_veo, siguiente_parte, texto_publicacion
from . import elenco, montaje, supervisor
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


DIAS_PARA_RETOMAR = 2


def _rotulo_novela(cfg: dict, ep: dict) -> str:
    """"Novela «Cheque en Blanco» (cuenta 4)": para que en Telegram se sepa de qué novela es cada clip."""
    k = cfg.get("_novela")
    if not k:
        return ""
    from . import biblia
    temporadas = biblia.leer(cfg)
    titulo = (temporadas[-1].get("titulo") if temporadas else "") or ep.get("historia") or ep.get("titulo", "")
    return f"Novela «{titulo}» (cuenta {k})"


def _actores(escena: dict) -> str:
    return ", ".join(p for p in (escena.get("personajes") or []) if isinstance(p, str))


def _habla(escena: dict) -> str:
    """Quien dice la línea de la escena ("" si la escena no tiene diálogo)."""
    if not str(escena.get("dialogo") or "").strip():
        return ""
    return escena.get("habla") or (escena.get("personajes") or [""])[0]


def _llevo_voz(flow, escena: dict) -> bool:
    """¿El clip que se acaba de generar llevó la voz fija de quien habla? (personaje de Flow con su voz o la
    voz suelta). 26 dic: la escena 1 de la cuenta 3 salió sin foto (Gemini falló), o sea sin personaje ni
    voz, y Omni le puso otra voz a Don Chema."""
    quien = _habla(escena)
    if not quien:
        return True
    for r in getattr(flow, "ultimas_puestas", None) or []:
        if r.get("personaje") == quien and (r.get("voz_pj") or quien in getattr(flow, "voz_en_personaje", set())):
            return True
        if r.get("voz") and r.get("quien") == quien:
            return True
    return False


def _voz_a_rehacer(cfg: dict, estado: dict, ep: dict, fotos: dict, carpeta: Path) -> list[int]:
    """Escenas ya hechas sin la voz fija que ahora sí pueden llevarla (su personaje ya tiene foto)."""
    if not cfg.get("elenco", {}).get("personajes_flow") or not cfg.get("elenco", {}).get("rehacer_sin_voz", True):
        return []
    voces = cfg["guion"].get("voces_flow") or {}
    if "sin_voz" not in estado:
        # estado de antes de este cambio: un clip generado antes de que existiera la foto de quien habla
        # salió sin personaje, o sea sin su voz
        estado["sin_voz"] = []
        for i, ruta in estado.get("clips", {}).items():
            quien = _habla(ep["escenas"][int(i)])
            clip = _clip(carpeta, ruta)
            if quien and quien in fotos and clip.exists() and Path(fotos[quien]).exists() \
                    and Path(fotos[quien]).stat().st_mtime > clip.stat().st_mtime:
                estado["sin_voz"].append(int(i))
    tope = int(cfg.get("elenco", {}).get("max_rehacer_voz", 3))
    if estado.get("rehechas_voz", 0) >= tope:
        return []
    return [int(i) for i in estado["sin_voz"] if str(i) in estado.get("clips", {})
            and _habla(ep["escenas"][int(i)]) in fotos and voces.get(_habla(ep["escenas"][int(i)]))]


def _clip(carpeta: Path, ruta: str) -> Path:
    """Los clips se guardan con ruta relativa a la carpeta del día (las máquinas cambian)."""
    p = Path(ruta)
    return p if p.is_absolute() else carpeta / p


def episodio_pendiente(base: Path, hoy: str) -> str | None:
    """Fecha de un episodio reciente que quedó a medias (con clips ya pagados), si lo hay."""
    try:
        d_hoy = dt.date.fromisoformat(hoy)
    except ValueError:
        return None
    for atras in range(1, DIAS_PARA_RETOMAR + 1):
        fecha = (d_hoy - dt.timedelta(days=atras)).isoformat()
        e = _json(base / fecha / "estado.json", {})
        if e.get("episodio") and not e.get("enviado") and any(
                _clip(base / fecha, r).exists() for r in e.get("clips", {}).values()):
            return fecha
    return None


def guardar_notas(cfg: dict, tg) -> list[str]:
    """Guarda tus "nota: ..." de Telegram (para el guion de hoy y los siguientes). Devuelve las nuevas."""
    ruta = cfgmod.carpeta_global(cfg) / "notas.json"
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {"ultimo": 0, "notas": []}
    nuevas = [(i, t) for i, t in tg.notas() if i > datos.get("ultimo", 0) and t]
    if nuevas:
        datos["notas"] = (datos.get("notas", []) + [t[:300] for _, t in nuevas])[-15:]
        datos["ultimo"] = max(i for i, _ in nuevas)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    return [t for _, t in nuevas]


def _guion_viejo(cfg: dict, ep: dict) -> bool:
    """Guion de otra temporada, o de una historia nueva cuya trama ya no está entre las del tema."""
    from . import tendencias
    if str(ep.get("temporada", "")) != str(cfg["guion"].get("temporada", "")):
        return True
    if ep.get("capitulo") or int(ep.get("parte", 1) or 1) != 1 or not ep.get("tropo"):
        return False   # capítulo de la biblia o continuación: sigue valiendo
    validas = set(cfg["guion"].get("tropos") or []) | set(tendencias.tramas(cfg))
    return ep["tropo"] not in validas


MARCA_SIN_CREDITOS = ".sin_creditos"



def _lado_corto(clip: str) -> int:
    """Lado corto del video en píxeles (720 en un 720x1280), o 0 si no se pudo leer."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", clip], capture_output=True, text=True, timeout=30)
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return min(w, h)
    except Exception:  # noqa: BLE001
        return 0


class DetenerBloqueos(Exception):
    """Flow bloqueó varias escenas seguidas: se para el día para no gastar créditos."""


HORAS_PAUSA_GOOGLE = 48


def _marca_pausa(base: Path, k: int) -> Path:
    return base / f".pausa_google-{k}"


def _en_pausa(base: Path, k: int) -> bool:
    """Cuenta en pausa porque Google avisó de actividad inusual (48 h)."""
    try:
        return time.time() - float(_marca_pausa(base, k).read_text()) < HORAS_PAUSA_GOOGLE * 3600
    except (OSError, ValueError):
        return False


def _marca(base: Path, k: int) -> Path:
    return base / (MARCA_SIN_CREDITOS if k <= 1 else f"{MARCA_SIN_CREDITOS}-{k}")


def _renovacion(texto: str) -> str:
    """Cuándo renueva Flow los créditos, si su mensaje lo dice ('se renuevan el 2026-12-25 a las 22:24 UTC')."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})\D{1,12}?(\d{1,2}:\d{2})\s*UTC", texto or "")
    if not m:
        return ""
    try:
        return dt.datetime.fromisoformat(f"{m.group(1)}T{int(m.group(2).split(':')[0]):02d}:{m.group(2).split(':')[1]}:00+00:00").isoformat()
    except ValueError:
        return ""


_ARRANQUE = time.time()
HORAS_REINTENTO_CREDITOS = 2.5


def _sin_creditos_cuenta(base: Path, hoy: str, k: int) -> bool:
    """La marca dura hasta la hora de renovación que dio Flow (25 dic: la cuenta 1 renovaba a las 22:24 UTC
    y la marca por fecha la daba por gastada todo el día); sin esa hora, hasta que cambie la fecha."""
    try:
        if _forzar() and _marca(base, k).stat().st_mtime < _ARRANQUE:
            return False   # forzar: probar otra vez aunque una corrida anterior la marcó (preguntar no gasta)
        lineas = _marca(base, k).read_text().split()
    except OSError:
        return False
    if len(lineas) > 1:
        try:
            return dt.datetime.now(dt.timezone.utc) < dt.datetime.fromisoformat(lineas[1])
        except ValueError:
            pass
    # sin hora de renovación: se vuelve a probar a las 2,5 h (30 dic: Flow no renueva a medianoche y una corrida de
    # madrugada dejaba la cuenta marcada todo el día; preguntarle al agente sin créditos no gasta nada)
    return (bool(lineas) and lineas[0] == hoy
            and time.time() - _marca(base, k).stat().st_mtime < HORAS_REINTENTO_CREDITOS * 3600)


def _sin_creditos_hoy(base: Path, hoy: str, n: int | list = 1) -> bool:
    """¿Ya no queda ninguna cuenta con créditos hoy? (n: cuántas cuentas, o la lista de cuentas activas)"""
    lista = n if isinstance(n, list) else range(1, n + 1)
    return all(_sin_creditos_cuenta(base, hoy, k) for k in lista)


def _forzar() -> bool:
    """FLOWBOT_FORZAR=1 (casilla "forzar" del workflow): hacer el episodio de hoy aunque el día quedó
    marcado como usado para terminar el episodio anterior. No salta un episodio ya enviado ni los créditos."""
    return os.environ.get("FLOWBOT_FORZAR") == "1"


def _enviado(estado: dict) -> bool:
    return bool(estado.get("enviado")) and not (estado.get("omitido") and _forzar())


def _cuenta_inicial() -> int:
    """Con qué cuenta de Google empieza correr (FLOWBOT_EMPEZAR_CUENTA); luego siguen las demás en orden."""
    try:
        return max(1, int(os.environ.get("FLOWBOT_EMPEZAR_CUENTA") or 1))
    except ValueError:
        return 1


def ya_enviado_hoy(cfg: dict, hoy: str | None = None) -> bool:
    """¿No queda nada que hacer hoy? (episodio enviado, o ya no hay créditos de Flow hoy)"""
    hoy = hoy or dt.date.today().isoformat()
    base = Path(cfg["carpetas"]["salida"])
    return _enviado(_json(base / hoy / "estado.json", {})) or _sin_creditos_hoy(base, hoy, cfgmod.cuentas_activas(cfg))


def motivo_nada_hoy(cfg: dict, hoy: str | None = None) -> str:
    """Por qué no hay nada que hacer ahora (para el registro de GitHub), o '' si hay trabajo."""
    hoy = hoy or dt.date.today().isoformat()
    base = Path(cfg["carpetas"]["salida"])
    if cfgmod.novelas_activas(cfg):   # cada cuenta su novela: hay trabajo si alguna tiene créditos
        horas = []
        for k in cfgmod.cuentas_activas(cfg):
            base_k = base / f"c{k}"
            if not (_sin_creditos_cuenta(base_k, hoy, k) or _en_pausa(base_k, k)):
                return ""
            try:
                partes = _marca(base_k, k).read_text().split()
                horas.append(f"cuenta {k}: {partes[1][11:16]} UTC" if len(partes) > 1 else f"cuenta {k}: mañana")
            except OSError:
                horas.append(f"cuenta {k}: en pausa")
        return "Ninguna cuenta tiene créditos de Flow ahora. Se renuevan: " + ", ".join(horas) + "."
    if _enviado(_json(base / hoy / "estado.json", {})):
        return "El episodio de hoy ya se envió."
    cuentas = cfgmod.cuentas_activas(cfg)
    if _sin_creditos_hoy(base, hoy, cuentas):
        horas = []
        for k in cuentas:
            try:
                partes = _marca(base, k).read_text().split()
                if len(partes) > 1:
                    horas.append(f"cuenta {k}: {partes[1][11:16]} UTC")
            except OSError:
                pass
        return ("Ninguna cuenta tiene créditos de Flow ahora."
                + (f" Se renuevan: {', '.join(horas)}." if horas else " Se renuevan mañana."))
    return ""


def _al_salir_de_flow() -> None:
    """Gancho opcional (GitHub Actions): deja de usar el Android en cuanto Flow termina,
    para que el montaje y el envío a Telegram no gasten sus datos."""
    cmd = os.environ.get("FLOWBOT_AL_SALIR_DE_FLOW")
    if cmd:
        subprocess.run(shlex.split(cmd), check=False)


def _msg_sesion_cerrada() -> str:
    if os.environ.get("FLOWBOT_LOGIN_AUTO") == "1":
        return ("flow-bot: se cerró la sesión de Google en Flow. No gasté créditos.\n"
                "Ahora te mando el enlace para iniciar sesión; cuando termines, sigo con el episodio.")
    if os.environ.get("FLOWBOT_ENTORNO") == "actions":
        return ("flow-bot: se cerró la sesión de Google en Flow. No gasté créditos.\n"
                "Corre la acción login en GitHub y luego correr.")
    return ("flow-bot: se cerró la sesión de Google en Flow. No gasté créditos.\n"
            "Inicia sesión otra vez (/login, o login.sh en el teléfono) y vuelve a correr.")


def _subtitulos_reales(cfg: dict, clips: list) -> list:
    """Veo a veces cambia las palabras del guion: los subtítulos van con lo que de verdad se dice."""
    from .guion import transcribir
    salida, cambiados = [], 0
    for ruta, texto in clips:
        try:
            real = transcribir(cfg, ruta, texto, os.environ.get("FLOWBOT_GEMINI_API"))
        except Exception as e:  # noqa: BLE001 - sin transcripción se usa el guion
            log.warning("No pude escuchar %s: %s", Path(ruta).name, str(e)[:200])
            real = texto
        if real != texto:
            cambiados += 1
            log.info("Subtítulo de %s: guion %r → dicho %r", Path(ruta).name, texto, real)
        salida.append((ruta, real))
    if cambiados:
        log.info("Subtítulos corregidos con el audio real en %d de %d clips", cambiados, len(clips))
    return salida


def _sin_tiempo(inicio: float) -> bool:
    """True si ya no da tiempo de generar otra escena y además editar antes del límite de la corrida."""
    limite = float(os.environ.get("FLOWBOT_LIMITE_MINUTOS") or 0)
    # 25 dic: la instalación tardó 27 min (apt lento): se cuenta desde que empezó la corrida en GitHub,
    # no desde que arrancó Python, para no pasarse del límite del trabajo sin guardar el estado
    try:
        inicio = min(inicio, float(os.environ.get("FLOWBOT_INICIO_JOB") or inicio))
    except ValueError:
        pass
    return bool(limite) and (time.time() - inicio) / 60 > limite - 40


def correr(cfg: dict, hoy: str | None = None) -> int:
    """Con novelas activas, cada cuenta hace su propia novela (su elenco, su historia y su proyecto de Flow)
    con sus créditos del día; si no, todas las cuentas hacen juntas un mismo episodio."""
    if not cfgmod.novelas_activas(cfg):
        return _correr_episodio(cfg, hoy)
    _migrar_a_novelas(cfg)
    activas = cfgmod.cuentas_activas(cfg)
    pedida = _cuenta_inicial()
    orden = ([pedida] if pedida in activas else []) + [k for k in activas if k != pedida]
    resultados = []
    hubo_flow = False
    for k in orden:
        cfg_k = cfgmod.con_novela(cfg, k)
        base_k = Path(cfg_k["carpetas"]["salida"])
        base_k.mkdir(parents=True, exist_ok=True)
        try:
            _reconsiderar_tomas(cfg_k, base_k, hoy or dt.date.today().isoformat())
        except Exception as e:  # noqa: BLE001
            log.warning("No pude volver a revisar las tomas de la cuenta %d: %s", k, e)
        if _sin_creditos_cuenta(base_k, hoy or dt.date.today().isoformat(), k) or _en_pausa(base_k, k):
            log.info("Novela de la cuenta %d: sin créditos o en pausa ahora", k)
            continue
        if hubo_flow:   # no saltar de una cuenta a otra al instante desde la misma casa
            time.sleep(random.uniform(*cfg["flow"].get("pausa_entre_cuentas", [180, 480])))
        log.info("===== Novela de la cuenta %d (temporada %s) =====", k, cfg_k["guion"]["temporada"])
        hubo_flow = True
        hoy_k = hoy or dt.date.today().isoformat()
        dias_k = int((cfg.get("novelas") or {}).get("dias_maximos", 10))
        for vuelta in range(2):   # si terminó un episodio y le quedan créditos, empieza el siguiente
            cfg_k = cfgmod.con_novela(cfg, k)   # al terminar su episodio la cuenta puede pasar a otro mundo
            try:
                _apartar_mundo_anterior(cfg_k, base_k)
                r = _correr_episodio(cfg_k, hoy)
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001  (una novela con problemas no frena a las demás)
                log.exception("Novela de la cuenta %d: %s", k, e)
                _telegram(cfg).avisar(f"flow-bot: la novela de la cuenta {k} tuvo un error: {str(e)[:300]}")
                r = SALIDA_ERROR
            if (r != SALIDA_OK or _sin_creditos_cuenta(base_k, hoy_k, k) or _en_pausa(base_k, k)
                    or _episodio_en_curso(base_k, hoy_k, dias_k) or _sin_tiempo(time.time())):
                break
            log.info("Novela de la cuenta %d: episodio terminado y quedan créditos; empiezo el siguiente", k)
        resultados.append(r)
        if _sin_tiempo(time.time()):
            log.info("Se acaba el tiempo de la corrida: las demás novelas siguen en la próxima")
            break
    try:
        _entregar_juntos(cfg, activas)
    except Exception as e:  # noqa: BLE001
        log.warning("No pude mandar los episodios listos: %s", e)
    if not resultados:
        return SALIDA_OK
    if all(r == SALIDA_SESION for r in resultados):
        return SALIDA_SESION
    return SALIDA_OK if any(r == SALIDA_OK for r in resultados) else resultados[-1]


def _reconsiderar_tomas(cfg: dict, base: Path, hoy: str) -> None:
    """Una toma que se mandó a rehacer y no se pudo repetir (sin créditos) se revisa una vez más: si pasa, se
    usa y no se gastan otros 24 créditos en la misma escena."""
    dia = _episodio_en_curso(base, hoy, int((cfg.get("novelas") or {}).get("dias_maximos", 10)))
    if not dia:
        return
    carpeta, ruta = base / dia, base / dia / "estado.json"
    estado = _json(ruta, {})
    ep = estado.get("episodio") or {}
    if ep.get("temporada") != cfg["guion"].get("temporada"):
        return
    for i, tomas in list((estado.get("tomas") or {}).items()):
        if i in estado.get("clips", {}) or not tomas or tomas[-1][1].get("reconsiderada"):
            continue
        toma, n = carpeta / tomas[-1][0], int(i) + 1
        if not toma.exists():
            continue
        escena, previo = ep["escenas"][int(i)], carpeta / "clips" / f"escena_{int(i):02d}.mp4"
        rev = supervisor.revisar(cfg, str(toma), escena, prompt_veo(escena, cfg), n, len(ep["escenas"]), carpeta,
                                 str(previo) if previo.exists() else None)
        rev["reconsiderada"] = True
        tomas[-1][1] = rev
        pasa = rev.get("veredicto") == "ok"
        rotulo = _rotulo_novela(cfg, ep)
        nota = "" if pasa else "\n(Toma de prueba: la voy a rehacer. " + "; ".join(rev.get("problemas") or [])[:300] + ")"
        _telegram(cfg).video(str(toma), (f"{rotulo}\n" if rotulo else "")
                             + f"Escena {n} de {len(ep['escenas'])} · Capítulo «{ep.get('titulo', '')}»{nota}")
        if pasa:
            destino = carpeta / "clips" / f"escena_{n:02d}.mp4"
            shutil.copyfile(toma, destino)
            estado.setdefault("clips", {})[i] = str(destino.relative_to(carpeta))
            estado["tomas"].pop(i)
            supervisor.guardar(carpeta, n, rev)
        log.info("Escena %d: %s la toma que había quedado pendiente", n, "uso" if pasa else "no paso")
        _guardar(ruta, estado)


def _apartar_mundo_anterior(cfg: dict, base: Path) -> None:
    """La cuenta ya pasó a otro mundo (perritos): los episodios de los actores que quedaron a medias se
    apartan para que no se retomen."""
    if not cfg.get("_mundo"):
        return
    for d in sorted(x for x in base.iterdir() if x.is_dir() and x.name[:4].isdigit()):
        e = _json(d / "estado.json", {})
        ep = e.get("episodio")
        if ep and not e.get("enviado") and str(ep.get("temporada", "")) != str(cfg["guion"]["temporada"]):
            e.update(enviado=True, omitido=f"la cuenta pasó a la novela de {cfg['_mundo']}")
            _guardar(d / "estado.json", e)
            log.info("Aparto el episodio a medias del %s: la cuenta pasó al mundo %s", d.name, cfg["_mundo"])


def _entregar_juntos(cfg: dict, activas: list[int]) -> None:
    """Manda por Telegram los episodios editados de las novelas cuando cada novela activa tiene el suyo listo
    (los 4 juntos). Si una novela se atrasa más de novelas.espera_maxima_dias, manda los que ya están."""
    base = Path(cfg["carpetas"]["salida"])
    listos: dict[int, list[Path]] = {}
    for k in activas:
        for d in sorted((base / f"c{k}").glob("[0-9]*")):
            e = _json(d / "estado.json", {})
            if e.get("pendiente_entrega") and e.get("video_final") and (d / e["video_final"]).exists():
                listos.setdefault(k, []).append(d)
    if not listos:
        return
    espera = float((cfg.get("novelas") or {}).get("espera_maxima_dias", 2)) * 86400
    mas_viejo = min(_json(d / "estado.json", {})["pendiente_entrega"] for ds in listos.values() for d in ds)
    if len(listos) < len(activas) and time.time() - mas_viejo < espera:
        faltan = [str(k) for k in activas if k not in listos]
        log.info("Episodios listos de las novelas %s; espero a las cuentas %s para mandarlos juntos",
                 sorted(listos), ", ".join(faltan))
        return
    tg = _telegram(cfg)
    total = sum(len(v) for v in listos.values())
    tg.avisar(f"flow-bot: {total} episodio(s) editado(s) por Claude, uno por novela:")
    for k in sorted(listos):
        for d in listos[k]:
            ruta_e = d / "estado.json"
            e = _json(ruta_e, {})
            ep = e.get("episodio") or {}
            cabeza = "\n".join(x for x in (e.get("rotulo") or f"Novela de la cuenta {k}",
                                            f"Capítulo «{ep.get('titulo', '')}»",
                                            ("Actores: " + ", ".join(e.get("actores") or [])) if e.get("actores") else "")
                               if x)
            tg.video(str(d / e["video_final"]), cabeza + "\n\n" + (e.get("texto_final") or ""))
            e.pop("pendiente_entrega", None)
            e["entregado"] = time.time()
            _guardar(ruta_e, e)


def _migrar_a_novelas(cfg: dict) -> None:
    """Una sola vez: lo que había antes (temporada, fotos, historial, episodio a medias) pasa a la novela de la
    cuenta 1, que sigue esa misma historia."""
    base = Path(cfg["carpetas"]["salida"])
    c1 = base / "c1"
    if c1.exists():
        return
    c1.mkdir(parents=True)
    for nombre in ("historial.json", "aprendizaje.json"):
        if (base / nombre).exists():
            shutil.copy2(base / nombre, c1 / nombre)
    for sub in ("biblia", "elenco"):
        if (base / sub).is_dir():
            shutil.copytree(base / sub, c1 / sub, dirs_exist_ok=True)
    for m in list(base.glob(".sin_creditos*")) + list(base.glob(".pausa_google-*")):
        k = m.name.rsplit("-", 1)[-1] if "-" in m.name else "1"
        destino = base / f"c{k if k.isdigit() else 1}"
        destino.mkdir(parents=True, exist_ok=True)
        shutil.copy2(m, destino / m.name)
    for d in sorted(base.iterdir()):
        if d.is_dir() and d.name[:4].isdigit():
            e = _json(d / "estado.json", {})
            if e.get("episodio") and not e.get("enviado"):
                shutil.copytree(d, c1 / d.name, dirs_exist_ok=True)
                log.info("El episodio a medias del %s pasa a la novela de la cuenta 1", d.name)
    log.info("Novelas por cuenta: la temporada anterior sigue en la cuenta 1")


def _episodio_en_curso(base: Path, hoy: str, dias: int) -> str | None:
    """Novela por cuenta: la carpeta del episodio sin terminar más reciente (aunque aún no tenga clips)."""
    try:
        d_hoy = dt.date.fromisoformat(hoy)
    except ValueError:
        return None
    for d in sorted((x for x in base.iterdir() if x.is_dir() and x.name[:4].isdigit()), reverse=True):
        try:
            if (d_hoy - dt.date.fromisoformat(d.name[:10])).days > dias:
                continue
        except ValueError:
            continue
        e = _json(d / "estado.json", {})
        if e.get("episodio") and not e.get("enviado") and not e.get("omitido"):
            return d.name
    return None


def _carpeta_nueva(base: Path, hoy: str) -> str:
    """Nombre para un episodio nuevo: la fecha, o fecha-2, fecha-3… si ese día ya se terminó otro."""
    if not (base / hoy).exists():
        return hoy
    k = 2
    while (base / f"{hoy}-{k}").exists():
        k += 1
    return f"{hoy}-{k}"


def _correr_episodio(cfg: dict, hoy: str | None = None) -> int:
    from .flow import (SESION_ABIERTA, SESION_CERRADA, ActividadInusual, ErrorFlow, FalloAudio, FalloGeneracion, Flow, NoDescargado,
                       SinCreditos)
    inicio_corrida = time.time()

    tg = _telegram(cfg)
    faltan = cfgmod.faltan_secretos(cfg)
    if faltan:
        log.error("Faltan en .env: %s", ", ".join(faltan))
        return SALIDA_ERROR

    supervisor._FALLOS.update(claude=0, gemini=0)   # cada corrida empieza con el supervisor encendido
    try:
        nuevas = guardar_notas(cfg, tg)
        if nuevas:
            tg.avisar("flow-bot: anoté tus notas para los guiones:\n" + "\n".join(f"- {n}" for n in nuevas))
    except Exception as e:  # noqa: BLE001
        log.warning("No pude leer las notas de Telegram: %s", e)
    base = Path(cfg["carpetas"]["salida"])
    hoy = hoy or dt.date.today().isoformat()
    novela = cfg.get("_novela")
    dias_max = int((cfg.get("novelas") or {}).get("dias_maximos", 10)) if novela else DIAS_PARA_RETOMAR
    if novela:
        if _sin_creditos_hoy(base, hoy, cfgmod.cuentas_activas(cfg)):
            log.info("Novela %s: sin créditos de Flow ahora", novela)
            return SALIDA_OK
        dia = _episodio_en_curso(base, hoy, dias_max) or _carpeta_nueva(base, hoy)
    elif _enviado(_json(base / hoy / "estado.json", {})):
        log.info("El episodio de %s ya se envió.", hoy)
        return SALIDA_OK
    if not novela and _json(base / hoy / "estado.json", {}).get("omitido"):   # forzado: el día empieza de cero
        (base / hoy / "estado.json").unlink()
        log.info("Forzado: hago el episodio de %s aunque el día se usó para terminar el anterior", hoy)
    if not novela and _sin_creditos_hoy(base, hoy, cfgmod.cuentas_activas(cfg)):
        log.info("Hoy ya se acabaron los créditos de Flow; se sigue mañana.")
        return SALIDA_OK
    if not novela:
        dia = hoy
    if not novela and not _json(base / hoy / "estado.json", {}).get("episodio"):
        pendiente = episodio_pendiente(base, hoy)
        if pendiente:
            # los clips de ese día ya costaron créditos: se termina ese episodio primero
            dia = pendiente
            log.info("Retomo el episodio que quedó a medias el %s", dia)
    carpeta = base / dia
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta_estado = carpeta / "estado.json"
    estado = _json(ruta_estado, {"clips": {}, "fallidas": [], "enviado": False})
    if dia != hoy and not novela:
        tg.avisar(f"flow-bot: termino primero el episodio del {dia} que quedó a medias "
                  f"({len(estado['clips'])} clips ya hechos).")

    n = int(cfg["creditos"]["maximo_escenas"]) if novela else cfgmod.escenas_por_dia(cfg)
    ruta_hist = base / "historial.json"
    historial = _json(ruta_hist, [])

    if estado.get("episodio") and not estado.get("clips") and _guion_viejo(cfg, estado["episodio"]):
        # todavía no costó créditos y es de una trama que ya no va con el tema: se escribe de nuevo
        log.info("Descarto el guion sin clips (trama fuera del tema actual): %s", estado["episodio"].get("titulo"))
        estado.pop("episodio", None)
    if not estado.get("episodio"):
        plan = siguiente_parte(cfg, historial)
        from . import tendencias
        if plan["nueva"] or tendencias.hace_falta(cfg, hoy):   # cada pocos días: qué funciona hoy en el género
            try:
                nuevas = tendencias.actualizar(cfg, hoy, os.environ.get("FLOWBOT_GEMINI_API"))
                if nuevas:
                    tg.avisar(tendencias.informe(nuevas))
                    plan = siguiente_parte(cfg, historial)
            except Exception as e:  # noqa: BLE001
                log.warning("Tendencias: %s", e)
        try:
            estado["episodio"] = escribir_episodio(cfg, n, historial, os.environ.get("FLOWBOT_GEMINI_API"), plan)
        except ErrorGuion as e:
            tg.avisar(f"flow-bot: no pude escribir el guion de hoy.\n{e}")
            return SALIDA_ERROR
        _guardar(ruta_estado, estado)
        log.info("Guion: %s", estado["episodio"]["titulo"])
    ep = estado["episodio"]

    fotos = {}
    bloqueos_refs = 0
    if cfg.get("elenco", {}).get("referencias", True):
        try:   # misma cara en todas las escenas: foto fija de cada personaje (se hace una vez por temporada)
            quienes = list(dict.fromkeys(n for e in ep["escenas"] for n in e["personajes"]))
            fotos = elenco.preparar(cfg, quienes, os.environ.get("FLOWBOT_GEMINI_API"))
            primera = ep["escenas"][0]
            lugar = elenco.preparar_lugar(cfg, primera.get("escenario", ""), primera.get("lugar", ""),
                                          os.environ.get("FLOWBOT_GEMINI_API"))
            if lugar:
                fotos["@lugar"] = lugar
        except Exception as e:  # noqa: BLE001 - sin fotos se sigue con solo texto
            log.warning("Sin fotos del elenco: %s", e)
    pendientes = [i for i in range(len(ep["escenas"]))
                  if str(i) not in estado["clips"] or not _clip(carpeta, estado["clips"][str(i)]).exists()]
    pendientes += [i for i in _voz_a_rehacer(cfg, estado, ep, fotos, carpeta) if i not in pendientes]
    sin_creditos = False
    bloqueos_total, escenas_bloqueadas = 0, set()
    detenido = False   # Flow paró por un problema: las escenas que faltan se hacen en la próxima corrida
    voz_ok: dict[str, bool] = {}   # clip -> si llevó la voz fija de quien habla
    if pendientes:
        huellas = {hashlib.sha256(_clip(carpeta, r).read_bytes()).hexdigest()   # nunca aceptar como nuevo
                   for r in estado["clips"].values() if _clip(carpeta, r).exists()}  # un clip que ya tenemos
        activas = cfgmod.cuentas_activas(cfg)   # se salta las cuentas sin sesión (p. ej. la 2 si iniciaste la 3)
        n_cuentas = len(activas)
        try:
            pedida = _cuenta_inicial()
            primera = pedida if pedida in activas else activas[0]
            orden_cuentas = [primera] + [c for c in activas if c != primera]
            for pos, k in enumerate(orden_cuentas):
                siguiente = orden_cuentas[pos + 1] if pos + 1 < n_cuentas else None
                if _sin_creditos_cuenta(base, hoy, k) or _en_pausa(base, k):
                    continue
                if pos > 0:   # no saltar de una cuenta a otra al instante desde la misma casa
                    time.sleep(random.uniform(*cfg["flow"].get("pausa_entre_cuentas", [180, 480])))
                pendientes = [i for i in range(len(ep["escenas"]))
                              if str(i) not in estado["clips"] or not _clip(carpeta, estado["clips"][str(i)]).exists()]
                pendientes += [i for i in _voz_a_rehacer(cfg, estado, ep, fotos, carpeta) if i not in pendientes]
                if not pendientes:
                    break
                nombre = f" (cuenta {k})" if n_cuentas > 1 else ""
                flow = Flow(cfgmod.con_cuenta(cfg, k), str(carpeta / "capturas"), os.environ.get("FLOWBOT_SELECTORES"))
                flow.huellas |= huellas
                try:
                    flow.abrir()
                    sesion = flow.estado_sesion()
                    if sesion == SESION_CERRADA:
                        if novela:   # cada novela tiene su cuenta: el login automático no la arreglaría
                            tg.avisar(f"flow-bot: la cuenta {k} (su novela) no tiene la sesión de Google abierta. "
                                      f"No gasté créditos. Corre la acción login con cuenta {k}; las otras novelas "
                                      "siguen.", flow.captura(f"sin_sesion_{k}"))
                            return SALIDA_SESION
                        if siguiente:
                            tg.avisar(f"flow-bot: la cuenta {k} de Flow no tiene la sesión abierta; sigo con la "
                                      f"cuenta {siguiente}. Para arreglarla corre la acción login con cuenta {k}.",
                                      flow.captura(f"sin_sesion_{k}"))
                            continue
                        if estado["clips"] or pos > 0:
                            tg.avisar(_msg_sesion_cerrada() + nombre, flow.captura("sin_sesion"))
                            break
                        tg.avisar(_msg_sesion_cerrada(), flow.captura("sin_sesion"))
                        return SALIDA_SESION
                    if sesion != SESION_ABIERTA:
                        tg.avisar("flow-bot: no reconozco la página de Flow (puede que Google la haya cambiado). "
                                  "La sesión parece seguir abierta. No gasté créditos.\n"
                                  "Corre explorar y pásale el reporte a Claude.", flow.captura("pagina_rara"))
                        return SALIDA_ERROR
                    # novela por cuenta: el episodio se hace entero en un mismo proyecto de Flow (el agente ve
                    # las escenas anteriores y los personajes ya están ahí)
                    mundo = f"-{cfg['_mundo']}" if cfg.get("_mundo") else ""
                    ruta_proy = base / f"proyecto_flow{mundo}.txt"   # uno por novela: sirve para todos sus episodios
                    guardado = ruta_proy.read_text().strip() if novela and ruta_proy.exists() else ""
                    if not (guardado and flow.abrir_proyecto(guardado)):
                        flow.nuevo_proyecto()
                        if novela and flow.url_proyecto():
                            ruta_proy.write_text(flow.url_proyecto())
                    flow.ajustar()
                    if cfg.get("elenco", {}).get("personajes_flow") and cfg.get("elenco", {}).get("referencias", True):
                        # 25 dic (Jeremi): cada cuenta sube de entrada a todos los personajes del episodio a su
                        # proyecto de Flow; los que aún no tienen foto se crean cuando salga su primera escena
                        voces_pj = cfg["guion"].get("voces_flow") or {}
                        quienes_pj = list(dict.fromkeys(n for j in pendientes for n in ep["escenas"][j]["personajes"]))
                        if cfg.get("_mundo") and cfg["elenco"].get("generar_en_flow"):
                            nuevos = _personajes_en_flow(cfg, flow, tg)   # todo el elenco, antes de la escena 1
                            fotos.update({n: f for n, f in nuevos.items() if n not in fotos})
                        creados, sin_foto = [], []
                        for quien in quienes_pj:
                            if quien not in fotos:
                                sin_foto.append(quien)
                            elif flow.crear_personaje(quien, str(fotos[quien]), voces_pj.get(quien, ""),
                                                      cfg["guion"]["personajes"].get(quien, "").strip()):
                                creados.append(quien)
                        if quienes_pj:
                            log.info("Personajes en Flow%s: creados %s; sin foto todavía %s",
                                     nombre, creados or "-", sin_foto or "-")
                    if flow.avisos:
                        tg.avisar("flow-bot: aviso con los ajustes de Flow:\n- " + "\n- ".join(flow.avisos)
                                  + "\nSigo generando igual.", flow.captura("ajustes"))
                    pausa = cfg["flow"]["pausa_entre_clips"]
                    sin_creditos = False
                    for paso, i in enumerate(pendientes):
                        if _sin_tiempo(inicio_corrida):
                            # la corrida se acerca al límite de GitHub: lo que falta se hace en la próxima
                            log.warning("Se acaba el tiempo de la corrida; dejo la escena %d para la próxima", i + 1)
                            detenido = True
                            break
                        escena = ep["escenas"][i]
                        destino = str(carpeta / "clips" / f"escena_{i + 1:02d}.mp4")
                        correccion = ""
                        rehace_voz = str(i) in estado["clips"] and Path(destino).exists()
                        if rehace_voz:   # la vieja (con otra voz) queda de respaldo por si la nueva no sale
                            vieja = carpeta / "clips" / f"escena_{i + 1:02d}_sinvoz.mp4"
                            Path(destino).replace(vieja)
                            estado["clips"][str(i)] = str(vieja.relative_to(carpeta))
                            estado["rehechas_voz"] = estado.get("rehechas_voz", 0) + 1
                            _guardar(ruta_estado, estado)
                            log.info("Rehago la escena %d con la voz fija de %s%s", i + 1, _habla(escena), nombre)
                        # tomas que el supervisor mandó a rehacer: no se botan, al final se elige la mejor
                        tomas = [t for t in (estado.get("tomas") or {}).get(str(i), []) if (carpeta / t[0]).exists()]

                        def _aceptar(rev: dict) -> None:
                            if tomas:   # varias tomas de la escena: Claude elige la mejor según lo ya filmado
                                candidatas = [(str(carpeta / t[0]), t[1]) for t in tomas]
                                if Path(destino).exists():
                                    candidatas.append((destino, rev))
                                j, motivo = supervisor.elegir(cfg, candidatas, escena, i + 1, carpeta,
                                                              str(previo) if previo.exists() else None)
                                if candidatas[j][0] != destino:
                                    shutil.copyfile(candidatas[j][0], destino)
                                    voz_ok[destino] = voz_ok.get(candidatas[j][0], True)
                                    rev = candidatas[j][1]
                                if len(candidatas) > 1:
                                    log.info("Escena %d: uso la toma %d de %d", i + 1, j + 1, len(candidatas))
                                (estado.get("tomas") or {}).pop(str(i), None)
                            supervisor.guardar(carpeta, i + 1, rev)
                            if cfg.get("elenco", {}).get("referencias", True):
                                for quien, cara in (rev.get("caras") or {}).items():
                                    if quien in escena["personajes"] and quien not in fotos:
                                        f = elenco.foto_desde_clip(cfg, quien, destino, cara.get("segundo"),
                                                                   cara.get("lado", "center"), cara.get("altura"))
                                        if f:
                                            fotos[quien] = f
                            estado["clips"][str(i)] = str(Path(destino).relative_to(carpeta))
                            sin_voz = estado.setdefault("sin_voz", [])
                            if i in sin_voz:
                                sin_voz.remove(i)
                            if not voz_ok.get(destino, True):
                                sin_voz.append(i)
                            if cfg["telegram"].get("enviar_clips_al_momento"):
                                try:
                                    rotulo = _rotulo_novela(cfg, ep)
                                    tg.video(destino, (f"{rotulo}\n" if rotulo else "")
                                             + f"Escena {i + 1} de {len(ep['escenas'])} · Capítulo «{ep.get('titulo', '')}»"
                                             + (f"\nActores: {_actores(escena)}" if _actores(escena) else "")
                                             + (f"\n{_habla(escena)}: {escena.get('dialogo', '')}" if _habla(escena)
                                                else "")
                                             + ("\n(rehecha con su voz fija)" if rehace_voz else ""))
                                except Exception as e:  # noqa: BLE001  (una vista previa no frena nada)
                                    log.warning("No pude mandar la vista previa: %s", e)
                            if i in estado["fallidas"]:
                                estado["fallidas"].remove(i)
                            _guardar(ruta_estado, estado)

                        previo = carpeta / "clips" / f"escena_{i:02d}.mp4"
                        fallo_audio = False
                        guardado = (estado.get("sin_bajar") or {}).pop(str(i), None)
                        if guardado and not rehace_voz:   # se generó en una corrida anterior y no se pudo bajar
                            for src in guardado.get("srcs") or []:
                                try:
                                    if flow.descargar(src, destino):
                                        log.info("Escena %d: bajé el clip que quedó en Flow sin gastar créditos", i + 1)
                                        break
                                except FalloGeneracion as e:
                                    log.warning("Escena %d: el clip guardado tampoco bajó: %s", i + 1, e)
                            _guardar(ruta_estado, estado)
                            if Path(destino).exists():
                                voz_ok[destino] = bool(guardado.get("voz", True))
                                _aceptar(supervisor.revisar(cfg, destino, escena, prompt_veo(escena, cfg), i + 1,
                                                            len(ep["escenas"]), carpeta,
                                                            str(previo) if previo.exists() else None))
                                continue
                        for intento in range(cfg["flow"]["reintentos_por_escena"] + 1):
                            try:
                                log.info("Generando escena %d (intento %d)%s", i + 1, intento + 1, nombre)
                                # el reintento va con un prompt más tranquilo por si Flow lo rechazó
                                # (si lo pidió el supervisor, va el mismo prompt con la corrección)
                                previo = carpeta / "clips" / f"escena_{i:02d}.mp4"
                                refs = elenco.referencias(cfg, escena, fotos, str(previo) if previo.exists() else None,
                                                          carpeta) if (intento == 0 or correccion or fallo_audio) and \
                                    cfg.get("elenco", {}).get("referencias", True) else []
                                if fallo_audio:   # solo el personaje que habla lleva su voz; los demás, nada
                                    quien = _habla(escena)
                                    refs = [r for r in refs if not (r.get("personaje") and r["personaje"] != quien)
                                            and not (r.get("voz") and r.get("quien") != quien)]
                                # (la toma que pide el supervisor lleva personajes y fotos como la primera;
                                # solo el reintento tras un bloqueo va sin ellas)
                                prompt = prompt_veo(escena, cfg, suave=intento > 0 and not correccion and not fallo_audio)
                                continuidad = supervisor.notas(carpeta)[-3:]
                                if continuidad:   # lo que de verdad salió en los clips anteriores
                                    prompt += " Continuity with the clips already filmed: " + " ".join(continuidad)
                                if correccion:
                                    prompt += f" Fix from the previous take: {correccion}"
                                flow.generar(prompt, destino, refs=refs)
                                voz_ok[destino] = _llevo_voz(flow, escena)
                                lado = _lado_corto(destino)
                                pedida = int(re.sub(r"\D", "", str(cfg["flow"].get("resolucion") or "0")) or 0)
                                if pedida and lado and lado < pedida * 0.9 and not estado.get("aviso_resolucion"):
                                    estado["aviso_resolucion"] = True
                                    tg.avisar(f"flow-bot: la escena {i + 1} salió en {lado}p y no en {pedida}p{nombre}. "
                                              "El agente de Flow no respetó la calidad; te aviso por si se repite.")
                                rev = supervisor.revisar(cfg, destino, escena, prompt, i + 1, len(ep["escenas"]),
                                                         carpeta, str(previo) if previo.exists() else None,
                                                         toma=len(tomas) + 1)
                                max_rehacer = int(cfg.get("calidad", {}).get("max_rehacer", 2))
                                if (rev["veredicto"] == "rehacer" and estado.get("rehechos", 0) < max_rehacer
                                        and intento < cfg["flow"]["reintentos_por_escena"] and not _sin_tiempo(inicio_corrida)):
                                    estado["rehechos"] = estado.get("rehechos", 0) + 1
                                    _guardar(ruta_estado, estado)
                                    correccion = rev.get("correccion") or "; ".join(rev["problemas"])
                                    tg.avisar(f"flow-bot: el supervisor rehace la escena {i + 1}: "
                                              + "; ".join(rev["problemas"])[:300])
                                    toma = carpeta / "clips" / f"escena_{i + 1:02d}_toma{len(tomas) + 1}.mp4"
                                    Path(destino).replace(toma)   # se guarda por si la nueva sale peor
                                    voz_ok[str(toma)] = voz_ok.get(destino, True)
                                    tomas.append([str(toma.relative_to(carpeta)), rev])
                                    estado.setdefault("tomas", {})[str(i)] = tomas
                                    _guardar(ruta_estado, estado)
                                    continue
                                _aceptar(rev)
                                break
                            except NoDescargado as e:
                                # el clip existe en el proyecto de Flow (créditos ya gastados): no se vuelve a
                                # generar. Se guarda su dirección y se baja en la próxima corrida.
                                log.warning("Escena %d: %s", i + 1, e)
                                estado.setdefault("sin_bajar", {})[str(i)] = {
                                    "srcs": list(getattr(flow, "sin_bajar", []))[-3:], "voz": _llevo_voz(flow, escena)}
                                _guardar(ruta_estado, estado)
                                raise DetenerBloqueos(
                                    f"la escena {i + 1}{nombre} se generó en Flow pero la red del Android está muy "
                                    "lenta y no pude bajarla. No la vuelvo a generar (sería gastar créditos otra vez): "
                                    "la bajo en la próxima corrida y sigo con las demás escenas.")
                            except FalloAudio as e:
                                log.warning("Escena %d: %s", i + 1, e)
                                fallo_audio = True
                            except FalloGeneracion as e:
                                log.warning("Escena %d falló: %s", i + 1, e)
                                fallo_audio = False
                                foto_fallo = flow.captura(f"fallo_escena_{i + 1}")
                                if "bloque" in str(e).lower():
                                    bloqueos_total += 1
                                    escenas_bloqueadas.add(i)
                                    if bloqueos_total == 1:
                                        tg.avisar(f"flow-bot: Flow bloqueó la escena {i + 1}{nombre}. {e}", foto_fallo)
                                    # 25 dic: 13 "bloqueos" seguidos en las cuentas 2 y 3 y se acabaron sus
                                    # créditos. Si se repite en 2 escenas distintas, paro el día para no gastar.
                                    if len(escenas_bloqueadas) >= 2 and bloqueos_total >= 3:
                                        raise DetenerBloqueos(
                                            f"Flow bloqueó {bloqueos_total} intentos en las escenas "
                                            f"{', '.join(str(x + 1) for x in sorted(escenas_bloqueadas))}{nombre}. "
                                            f"Paro por hoy para no gastar créditos. Último aviso de Flow: "
                                            f"{getattr(flow, 'ultimo_bloqueo', '')[:200]}")
                                if refs and "bloque" in str(e).lower():
                                    bloqueos_refs += 1
                                    if bloqueos_refs >= 2 and fotos:   # Flow no acepta las fotos: sigo sin ellas
                                        fotos = {}
                                        tg.avisar("flow-bot: Flow rechazó 2 veces las fotos del elenco; sigo solo "
                                                  "con texto (las caras pueden variar).")
                        if str(i) not in estado["clips"] and tomas:   # la toma nueva no salió: la mejor anterior
                            _aceptar({})
                        sin_clip = str(i) not in estado["clips"]
                        if sin_clip and i not in estado["fallidas"]:
                            estado["fallidas"].append(i)
                            _guardar(ruta_estado, estado)
                        if paso < len(pendientes) - 1:
                            time.sleep(random.uniform(*pausa))
                    break   # esta cuenta alcanzó para todo lo que faltaba
                except ActividadInusual as e:
                    # parar TODAS las cuentas: siguen saliendo por la misma casa y lo empeorarían
                    log.warning("Cuenta %d en pausa %d h: %s", k, HORAS_PAUSA_GOOGLE, e)
                    _marca_pausa(base, k).write_text(str(time.time()))
                    tg.avisar(f"flow-bot: {e} (cuenta {k}). Paré todo y no uso esa cuenta por "
                              f"{HORAS_PAUSA_GOOGLE} h. No la uses tú tampoco en Flow mientras tanto. "
                              "Si se repite, conviene dejar solo 1 o 2 cuentas.", flow.captura("actividad_inusual"))
                    detenido = True
                    break
                except DetenerBloqueos as e:
                    log.warning("Paro la cuenta %d: %s", k, str(e)[:300])
                    tg.avisar(f"flow-bot: {e}", flow.captura("bloqueos"))
                    detenido = True
                    break
                except SinCreditos as e:
                    sin_creditos = True
                    _marca(base, k).write_text(f"{hoy}\n{_renovacion(str(e))}".strip())
                    log.warning("Se acabaron los créditos de hoy%s", nombre)
                    if siguiente:
                        tg.avisar(f"flow-bot: se acabaron los créditos de la cuenta {k}; sigo con la cuenta {siguiente}.")
                except ErrorFlow as e:
                    log.warning("Problema con Flow en la cuenta %d: %s", k, str(e)[:300])
                    tg.avisar(f"flow-bot: problema con Flow{nombre}: {e}", flow.captura("error"))
                    try:
                        tg.documento(flow.inventario(str(carpeta / "inventario_error.json")))
                    except Exception:  # noqa: BLE001
                        pass
                    if siguiente:   # esta cuenta falló, pero la escena puede salir en la siguiente
                        tg.avisar(f"flow-bot: sigo con la cuenta {siguiente} para terminar el episodio.")
                        continue
                    detenido = True
                    if not estado["clips"]:
                        return SALIDA_ERROR
                    break
                finally:
                    huellas |= flow.huellas
                    flow.cerrar()   # cierra la ventana; la sesión de Google queda guardada en su perfil
        finally:
            _al_salir_de_flow()   # recién ahora se apaga la salida por el Android

    orden = sorted(estado["clips"], key=int)
    clips = [(str(_clip(carpeta, estado["clips"][i])), ep["escenas"][int(i)]["dialogo"]) for i in orden
             if _clip(carpeta, estado["clips"][i]).exists()]
    etiqueta = f"novela de la cuenta {novela}: " if novela else ""
    if not clips and novela and (sin_creditos or detenido):
        log.info("Novela %s: sin clips nuevos (sin créditos o pausa); sigue en la próxima corrida", novela)
        return SALIDA_OK
    if not clips:
        tg.avisar(f"flow-bot: {etiqueta}hoy no salió ningún clip." + (" Se acabaron los créditos de Flow." if sin_creditos
                  else " Flow rechazó o no terminó las escenas."))
        return SALIDA_ERROR

    hechos = {i for i in estado["clips"] if _clip(carpeta, estado["clips"][i]).exists()}
    faltan_n = len(ep["escenas"]) - len(hechos) + len(_voz_a_rehacer(cfg, estado, ep, fotos, carpeta))
    dias_viejo = (dt.date.fromisoformat(hoy) - dt.date.fromisoformat(dia[:10])).days
    if (sin_creditos or detenido) and faltan_n and dias_viejo < dias_max:
        # sin el final no hay gancho: mejor terminarlo después que mandarlo cojo
        if novela:
            tg.avisar(f"flow-bot: {etiqueta}van {len(hechos)} de {len(ep['escenas'])} escenas de "
                      f"\"{ep.get('titulo', '')}\". Sigo cuando se renueven los créditos de esa cuenta.")
        elif sin_creditos:
            tg.avisar(f"flow-bot: se acabaron los créditos de Flow con {len(hechos)} de {len(ep['escenas'])} "
                      "escenas. Mañana termino las que faltan y te lo mando completo.\n"
                      "(Si pasa seguido, puede que Flow haya cambiado el costo por video: revisa costo_por_clip.)")
        else:
            tg.avisar(f"flow-bot: llevo {len(hechos)} de {len(ep['escenas'])} escenas. No mando el episodio cojo: "
                      "en la próxima corrida termino las que faltan y te lo mando completo.")
        return SALIDA_OK

    final = str(carpeta / f"{dia}_novela.mp4")
    if ep.get("total", 1) > 1 and not ep.get("final"):
        cierre = f"CONTINUARÁ... PARTE {ep.get('parte', 1) + 1}"
    else:
        cierre = "FIN"
    # si faltó la última escena, el cartel final igual va al cierre del video
    roles = [ep["escenas"][int(i)].get("rol", "") for i in orden
             if _clip(carpeta, estado["clips"][i]).exists()]
    if cfg["montaje"].get("subtitulos_reales", True) and cfg["montaje"].get("subtitulos", True):
        clips = _subtitulos_reales(cfg, clips)
    planes, notas = None, ""
    if cfg["montaje"].get("editor", "claude") == "claude" and cfg["montaje"].get("estilo", "viral") == "viral":
        from . import claude as claudemod
        from . import editor
        if claudemod.disponible():
            try:
                planes, notas = editor.planear(clips, roles, cfg, carpeta / "editor", cierre)
                log.info("Edición de Claude: %s", notas)
            except Exception as e:  # noqa: BLE001  (Claude es el editor, pero el episodio sale igual)
                log.warning("Claude no pudo editar: %s", e)
                tg.avisar(f"flow-bot: Claude no pudo editar hoy ({str(e)[:200]}). "
                          "Lo armé con la edición viral automática.")
        else:
            log.info("Sin token de Claude (ANTHROPIC_API_KEY): uso la edición viral automática")
    gancho = ep.get("gancho_pantalla", "")
    if ep.get("capitulo"):   # sello de novela: "Capítulo 7" arriba al empezar
        gancho = f"CAPÍTULO {ep['capitulo']} · {gancho}" if gancho else f"CAPÍTULO {ep['capitulo']}"
    montar(clips, final, cfg, gancho, cierre, roles, planes)
    faltaron = [str(i + 1) for i in range(len(ep["escenas"])) if str(i) not in hechos]
    nota = ""
    if faltaron:
        nota = f"\n\n(Faltaron las escenas {', '.join(faltaron)}" + (": se acabaron los créditos)" if sin_creditos else ")")
    montaje.ajustar_peso(final)   # que Telegram lo acepte aunque dure más de 1 min
    juntos = bool(novela and (cfg.get("novelas") or {}).get("enviar_juntos", True))
    estado["texto_final"] = texto_publicacion(ep) + nota
    estado["rotulo"] = _rotulo_novela(cfg, ep)
    estado["actores"] = sorted({p for e in ep["escenas"] for p in (e.get("personajes") or []) if isinstance(p, str)})
    if juntos:
        # los episodios de las novelas se mandan juntos cuando todas tienen el suyo listo (_entregar_juntos)
        estado["pendiente_entrega"] = time.time()
        tg.avisar(f"flow-bot: {estado['rotulo']}: episodio editado y listo, \"{ep.get('titulo', '')}\". "
                  "Lo mando junto con los de las otras novelas cuando estén listos.")
    else:
        if novela:
            tg.avisar(f"flow-bot: episodio terminado de la novela de la cuenta {novela} "
                      f"(temporada {cfg['guion'].get('temporada')}): \"{ep.get('titulo', '')}\"")
        tg.video(final, texto_publicacion(ep) + nota)
        if cfg["telegram"]["enviar_clips_sueltos"]:
            for ruta, texto in clips:
                tg.video(ruta, texto)

    estado["enviado"] = True
    estado["video_final"] = Path(final).name
    _guardar(ruta_estado, estado)
    entrada = {k: ep.get(k) for k in ("historia", "parte", "total", "titulo", "tropo", "resumen", "cliffhanger",
                                      "temporada", "tipo_gancho", "tipo_corte")}
    if str(len(ep["escenas"]) - 1) not in hechos and not ep.get("final"):
        # el cliffhanger planeado no salió en video: la próxima parte retoma lo último que sí se vio
        entrada["cliffhanger"] = clips[-1][1] or entrada["cliffhanger"]
    historial.append(entrada)
    _guardar(ruta_hist, historial[-200:])
    if dia != hoy:
        # los créditos de hoy se fueron en terminar el episodio anterior: el nuevo sale mañana completo
        (base / hoy).mkdir(parents=True, exist_ok=True)
        _guardar(base / hoy / "estado.json", {"enviado": True, "omitido": f"se terminó el episodio del {dia}",
                                              "clips": {}, "fallidas": []})
    try:   # el director mira el capítulo terminado y deja lecciones para los próximos
        from . import director
        r = director.revisar_episodio(cfg, str(final), ep, carpeta, dia)
        if r:
            tg.avisar(director.informe_telegram(r))
    except Exception as e:  # noqa: BLE001
        log.warning("Director: %s", e)
    # resumen del día (sin datos privados) para que la revisión diaria de Claude aprenda de él
    try:
        from . import tendencias
        from .montaje import info as info_video
        resumen = {"dia": dia, **entrada, "escenas_hechas": len(hechos), "escenas_planeadas": len(ep["escenas"]),
                   "fallidas": estado.get("fallidas", []), "editor": "claude" if planes else "automatico",
                   "notas_editor": notas, "duracion": round(info_video(final)["duracion"], 1),
                   "tendencias": tendencias.leer(cfg).get("fecha"), "dialogos": [c[1] for c in clips]}
        print("RESUMEN_DIA " + json.dumps(resumen, ensure_ascii=False), flush=True)
    except Exception as e:  # noqa: BLE001
        log.warning("No pude armar el resumen del día: %s", e)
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


def _explorar_panel_video(flow, tg, carpeta: Path) -> None:
    """Busca dónde están modelo / formato / cantidad SIN generar nada: escribe una palabra en
    la caja (no la envía) y abre los menús del panel. Al final borra lo escrito."""
    try:
        caja = flow.buscar("caja_prompt", espera=8)
        if caja:
            caja.click()
            flow.page.keyboard.insert_text("prueba")
            time.sleep(2)
            tg.avisar("explorar: panel con texto escrito (no se envió)", flow.captura("panel_escrito"))
            tg.documento(flow.inventario(str(carpeta / "inventario_panel_escrito.json")))
        destino = flow.page.get_by_role("button", name=_rx_sel(flow, "destino_proyecto"))
        if destino.count() and destino.first.is_visible():
            destino.first.click()
            time.sleep(1.5)
            tg.avisar("explorar: menú Destino del proyecto", flow.captura("menu_destino"))
            tg.documento(flow.inventario(str(carpeta / "inventario_menu_destino.json")))
            flow.page.keyboard.press("Escape")
        boton = flow.buscar("abrir_ajustes", espera=3)
        if boton:
            boton.click()
            time.sleep(1.5)
            tg.avisar("explorar: ajustes del panel", flow.captura("panel_ajustes"))
            tg.documento(flow.inventario(str(carpeta / "inventario_panel_ajustes.json")))
            flow.page.keyboard.press("Escape")
        if caja:
            caja.click()
            flow.page.keyboard.press("Control+A")
            flow.page.keyboard.press("Delete")
    except Exception as e:  # noqa: BLE001
        log.warning("explorar panel: %s", e)


def _explorar_editor(flow, tg, carpeta: Path) -> None:
    """Dentro del proyecto: escribe una idea SIN enviarla (a veces aparecen el modelo y el formato)
    y abre los menús del editor uno por uno. Nunca toca 'Iniciar generación'."""
    from .flow import _rx

    def foto(nombre: str, texto: str) -> None:
        tg.avisar(f"explorar: {texto}", flow.captura(nombre))
        tg.documento(flow.inventario(str(carpeta / f"inventario_{nombre}.json")))

    caja = flow.buscar("caja_prompt", espera=10)
    try:
        if caja:
            caja.click()
            flow.page.keyboard.insert_text("Una mujer dramática en una cocina, estilo telenovela")
            time.sleep(3)
            foto("proyecto_escrito", "proyecto con idea escrita (NO se envió)")
    except Exception as e:  # noqa: BLE001
        log.warning("explorar escribir: %s", e)
    try:  # si ya hay un botón de modelo (p. ej. "Veo 3.1 - Fast"), abrirlo
        boton = flow.buscar("abrir_ajustes", espera=3)
        if boton:
            boton.click()
            time.sleep(1.5)
            foto("ajustes", "ajustes del modelo abiertos")
            flow.page.keyboard.press("Escape")
            time.sleep(1)
    except Exception as e:  # noqa: BLE001
        log.warning("explorar ajustes: %s", e)
    for spec in flow.sel.get("explorar_proyecto", []):
        try:
            loc = flow.page.get_by_role("button", name=_rx(spec["name"]))
            if not (loc.count() and loc.first.is_visible()):
                tg.avisar(f"explorar: no vi el botón {spec['nombre']}")
                continue
            loc.first.click()
            time.sleep(2)
            foto(spec["nombre"], f"menú {spec['nombre']}")
            if spec["nombre"] == "config_agentes":
                _explorar_memoria(flow, tg, foto)
                _explorar_video_predeterminado(flow, tg, foto)
            if spec["nombre"] == "ingredientes":
                _explorar_ingredientes(flow, tg, foto)
            flow.page.keyboard.press("Escape")
            time.sleep(1)
        except Exception as e:  # noqa: BLE001
            log.warning("explorar %s: %s", spec["nombre"], e)
    _explorar_adjuntar(flow, tg, foto)
    _explorar_crear_personaje(flow, tg, foto)
    try:
        if caja:
            caja.click()
            flow.page.keyboard.press("Control+A")
            flow.page.keyboard.press("Delete")
    except Exception:  # noqa: BLE001
        pass


def _explorar_memoria(flow, tg, foto) -> None:
    """Configuración de agentes → Memoria → 'Agregar nueva': solo abre el formulario y lo fotografía."""
    from .flow import _rx
    try:
        b = flow.page.get_by_role("button", name=_rx(r"(?i)agregar nueva|add new"))
        if b.count() and b.first.is_visible():
            b.first.click()
            time.sleep(2)
            foto("memoria_nueva", "formulario de Memoria del agente (no se guardó nada)")
            flow.page.keyboard.press("Escape")
            time.sleep(1)
        else:
            tg.avisar("explorar: no vi 'Agregar nueva' en la Memoria del agente")
    except Exception as e:  # noqa: BLE001
        log.warning("explorar memoria: %s", e)


def _explorar_adjuntar(flow, tg, foto) -> None:
    """Prueba el '+' de la caja del agente: ¿dónde está?, ¿qué menú abre?, ¿entra una foto? (no envía nada)."""
    import tempfile
    try:
        for _ in range(3):   # cierra ajustes, memoria y menús: queda solo la caja
            flow.page.keyboard.press("Escape")
            time.sleep(0.6)
        flow._cerrar_dialogos()
        boton = flow._boton_adjuntar()
        if not boton:   # en Flow real, recargar el proyecto deja la caja limpia (sin ajustes ni memoria)
            flow.page.reload(wait_until="domcontentloaded")
            time.sleep(6)
            flow.buscar("caja_prompt", espera=30)
            boton = flow._boton_adjuntar()
        if not boton:
            tg.avisar("explorar: NO encontré el + para adjuntar en la caja del agente")
            foto("adjuntar_no_hay", "caja del agente sin + para adjuntar")
            return
        info = boton.evaluate("b => (b.getAttribute('aria-label') || '') + ' | ' + (b.innerText || '').trim()")
        boton.click()
        time.sleep(1.5)
        foto("adjuntar_menu", f"menú del + de la caja ({info})")
        flow._cerrar_dialogos()
        time.sleep(1)
        prueba = Path(tempfile.mkdtemp()) / "prueba_referencia.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=600x800", "-frames:v", "1",
                        str(prueba)], check=True, timeout=30)
        puestas = flow.adjuntar([{"ruta": str(prueba), "es": "prueba"}])
        time.sleep(3)
        foto("adjuntar_prueba", f"foto de prueba adjuntada: {'SÍ' if puestas else 'NO'} (no se envía)")
        if not puestas:   # captura de lo que quedó en pantalla para ver en qué paso se trabó
            flow.page.locator("body").press("Escape")
        voz = flow.adjuntar_voz("Charon")   # voz fija de Flow (tampoco se envía)
        time.sleep(2)
        foto("adjuntar_voz", f"voz Charon agregada: {'SÍ' if voz else 'NO'} (no se envía)")
        flow.page.reload(wait_until="domcontentloaded")   # descarta la foto sin enviar nada
        time.sleep(5)
    except Exception as e:  # noqa: BLE001
        log.warning("explorar adjuntar: %s", e)
        tg.avisar(f"explorar: falló la prueba de adjuntar ({str(e)[:120]})")


def _explorar_crear_personaje(flow, tg, foto) -> None:
    """Menú '+' de arriba → 'Crear un personaje' y 'Nueva escena': abre los formularios sin guardar."""
    from .flow import _rx
    for opcion, nombre in (("crear un personaje|create a character", "crear_personaje"),
                           ("nueva escena|new scene", "nueva_escena")):
        try:
            mas = flow.page.get_by_role("button", name=_rx(r"(?i)agregar men[uú] de contenido|add media menu"))
            if not mas.count():
                tg.avisar("explorar: no vi el menú + de arriba")
                return
            mas.first.click()
            time.sleep(1.5)
            item = flow.page.get_by_role("menuitem", name=_rx(f"(?i){opcion}"))
            if not item.count():
                item = flow.page.get_by_text(_rx(f"(?i){opcion}"))
            if not item.count():
                tg.avisar(f"explorar: no vi la opción {nombre}")
                flow.page.keyboard.press("Escape")
                continue
            item.first.click()
            time.sleep(3)
            foto(nombre, f"formulario {nombre.replace('_', ' ')} (no se guardó nada)")
            for _ in range(2):
                flow.page.keyboard.press("Escape")
                time.sleep(1)
        except Exception as e:  # noqa: BLE001
            log.warning("explorar %s: %s", nombre, e)


def _explorar_ingredientes(flow, tg, foto) -> None:
    """Pestañas Personajes, Voces, Avatares y Estilo del panel de ingredientes, y el formulario para crear
    un personaje (solo se abre y se fotografía: nunca se guarda ni se genera nada)."""
    from .flow import _rx
    abrir = flow.page.get_by_role("button", name=_rx("(?i)agregar ingredientes|add ingredients"))
    nombres = {"Personajes": "personajes|characters", "Voces": "voces|voices", "Avatares": "avatares|avatars",
               "Estilo": "estilo|style"}
    for pestana in ("Personajes", "Voces", "Avatares", "Estilo"):
        try:
            tab = flow.page.get_by_role("tab", name=_rx(f"(?i){nombres[pestana]}"))
            if not tab.count() and abrir.count():   # un Escape pudo cerrar el panel: se vuelve a abrir
                abrir.first.click()
                time.sleep(2)
            if not tab.count():
                tg.avisar(f"explorar: no vi la pestaña {pestana}")
                continue
            tab.first.click()
            time.sleep(2)
            nombre = "ingred_" + pestana.lower()
            foto(nombre, f"ingredientes → {pestana}")
            # (ya no se toca ningún botón "crear": en Flow en inglés uno coincidía con una sugerencia del agente
            # y le mandaba un mensaje; explorar solo mira)
        except Exception as e:  # noqa: BLE001
            log.warning("explorar ingredientes %s: %s", pestana, e)


def _explorar_video_predeterminado(flow, tg, foto) -> None:
    """Abre 'Configuración predeterminada del video' y cada desplegable de adentro (sin generar)."""
    from .flow import _rx
    try:
        tg.avisar(f"explorar: ajustes de video actuales -> {flow.resumen_video() or '(no lo vi)'}")
        boton = flow.page.get_by_role("button", name=_rx(flow.sel["video_predeterminado"]))
        if not boton.count():
            return
        boton.first.click()
        time.sleep(2)
        foto("video_predeterminado", "configuración predeterminada del video")
        menus = flow.page.locator("mat-select, [role=combobox], button[aria-haspopup]")
        for i in range(min(menus.count(), 4)):
            el = menus.nth(i)
            if not el.is_visible():
                continue
            el.click()
            time.sleep(1.5)
            foto(f"video_menu_{i + 1}", f"desplegable {i + 1} de los ajustes de video")
            flow.page.keyboard.press("Escape")
            time.sleep(1)
        flow.elegir(flow.sel["atras"], espera=2)
    except Exception as e:  # noqa: BLE001
        log.warning("explorar video predeterminado: %s", e)


def _rx_sel(flow, clave: str):
    from .flow import _rx
    return _rx(flow.sel.get(clave, "(?!)"))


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
        flow.cerrar_bienvenida()
        tg.avisar("explorar: inicio de Flow", flow.captura("inicio"))
        tg.documento(flow.inventario(str(carpeta / "inventario_inicio.json")))
        # pantallas extra de la página de inicio nueva (Crear video, Proyectos)
        vistos = set()
        for spec in flow.sel.get("explorar_extra", []):
            nombre = spec["nombre"].replace("_texto", "")
            if nombre in vistos:
                continue
            try:
                loc = flow._locator({k: v for k, v in spec.items() if k != "nombre"})
                if loc.count() and loc.first.is_visible():
                    loc.first.click()
                    time.sleep(3)
                    flow.cerrar_bienvenida()
                    vistos.add(nombre)
                    tg.avisar(f"explorar: {nombre}", flow.captura(nombre))
                    tg.documento(flow.inventario(str(carpeta / f"inventario_{nombre}.json")))
                    if nombre == "crear_video":
                        _explorar_panel_video(flow, tg, carpeta)
                    flow.page.goto(flow.cfg["flow"]["url"], wait_until="domcontentloaded")
                    time.sleep(4)
                    flow.cerrar_bienvenida()
            except Exception as e:  # noqa: BLE001
                log.warning("explorar %s: %s", nombre, e)
        try:
            flow.nuevo_proyecto()
            tg.avisar("explorar: proyecto nuevo", flow.captura("proyecto"))
            tg.documento(flow.inventario(str(carpeta / "inventario_proyecto.json")))
            _explorar_editor(flow, tg, carpeta)
        except Exception as e:  # noqa: BLE001
            tg.avisar(f"explorar: {e}", flow.captura("error"))
    print(f"Reporte enviado a Telegram. Archivos en {carpeta}")
    return SALIDA_OK


def _personajes_en_flow(cfg: dict, flow, tg) -> dict[str, str]:
    """Guarda en el proyecto de Flow a todo el elenco de la novela. A quien no tiene foto, Flow le genera la
    imagen (0 créditos) y el bot se la queda como foto fija. Devuelve {nombre: foto}."""
    g = cfg["guion"]
    listas, fallos = {}, 0
    for n in g["personajes"]:
        f = elenco.foto(cfg, n)
        destino = elenco.carpeta(cfg) / f"{elenco._slug(n)}.png"
        ok = flow.crear_personaje(n, str(f or ""), (g.get("voces_flow") or {}).get(n, ""), g["personajes"][n].strip(),
                                  descripcion="" if f else elenco._pedido(cfg, n), guardar_en="" if f else str(destino))
        nueva = elenco.foto(cfg, n)
        if nueva:
            listas[n] = str(nueva)
        if ok and nueva and not f:
            tg.avisar(f"flow-bot: personaje guardado en Flow (cuenta {cfg.get('_novela')}): {n}", str(nueva))
        fallos = 0 if ok else fallos + 1
        if fallos >= 2:
            log.warning("Flow no está creando personajes: sigo con lo que hay")
            tg.avisar("flow-bot: Flow no me dejó crear los personajes; así se veía:",
                      flow.captura("personajes_fallo"))
            break
    cfg["_en_flow"] = sorted(getattr(flow, "personajes_creados", set()))
    log.info("Elenco en Flow: con foto %s de %d", ", ".join(listas) or "ninguno", len(g["personajes"]))
    return listas


def crear_personajes(cfg: dict) -> int:
    """Acción "personajes": deja guardado en Flow el elenco nuevo (perritos) de la cuenta elegida, aunque todavía
    esté terminando su episodio con actores. No genera videos ni gasta créditos."""
    from .flow import SESION_ABIERTA, SESION_CERRADA, Flow
    tg = _telegram(cfg)
    k = int(cfg.get("_cuenta") or 1)
    c = copy.deepcopy(cfg)
    for m in ((c.get("novelas") or {}).get("mundos") or {}).values():
        m["cuentas"] = {a: "ya" for a in m.get("cuentas") or {}}
    c = cfgmod.con_cuenta(cfgmod.con_novela(c, k), k)
    if not c.get("_mundo"):
        tg.avisar(f"flow-bot: la cuenta {k} no tiene un elenco nuevo que guardar.")
        return SALIDA_OK
    base = Path(c["carpetas"]["salida"])
    base.mkdir(parents=True, exist_ok=True)
    flow = Flow(c, str(base / "capturas"), os.environ.get("FLOWBOT_SELECTORES"))
    try:
        flow.abrir()
        sesion = flow.estado_sesion()
        for _ in range(2):   # con el Android lento la página puede tardar más de la cuenta
            if sesion in (SESION_ABIERTA, SESION_CERRADA):
                break
            log.info("Flow no cargó bien (%s); recargo", sesion)
            flow.page.reload(wait_until="domcontentloaded")
            time.sleep(10)
            sesion = flow.estado_sesion()
        if sesion != SESION_ABIERTA:
            log.warning("Personajes cuenta %d: sesión %s; no hice nada", k, sesion)
            tg.avisar(f"flow-bot: no pude entrar a Flow con la cuenta {k} (" + (
                f"la sesión de Google está cerrada: corre la acción login con cuenta {k}" if sesion == SESION_CERRADA
                else "la página no cargó, puede ser el internet del Android") + ").", flow.captura("sin_sesion"))
            return SALIDA_SESION if sesion == SESION_CERRADA else SALIDA_ERROR
        ruta = base / f"proyecto_flow-{c['_mundo']}.txt"
        if not (ruta.exists() and flow.abrir_proyecto(ruta.read_text().strip())):
            flow.nuevo_proyecto()
            if flow.url_proyecto():
                ruta.write_text(flow.url_proyecto())
        listas = _personajes_en_flow(c, flow, tg)
        guardados = getattr(flow, "personajes_creados", set())
        faltan = [n for n in c["guion"]["personajes"] if n not in guardados]
        tg.avisar(f"flow-bot: cuenta {k}: personajes guardados en Flow: {', '.join(sorted(guardados)) or 'ninguno'}."
                  + (f" Faltan: {', '.join(faltan)}." if faltan else ""), flow.captura("personajes_final"))
        log.info("Personajes cuenta %d: fotos %s; faltan %s", k, list(listas), faltan or "-")
        return SALIDA_OK
    finally:
        flow.cerrar()


def explorar_personajes(cfg: dict) -> int:
    """Recorre la sección Personajes de Flow (sin enviar nada al agente): crea un personaje subiendo la foto
    guardada del elenco (Subir → nombre → voz → Listo), mira cómo se menciona con @ en la caja y prueba si
    generar la imagen de un personaje con Nano Banana pide créditos. Captura + inventario en cada paso."""
    from .flow import Flow, PWError, _rx
    from . import elenco as elenco_mod

    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "diagnostico"
    voces = cfg["guion"].get("voces_flow") or {}
    con_foto = [n for n in cfg["guion"]["personajes"] if elenco_mod.foto(cfg, n)]
    nombre_p = con_foto[0] if con_foto else "Valeria"
    foto_p = elenco_mod.foto(cfg, nombre_p)

    with Flow(cfg, str(carpeta)) as flow:
        def paso(n: str, texto: str) -> None:
            tg.avisar(f"personajes: {texto}", flow.captura(f"pj_{n}"))
            try:
                tg.documento(flow.inventario(str(carpeta / f"inventario_pj_{n}.json")))
            except Exception:  # noqa: BLE001
                pass

        def boton(rx: str):
            loc = flow.page.get_by_role("button", name=_rx(rx))
            for k in range(min(loc.count(), 6)):
                try:
                    if loc.nth(k).is_visible():
                        return loc.nth(k)
                except PWError:
                    continue
            return None

        def clic(rx: str, espera: float = 2.5) -> bool:
            b = boton(rx)
            if not b:
                return False
            b.click()
            time.sleep(espera)
            return True

        def abrir_formulario() -> bool:
            clic(r"(?i)^\W*(accessibility_new)?\s*(personajes|characters)$")
            return clic(r"(?i)personaje nuevo|new character")

        if not flow.sesion_activa():
            tg.avisar("personajes: no hay sesión iniciada", flow.captura("sin_sesion"))
            return SALIDA_SESION
        flow.cerrar_bienvenida()
        flow.nuevo_proyecto()
        time.sleep(3)
        # 0) prueba del método real del bot: crear el personaje y adjuntarlo a la caja (sin enviar)
        if foto_p:
            ok = flow.crear_personaje(nombre_p, str(foto_p), voces.get(nombre_p, "Alnilam"),
                                      cfg["guion"]["personajes"].get(nombre_p, "").strip())
            paso("0a_creado", f"crear_personaje({nombre_p}) -> {ok}")
            puesto = flow.adjuntar_personaje(nombre_p) if ok else False
            paso("0b_adjuntado", f"adjuntar_personaje({nombre_p}) -> {puesto} (NO se envía)")
            try:
                clic(r"(?i)^\W*(accessibility_new)?\s*(personajes|characters)$")
                b = flow.page.get_by_text(re.compile(rf"\b{re.escape(nombre_p)}\b"))
                if b.count():
                    b.last.click()
                    time.sleep(3)
                    paso("0c_ficha", f"ficha guardada de {nombre_p} (voz, info)")
                    clic(r"(?i)^(atr[aá]s|back)$")
            except Exception as e:  # noqa: BLE001
                log.warning("personajes ficha: %s", e)
            flow.page.reload(wait_until="domcontentloaded")   # descarta lo adjuntado sin enviar
            time.sleep(5)
        # A) personaje con la foto del elenco
        if not abrir_formulario():
            paso("a0_sin_formulario", "no pude abrir 'Personaje nuevo'")
            return SALIDA_OK
        if foto_p:
            try:
                with flow.page.expect_file_chooser(timeout=10000) as fc:
                    clic(r"(?i)^\W*(upload)?\s*(subir|upload)$", espera=0.5)
                fc.value.set_files(str(foto_p))
                time.sleep(4)
                derechos = flow._dialogo(r"rights to use|derechos (de uso|para usar)|derechos")
                if derechos and cfg.get("elenco", {}).get("aceptar_derechos"):
                    derechos.get_by_role("button", name=_rx(r"(?i)^(i agree|acepto|aceptar|de acuerdo|estoy de acuerdo)$")).first.click()
                time.sleep(10)
            except Exception as e:  # noqa: BLE001
                log.warning("personajes subir: %s", e)
        paso("a1_subida", f"subí la foto de {nombre_p}: {'sí' if foto_p else 'no había foto'}")
        # nombre: el primer campo de texto que no sea la descripción
        try:
            campos = flow.page.locator("input[type=text], input:not([type]), textarea, [role=textbox]")
            for k in range(campos.count()):
                c = campos.nth(k)
                etiqueta = (c.get_attribute("aria-label") or "") + (c.get_attribute("placeholder") or "")
                if c.is_visible() and re.search(r"(?i)nombre|name", etiqueta):
                    c.fill(nombre_p)
                    time.sleep(1)
                    break
        except PWError as e:
            log.warning("personajes nombre: %s", e)
        paso("a2_nombre", f"nombre {nombre_p}")
        if clic(r"(?i)seleccionar (una )?voz|select a voice|elegir voz|choose voice|^\W*(voice_selection)?\s*voz$"):
            paso("a3_voces", "lista de voces")
            v = voces.get(nombre_p, "Alnilam")
            clic(rf"(?i)\b{v}\b")
            paso("a4_voz", f"voz {v} elegida")
            clic(r"(?i)agregar al personaje|add to character")
        paso("a5_antes_listo", "antes de Listo")
        clic(r"(?i)^\s*(listo|done)\s*$", espera=4)
        paso("a6_lista", "sección Personajes después de Listo")
        # B) @ en la caja del agente (se escribe y se borra: nunca se envía)
        try:
            box = flow.buscar("caja_prompt", espera=15)
            if box:
                box.click()
                flow.page.keyboard.type("@" + nombre_p[:3], delay=150)
                time.sleep(3)
                paso("b1_arroba", f"escribí @{nombre_p[:3]} en la caja (NO se envió)")
                flow.page.keyboard.press("Escape")
                box.click()
                flow.page.keyboard.press("Control+A")
                flow.page.keyboard.press("Delete")
        except Exception as e:  # noqa: BLE001
            log.warning("personajes @: %s", e)
        # C) ¿generar la imagen del personaje cuesta créditos? (la cuenta de prueba está en 0)
        try:
            if abrir_formulario():
                caja = flow.page.get_by_role("textbox", name=_rx(r"(?i)describe tu personaje|describe your character"))
                if caja.count():
                    caja.first.click()
                    flow.page.keyboard.insert_text("a distinguished man about 62 years old, grey hair and grey mustache, "
                                                   "a grey three-piece suit")
                    time.sleep(1)
                    flow.page.keyboard.press("Enter")   # Enter dentro de la caja del formulario (no la del agente)
                    time.sleep(35)
                    paso("c1_generar", "pedí generar la imagen del personaje con Nano Banana (cuenta en 0 créditos)")
                clic(r"(?i)^(atr[aá]s|back)$", espera=2)
        except Exception as e:  # noqa: BLE001
            log.warning("personajes generar: %s", e)
    print(f"Reporte enviado a Telegram. Archivos en {carpeta}")
    return SALIDA_OK

def explorar_omni(cfg: dict) -> int:
    """Ajustes de video con Omni 1.2 Flash: qué opciones trae (resolución, duración, formato) y cómo se
    resume. Solo abre menús y elige opciones dentro de los ajustes: nunca escribe ni envía al agente."""
    from .flow import Flow, PWError, _rx

    tg = _telegram(cfg)
    carpeta = Path(cfg["carpetas"]["salida"]) / "diagnostico"
    with Flow(cfg, str(carpeta)) as flow:
        def paso(n: str, texto: str) -> None:
            tg.avisar(f"omni: {texto}", flow.captura(f"om_{n}"))
            try:
                tg.documento(flow.inventario(str(carpeta / f"inventario_om_{n}.json")))
            except Exception:  # noqa: BLE001
                pass

        if not flow.sesion_activa():
            tg.avisar("omni: no hay sesión iniciada", flow.captura("sin_sesion"))
            return SALIDA_SESION
        flow.cerrar_bienvenida()
        flow.nuevo_proyecto()
        time.sleep(4)
        try:
            b = flow.page.get_by_role("button", name=_rx(flow.sel["config_agentes"]))
            b.first.click()
            time.sleep(2)
            tg.avisar(f"omni: resumen antes -> {flow.resumen_video() or '(no lo vi)'}")
            v = flow.page.get_by_role("button", name=_rx(flow.sel["video_predeterminado"]))
            v.first.click()
            time.sleep(2)
            paso("1_ajustes", "ajustes de video (como estaban)")
            menus = flow.page.locator("mat-select, [role=combobox], button[aria-haspopup]")
            for i in range(min(menus.count(), 6)):
                el = menus.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    txt = (el.inner_text(timeout=2000) or "").strip().replace("\n", " ")
                    el.click()
                    time.sleep(1.5)
                    paso(f"2_menu{i + 1}", f"desplegable {i + 1} ({txt[:60]})")
                    if re.search(r"(?i)veo|omni|modelo|model", txt):
                        flow.elegir_ajuste(r"(?i)omni\s*1\.2\s*flash")
                        time.sleep(2)
                        paso(f"3_omni{i + 1}", "elegí Omni 1.2 Flash")
                    else:
                        flow.page.keyboard.press("Escape")
                    time.sleep(1)
                except PWError as e:
                    log.warning("omni menú %d: %s", i, e)
            paso("4_con_omni", "ajustes con Omni elegido")
            menus = flow.page.locator("mat-select, [role=combobox], button[aria-haspopup]")
            for i in range(min(menus.count(), 6)):
                el = menus.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    txt = (el.inner_text(timeout=2000) or "").strip().replace("\n", " ")
                    el.click()
                    time.sleep(1.5)
                    paso(f"5_omnimenu{i + 1}", f"con Omni, desplegable {i + 1} ({txt[:60]})")
                    flow.page.keyboard.press("Escape")
                    time.sleep(1)
                except PWError as e:
                    log.warning("omni menú2 %d: %s", i, e)
            flow.elegir(flow.sel["atras"], espera=2)
            time.sleep(1)
            tg.avisar(f"omni: resumen después -> {flow.resumen_video() or '(no lo vi)'}")
            paso("6_resumen", "resumen de ajustes")
        except Exception as e:  # noqa: BLE001
            tg.avisar(f"omni: {e}", flow.captura("om_error"))
    return SALIDA_OK


def principal(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flowbot", description="Telenovelas cortas con créditos gratis de Flow")
    ap.add_argument("comando", choices=["correr", "probar", "sesion", "explorar", "explorar_personajes", "explorar_omni", "personajes"])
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
    if a.comando == "personajes":
        return crear_personajes(cfg)
    if a.comando == "explorar_personajes":
        return explorar_personajes(cfg)
    if a.comando == "explorar_omni":
        return explorar_omni(cfg)
    with Candado(Path(cfg["carpetas"]["salida"]) / ".candado"):
        try:
            return correr(cfg, a.fecha)
        except Exception as e:  # noqa: BLE001
            log.exception("Error inesperado")
            _telegram(cfg).avisar(f"flow-bot: error inesperado: {e}\n\n{traceback.format_exc()[-1500:]}")
            return SALIDA_ERROR
