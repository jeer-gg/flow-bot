"""Claude como director: después de cada capítulo mira el episodio terminado y aprende.

1. Gemini ve el episodio COMPLETO (copia liviana de 480p con audio) y cuenta qué funciona y qué no.
2. Claude (director) mira un cuadro cada 3 s, el informe del supervisor (qué clips se rehicieron y por
   qué), lo que está funcionando en las tendencias, y califica el capítulo como un productor.
3. De ahí salen 1-3 LECCIONES concretas (reglas para los próximos guiones y prompts) y una nota para el
   próximo capítulo. Se guardan en episodios/aprendizaje.json (viajan cifradas en el estado) y el
   guionista las recibe en cada capítulo: la fórmula mejora sola, capítulo tras capítulo.
Nunca frena nada: si algo falla, el episodio ya está enviado y solo se pierde la lección del día.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("flowbot.director")
MAX_LECCIONES = 20

SISTEMA = """Eres el director y productor ejecutivo de un estudio de telenovelas verticales hechas con IA.
Tu trabajo es que cada capítulo sea mejor que el anterior. Miras el capítulo terminado como lo vería el
público en el celular y como un productor que compara con lo que hoy es viral.
Lee la hoja de cuadros que te indican, el reporte de Gemini (que vio el episodio completo con audio),
el informe del supervisor y lo que funciona en las tendencias. Sé exigente y concreto.
Las LECCIONES son reglas accionables para el guionista y para los prompts de Veo (no opiniones):
  bien: "Decir el nombre de la protagonista en la escena 1"; "Primer plano de la reacción tras cada revelación"
  mal: "Mejorar la historia"; "Hacerlo más interesante".
No repitas lecciones que ya existen; si una ya está y se volvió a fallar, repítela tal cual (sube de peso).
Responde SOLO con JSON:
{"puntuacion": 1-10,
 "lo_mejor": "en español, corto",
 "fallas": ["en español, concretas"],
 "lecciones": ["máximo 3 reglas nuevas, en español"],
 "proximo_capitulo": "una indicación concreta para el siguiente capítulo"}"""

PIDE_VER = """Mira este capítulo COMPLETO de una telenovela vertical (con audio) como lo vería alguien en
TikTok/Reels. Responde SOLO con JSON:
{{"se_entiende": true, "que_pasa": "la historia en 2 frases",
  "gancho_primeros_3s": "qué engancha o por qué no",
  "momento_mas_fuerte": "segundo y qué pasa", "donde_se_cae": "segundo y por qué alguien deslizaría",
  "coherencia": "caras, lugar, ropa y voces de clip a clip",
  "audio": "voces, diálogo claro, cortes raros",
  "problemas": ["concretos"]}}"""


def _ruta(cfg: dict) -> Path:
    mundo = f"-{cfg['_mundo']}" if cfg.get("_mundo") else ""   # lo aprendido con actores no va con los perritos
    return Path(cfg["carpetas"]["salida"]).expanduser() / f"aprendizaje{mundo}.json"


def leer(cfg: dict) -> dict:
    try:
        return json.loads(_ruta(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"lecciones": [], "proximo": "", "notas": []}


def bloque_guion(cfg: dict) -> str:
    """Lo que el director aprendió, para el guionista (las que más se repiten primero)."""
    d = leer(cfg)
    lecciones = sorted(d.get("lecciones", []), key=lambda l: (-l.get("veces", 1), l.get("fecha", "")))
    partes = []
    if lecciones:
        partes.append("LECCIONES DEL DIRECTOR (de los capítulos ya hechos; cúmplelas):\n"
                      + "\n".join(f"- {l['regla']}" for l in lecciones[:12]))
    if d.get("proximo"):
        partes.append(f"INDICACIÓN DEL DIRECTOR PARA ESTE CAPÍTULO: {d['proximo']}")
    return "\n".join(partes)


def _guardar(cfg: dict, datos: dict) -> None:
    _ruta(cfg).parent.mkdir(parents=True, exist_ok=True)
    _ruta(cfg).write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")


def aprender(cfg: dict, r: dict, dia: str) -> None:
    d = leer(cfg)
    lecciones = d.get("lecciones", [])
    for regla in r.get("lecciones", [])[:3]:
        regla = " ".join(str(regla).split())[:220]
        if not regla:
            continue
        igual = next((l for l in lecciones if l["regla"].lower() == regla.lower()), None)
        if igual:
            igual["veces"] = igual.get("veces", 1) + 1
            igual["fecha"] = dia
        else:
            lecciones.append({"regla": regla, "veces": 1, "fecha": dia})
    lecciones.sort(key=lambda l: (l.get("veces", 1), l.get("fecha", "")), reverse=True)
    d["lecciones"] = lecciones[:MAX_LECCIONES]
    d["proximo"] = " ".join(str(r.get("proximo_capitulo") or "").split())[:300]
    d.setdefault("notas", []).append({"dia": dia, "puntuacion": r.get("puntuacion"), "fallas": r.get("fallas", [])[:5]})
    d["notas"] = d["notas"][-30:]
    _guardar(cfg, d)


def _ver_episodio(cfg: dict, final: str, tmp: Path) -> dict:
    import base64
    from .guion import pedir_json
    liviano = tmp / "episodio_480.mp4"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", final, "-vf", "scale=-2:360", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "32", "-c:a", "aac", "-b:a", "48k", str(liviano)],
                       check=True, timeout=300)
        datos = liviano.read_bytes()
        if len(datos) > 18_000_000:
            return {}
        def procesar(d):
            if not isinstance(d, dict) or "que_pasa" not in d:
                raise ValueError("sin análisis")
            return d
        d, _ = pedir_json(cfg, PIDE_VER, os.environ.get("FLOWBOT_GEMINI_API"), procesar, temperatura=0.0,
                          respaldo_claude=False,
                          partes=[{"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(datos).decode()}}])
        return d
    except Exception as e:  # noqa: BLE001
        log.info("Gemini no pudo ver el episodio: %s", str(e)[:150])
        return {}


def revisar_episodio(cfg: dict, final: str, ep: dict, carpeta: Path, dia: str) -> dict | None:
    """Revisión del director. Devuelve el informe (o None si no se pudo)."""
    from . import claude, supervisor, tendencias
    from .guion import _claude_listo, _mundo
    if not cfg.get("calidad", {}).get("director", True) or not _claude_listo():
        return None
    tmp = carpeta / "director"
    tmp.mkdir(parents=True, exist_ok=True)
    hoja = tmp / "hoja.jpg"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", final, "-vf",
                        "fps=1/3,scale=240:-2,tile=6x5:padding=4", "-frames:v", "1", "-q:v", "3", str(hoja)],
                       check=True, timeout=120)
    except Exception:  # noqa: BLE001
        pass
    visto = _ver_episodio(cfg, final, tmp)
    try:
        informe = json.loads((carpeta / "revision" / "informe.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        informe = {}
    ya = "\n".join(f"- {l['regla']}" for l in leer(cfg).get("lecciones", [])) or "(ninguna todavía)"
    pedido = f"""{_mundo(cfg["guion"])}Capítulo: "{ep.get('titulo', '')}" (capítulo {ep.get('capitulo') or ep.get('parte')}).
