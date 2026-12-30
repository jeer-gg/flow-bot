"""Supervisor de estudio: Claude mira cada clip apenas sale de Flow, como un director en el monitor.

Por cada clip saca 3 cuadros (inicio, medio, final) y Claude los compara con lo que pedía el guion,
con el clip anterior (continuidad) y con la ficha de cada personaje. Devuelve:
- "ok": sigue.
- "rehacer": algo grave (gente que no va, niños, texto/logos/subtítulos en pantalla, caras deformes,
  la escena no tiene nada que ver con el guion). Se vuelve a generar UNA vez con la corrección, si
  queda presupuesto (calidad.max_rehacer por episodio: cada rehacer gasta créditos).
- "nota_continuidad": lo que se ve y las escenas siguientes tienen que respetar (ropa, posiciones,
  objetos en la mano). Se agrega al prompt de las escenas que faltan: así el guion se ajusta a lo
  que de verdad salió.
Si Claude no está o falla, el clip se acepta (nunca frena la corrida).
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from .guion import _mundo

log = logging.getLogger("flowbot.supervisor")

# Si Claude o Gemini fallan 2 veces seguidas en esta corrida, se dejan de usar (que nunca frenen el video)
_FALLOS = {"claude": 0, "gemini": 0}
MAX_FALLOS = 2

SISTEMA = """Eres el supervisor de un estudio de telenovelas verticales hechas con IA (Veo). Revisas cada
clip de 8 s apenas sale, como un director frente al monitor, y decides si pasa o se rehace.
Lee las imágenes que te indican (un cuadro por segundo del clip y, si hay, el último cuadro del clip
anterior) y el reporte de Gemini, que vio el clip completo CON audio.
Rehacer gasta créditos: pide "rehacer" SOLO si hay algo grave:
- aparece gente que no debería (extras, más personas de las pedidas) o un niño/adolescente;
- texto legible, subtítulos, logos o marcas de agua dentro del video;
- caras o manos deformes muy visibles, o personajes que no se parecen en nada a su ficha
  (otro género, otra edad, ropa completamente distinta);
- la escena no tiene nada que ver con lo que pedía el guion, o salta de lugar sin razón;
- el diálogo lo dice el personaje equivocado, no se oye, o falta la línea clave del guion.
La estrellita o destello blanco de la esquina inferior derecha es la marca del generador (Omni) y sale en TODOS
los clips: nunca es motivo para rehacer ni un problema. Tampoco lo es que un gesto o una acción pequeña salga
distinta si la escena se entiende.
Detalles menores (luz un poco distinta, un gesto diferente) NO se rehacen: anótalos para continuidad.
Responde SOLO con JSON:
{"veredicto": "ok" | "rehacer",
 "problemas": ["en español, corto"],
 "correccion": "in English: one or two sentences to add to the prompt to fix it (if rehacer)",
 "nota_continuidad": "in English: what the next clips must keep (who stands where, outfits as they
   really came out, objects in hands, mood), max 40 words",
 "caras": {"Nombre": {"segundo": 0-7, "lado": "left" | "center" | "right", "altura": 0.0-1.0}},
 "calidad": 1-10}
