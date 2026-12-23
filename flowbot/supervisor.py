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

log = logging.getLogger("flowbot.supervisor")

SISTEMA = """Eres el supervisor de un estudio de telenovelas verticales hechas con IA (Veo). Revisas cada
clip de 8 s apenas sale, como un director frente al monitor, y decides si pasa o se rehace.
Lee las imágenes que te indican (cuadros del clip y, si hay, el último cuadro del clip anterior).
Rehacer gasta créditos: pide "rehacer" SOLO si hay algo grave:
- aparece gente que no debería (extras, más personas de las pedidas) o un niño/adolescente;
- texto legible, subtítulos, logos o marcas de agua dentro del video;
- caras o manos deformes muy visibles, o personajes que no se parecen en nada a su ficha
  (otro género, otra edad, ropa completamente distinta);
- la escena no tiene nada que ver con lo que pedía el guion, o salta de lugar sin razón.
Detalles menores (luz un poco distinta, un gesto diferente) NO se rehacen: anótalos para continuidad.
Responde SOLO con JSON:
{"veredicto": "ok" | "rehacer",
 "problemas": ["en español, corto"],
 "correccion": "in English: one or two sentences to add to the prompt to fix it (if rehacer)",
 "nota_continuidad": "in English: what the next clips must keep (who stands where, outfits as they
   really came out, objects in hands, mood), max 40 words",
 "calidad": 1-10}"""


def _cuadros(clip: str, carpeta: Path, nombre: str) -> list[str]:
    salida = []
    for k, t in enumerate(("0.6", "4", "7.4")):
        destino = carpeta / f"{nombre}_{k}.jpg"
        try:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", t, "-i", clip, "-frames:v", "1",
                            "-vf", "scale=540:-2", "-q:v", "3", str(destino)], check=True, timeout=60)
            if destino.exists() and destino.stat().st_size > 2000:
                salida.append(str(destino))
        except Exception:  # noqa: BLE001
            continue
    return salida


def revisar(cfg: dict, clip: str, escena: dict, prompt: str, n: int, total: int, carpeta: Path,
            clip_anterior: str | None = None) -> dict:
    """Revisión de un clip. Nunca lanza: si algo falla devuelve ok."""
    from . import claude
    from .guion import _claude_listo
    if not cfg.get("calidad", {}).get("supervisar", True) or not _claude_listo():
        return {"veredicto": "ok", "problemas": [], "nota_continuidad": ""}
    tmp = carpeta / "revision"
    tmp.mkdir(parents=True, exist_ok=True)
    cuadros = _cuadros(clip, tmp, f"escena_{n:02d}")
    if not cuadros:
        return {"veredicto": "ok", "problemas": [], "nota_continuidad": ""}
    previo = _cuadros(clip_anterior, tmp, f"previo_{n:02d}")[-1:] if clip_anterior else []
    g = cfg["guion"]
    fichas = "\n".join(f"- {p}: {g['personajes'][p].strip()}" for p in escena["personajes"])
    lineas = "\n".join(f"- {l['habla']}: \"{l['linea']}\"" for l in escena.get("dialogos") or [])
    pedido = f"""Escena {n} de {total}. Personajes que deben salir (y nadie más):
{fichas}
Lugar: {escena.get('lugar') or '(sin descripción)'}
Diálogo:
{lineas or '(sin diálogo)'}
Lo que se le pidió a Veo:
{prompt[:3000]}

Cuadros del clip (inicio, medio, final): {', '.join(cuadros)}
{('Último cuadro del clip ANTERIOR (para revisar continuidad): ' + previo[0]) if previo else ''}
Lee esas imágenes y da tu veredicto."""
    try:
        resp = claude.preguntar(SISTEMA, pedido, tmp, cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5"),
                                espera=360)
        r = claude.extraer_json(resp) if isinstance(resp, str) else resp
        r = {"veredicto": "rehacer" if str(r.get("veredicto", "")).lower().startswith("rehac") else "ok",
             "problemas": [str(x)[:140] for x in (r.get("problemas") or [])][:5],
             "correccion": str(r.get("correccion") or "")[:300],
             "nota_continuidad": str(r.get("nota_continuidad") or "")[:300],
             "calidad": r.get("calidad")}
        log.info("Supervisor escena %d: %s %s", n, r["veredicto"], "; ".join(r["problemas"]))
        return r
    except Exception as e:  # noqa: BLE001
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