Resumen del guion: {ep.get('resumen', '')}
Diálogos: {' / '.join(e.get('dialogo', '') for e in ep.get('escenas', []))[:1500]}

Hoja de cuadros (uno cada 3 s, en orden): {hoja if hoja.exists() else '(no hay)'}
Reporte de Gemini, que vio el episodio completo con audio: {json.dumps(visto, ensure_ascii=False)[:2500] or '(no hay)'}
Informe del supervisor por clip: {json.dumps(informe, ensure_ascii=False)[:2500] or '(no hay)'}
Lo que funciona hoy en el género (tendencias):
{tendencias.bloque_guion(cfg)[:1500] or '(no hay datos)'}

Lecciones que ya existen:
{ya}"""
    try:
        resp = claude.preguntar(SISTEMA, pedido, tmp, cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5"),
                                espera=600)
        r = claude.extraer_json(resp)
        if not isinstance(r, dict) or not isinstance(r.get("lecciones", []), list):
            raise ValueError("respuesta sin formato")
        aprender(cfg, r, dia)
        log.info("Director: %s/10, lecciones %s", r.get("puntuacion"), r.get("lecciones"))
        return r
    except Exception as e:  # noqa: BLE001
        log.warning("El director no pudo revisar el capítulo: %s", str(e)[:200])
        return None


def informe_telegram(r: dict) -> str:
    lineas = [f"Director: {r.get('puntuacion', '?')}/10"]
    if r.get("lo_mejor"):
        lineas.append(f"Lo mejor: {r['lo_mejor']}")
    if r.get("fallas"):
        lineas.append("A mejorar: " + "; ".join(r["fallas"][:3]))
    if r.get("lecciones"):
        lineas.append("Aprendí: " + "; ".join(r["lecciones"][:3]))
    return "\n".join(lineas)[:1500]