En "caras" pon, para cada personaje que se ve bien y COINCIDE con su ficha, el segundo de la hoja donde
mejor se le ve la cara de frente, con gesto neutro y SIN manos en la cara o el pecho, de qué lado del cuadro
está y a qué altura está el centro de su cara (0 = arriba del cuadro, 1 = abajo). Se usará como foto de
referencia para los próximos clips; si no coincide con la ficha o solo se ve de cerca la boca o el cuello,
no lo pongas."""


def _cuadros(clip: str, carpeta: Path, nombre: str) -> list[str]:
    """Hoja con un cuadro por segundo (8 cuadros en 4x2) + el primero y el último sueltos y grandes."""
    salida = []
    hoja = carpeta / f"{nombre}_hoja.jpg"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf",
                        "fps=1,scale=300:-2,tile=4x2:padding=4", "-frames:v", "1", "-q:v", "3", str(hoja)],
                       check=True, timeout=90)
        if hoja.exists() and hoja.stat().st_size > 2000:
            salida.append(str(hoja))
    except Exception:  # noqa: BLE001
        pass
    for k, t in (("ini", "0.5"), ("fin", "7.6")):
        destino = carpeta / f"{nombre}_{k}.jpg"
        try:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", t, "-i", clip, "-frames:v", "1",
                            "-vf", "scale=540:-2", "-q:v", "3", str(destino)], check=True, timeout=60)
            if destino.exists() and destino.stat().st_size > 2000:
                salida.append(str(destino))
        except Exception:  # noqa: BLE001
            continue
    return salida


PIDE_VER = """Mira este clip completo de una telenovela vertical (video con su audio) como supervisor de estudio.
Lo que debía pasar:
{pedido}
Responde SOLO con JSON:
{{"lo_que_pasa": "en español, qué se ve y se oye segundo a segundo, corto",
  "dialogo_oido": "lo que se dice exactamente",
  "labios_sincronizados": true,
  "voces_coherentes": true,
  "personas_en_cuadro": 2,
  "problemas": ["en español: texto/subtítulos/logos en pantalla, extras, niños, deformidades, saltos raros,
                 audio que no corresponde, voz de otro personaje, música"]}}"""


def ver_video(cfg: dict, clip: str, pedido: str) -> dict:
    """Gemini mira el clip COMPLETO con audio (Claude no puede ver video, solo imágenes)."""
    import base64
    import os
    from .guion import pedir_json
    if _FALLOS["gemini"] >= MAX_FALLOS:
        return {}
    # copia liviana (360p): sale a internet por los datos del Android, mejor que pese ~0,5 MB y no 5 MB
    liviano = Path(clip).with_name(Path(clip).stem + "_360.mp4")
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf", "scale=-2:360", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "32", "-c:a", "aac", "-b:a", "48k", str(liviano)],
                       check=True, timeout=120)
        datos = liviano.read_bytes()
    except Exception:  # noqa: BLE001
        datos = Path(clip).read_bytes()
    finally:
        liviano.unlink(missing_ok=True)
    if len(datos) > 18_000_000:
        return {}
    def procesar(d):
        if not isinstance(d, dict) or "lo_que_pasa" not in d:
            raise ValueError("sin análisis")
        return d
    try:
        d, _ = pedir_json(cfg, PIDE_VER.format(pedido=pedido[:4500]), os.environ.get("FLOWBOT_GEMINI_API"), procesar,
                          temperatura=0.0, respaldo_claude=False,
                          partes=[{"inline_data": {"mime_type": "video/mp4",
                                                   "data": base64.b64encode(datos).decode()}}])
        _FALLOS["gemini"] = 0
        return d
    except Exception as e:  # noqa: BLE001
        _FALLOS["gemini"] += 1
        log.info("Gemini no pudo ver el clip: %s", str(e)[:150])
        return {}


def revisar(cfg: dict, clip: str, escena: dict, prompt: str, n: int, total: int, carpeta: Path,
            clip_anterior: str | None = None, toma: int = 1) -> dict:
    """Revisión de un clip. Nunca lanza: si algo falla devuelve ok."""
    from . import claude
    from .guion import _claude_listo
    if (not cfg.get("calidad", {}).get("supervisar", True) or _FALLOS["claude"] >= MAX_FALLOS
            or not _claude_listo()):
        return {"veredicto": "ok", "problemas": [], "nota_continuidad": ""}
    tmp = carpeta / "revision"
    tmp.mkdir(parents=True, exist_ok=True)
    cuadros = _cuadros(clip, tmp, f"escena_{n:02d}" + (f"_t{toma}" if toma > 1 else ""))
    if not cuadros:
        return {"veredicto": "ok", "problemas": [], "nota_continuidad": ""}
    previo = _cuadros(clip_anterior, tmp, f"previo_{n:02d}")[-1:] if clip_anterior else []
    visto = ver_video(cfg, clip, _mundo(cfg["guion"]) + prompt[:2000] if cfg["guion"].get("reglas_mundo") else prompt) if cfg.get("calidad", {}).get("ver_video", True) else {}
    g = cfg["guion"]
    fichas = "\n".join(f"- {p}: {g['personajes'][p].strip()}" for p in escena["personajes"])
    lineas = "\n".join(f"- {l['habla']}: \"{l['linea']}\"" for l in escena.get("dialogos") or [])
    pedido = f"""{_mundo(g)}Escena {n} de {total}. Personajes que deben salir (y nadie más):
{fichas}
Lugar: {escena.get('lugar') or '(sin descripción)'}
Diálogo:
{lineas or '(sin diálogo)'}
Lo que se le pidió a Veo:
{prompt[:3000]}

Imágenes del clip: hoja con un cuadro por segundo (0 a 7 s, de izquierda a derecha y de arriba abajo),
y el primer y último cuadro en grande: {', '.join(cuadros)}
{('Gemini vio el clip COMPLETO con su audio y reporta: ' + json.dumps(visto, ensure_ascii=False)[:1800]) if visto else ''}
{('Último cuadro del clip ANTERIOR (para revisar continuidad): ' + previo[0]) if previo else ''}
Lee esas imágenes, cruza con lo que oyó Gemini (labios, voces, diálogo) y da tu veredicto."""
    try:
        resp = claude.preguntar(SISTEMA, pedido, tmp, cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5"),
                                espera=360)
        r = claude.extraer_json(resp) if isinstance(resp, str) else resp
        r = {"veredicto": "rehacer" if str(r.get("veredicto", "")).lower().startswith("rehac") else "ok",
             "problemas": [str(x)[:140] for x in (r.get("problemas") or [])][:5],
             "correccion": str(r.get("correccion") or "")[:300],
             "nota_continuidad": str(r.get("nota_continuidad") or "")[:300],
             "caras": {str(k): v for k, v in (r.get("caras") or {}).items()
                       if isinstance(v, dict)} if isinstance(r.get("caras"), dict) else {},
             "calidad": r.get("calidad")}
        if not r["nota_continuidad"] and visto.get("lo_que_pasa"):   # al menos lo que Gemini vio que pasó
            r["nota_continuidad"] = str(visto["lo_que_pasa"])[:300]
        log.info("Supervisor escena %d: %s %s", n, r["veredicto"], "; ".join(r["problemas"]))
        _FALLOS["claude"] = 0
        return r
    except Exception as e:  # noqa: BLE001
        _FALLOS["claude"] += MAX_FALLOS if "límite" in str(e).lower() else 1
        if _FALLOS["claude"] >= MAX_FALLOS:
            log.warning("El supervisor falló %d veces seguidas: sigo sin supervisión en esta corrida", MAX_FALLOS)
        log.warning("Supervisor no pudo revisar la escena %d: %s", n, str(e)[:150])
        return {"veredicto": "ok", "problemas": [], "nota_continuidad": ""}


def guardar(carpeta: Path, n: int, r: dict) -> None:
    ruta = carpeta / "revision" / "informe.json"
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        datos = {}
    datos[str(n)] = r
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")


def notas(carpeta: Path) -> list[str]:
    try:
        datos = json.loads((carpeta / "revision" / "informe.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [datos[k]["nota_continuidad"] for k in sorted(datos, key=int) if datos[k].get("nota_continuidad")]


ELEGIR = """Eres el director de un estudio de telenovelas verticales hechas con IA. De la misma escena hay
varias tomas de 8 s. Elige la que mejor queda en la novela: personajes iguales a su ficha y a como salieron
en las escenas anteriores (caras, ropa, lugar), sin extras ni texto, actuación y diálogo correctos, y que
empate bien con el final del clip anterior. Lee las imágenes que te indican.
Responde SOLO con JSON: {"elegida": número de toma, "por_que": "en español, corto"}"""


def _puntaje(rev: dict) -> float:
    try:
        cal = float(rev.get("calidad") or 5)
    except (TypeError, ValueError):
        cal = 5.0
    return (100 if rev.get("veredicto") == "ok" else 0) + cal - 3 * len(rev.get("problemas") or [])


def elegir(cfg: dict, tomas: list[tuple[str, dict]], escena: dict, n: int, carpeta: Path,
           clip_anterior: str | None = None) -> tuple[int, str]:
    """De varias tomas de la misma escena devuelve (índice de la mejor, motivo).
    Claude compara las hojas de cuadros con el clip anterior y las notas de continuidad; si no puede,
    gana la de mejor revisión. Nunca lanza."""
    if len(tomas) <= 1:
        return 0, ""
    por_revision = max(range(len(tomas)), key=lambda j: (_puntaje(tomas[j][1]), j))
    from . import claude
    from .guion import _claude_listo
    if _FALLOS["claude"] >= MAX_FALLOS or not _claude_listo():
        return por_revision, "la de mejor revisión"
    tmp = carpeta / "revision"
    tmp.mkdir(parents=True, exist_ok=True)
    partes = []
    for j, (ruta, rev) in enumerate(tomas, 1):
        cuadros = _cuadros(ruta, tmp, f"elegir_{n:02d}_{j}")
        if not cuadros:
            continue
        partes.append(f"TOMA {j}: hoja de cuadros {cuadros[0]}. Revisión: "
                      f"{rev.get('veredicto')}, calidad {rev.get('calidad')}, problemas: "
                      f"{'; '.join(rev.get('problemas') or []) or 'ninguno'}")
    if len(partes) < 2:
        return por_revision, "la de mejor revisión"
    previo = _cuadros(clip_anterior, tmp, f"previo_{n:02d}")[-1:] if clip_anterior else []
    g = cfg["guion"]
    fichas = "\n".join(f"- {p}: {g['personajes'][p].strip()}" for p in escena["personajes"])
    seguir = notas(carpeta)[-3:]
    pedido = (f"{_mundo(g)}Escena {n}. Fichas:\n{fichas}\n"
              + (f"Así salieron las escenas anteriores (mantener): {' '.join(seguir)}\n" if seguir else "")
              + (f"Último cuadro del clip anterior: {previo[0]}\n" if previo else "")
              + "\n".join(partes) + "\nLee esas imágenes y elige la mejor toma.")
    try:
        resp = claude.preguntar(ELEGIR, pedido, tmp, cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5"),
                                espera=300)
        r = claude.extraer_json(resp) if isinstance(resp, str) else resp
        j = int(r.get("elegida")) - 1
        if 0 <= j < len(tomas):
            motivo = str(r.get("por_que") or "")[:200]
            log.info("Escena %d: elegí la toma %d de %d (%s)", n, j + 1, len(tomas), motivo)
            return j, motivo
    except Exception as e:  # noqa: BLE001
        log.warning("No pude comparar las tomas de la escena %d: %s", n, str(e)[:150])
    return por_revision, "la de mejor revisión"
