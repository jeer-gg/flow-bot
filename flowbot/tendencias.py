"""Lo que está funcionando ahora: telenovelas cortas con buena retención en YouTube.

Cada `cada_dias` días (antes de escribir una historia nueva):
  1. Busca en YouTube (yt-dlp, sin descargar videos) con las búsquedas del nicho.
  2. Lee los Shorts recientes de los canales que aparecen y se queda con los OUTLIERS: videos con
     muchas más vistas que lo normal de su propio canal (`multiplo_minimo` veces la mediana). Un
     outlier dentro de un canal es la mejor señal de que la historia retuvo a la gente, no de que el
     canal sea grande. Suma también los que pasan `vistas_minimas` en las búsquedas.
  3. Lee lo que se dice en los mejores (subtítulos automáticos), y Gemini resume cada historia:
     premisa, giros, gancho y por qué engancha.
  4. Claude (con tu plan; si no está, Gemini) compara todo y saca SOLO lo que se repite en varios
     videos: tramas, ganchos y elementos que retienen. Adaptado a nuestro elenco y sin copiar.
El guionista usa esas tramas como temas de las historias nuevas y esos aprendizajes en cada guion.
"""
from __future__ import annotations

import json
import re
import logging
import statistics
from datetime import date
from pathlib import Path

log = logging.getLogger("flowbot.tendencias")

ARCHIVO = "tendencias.json"


class _Silencio:
    def __init__(self):
        self.errores = []

    def debug(self, m):
        pass

    def info(self, m):
        pass

    def warning(self, m):
        pass

    def error(self, m):
        self.errores.append(str(m))


def _ajustes(cfg: dict) -> dict:
    return cfg.get("tendencias") or {}


def ruta(cfg: dict) -> Path:
    from .config import carpeta_global
    return carpeta_global(cfg) / ARCHIVO


def leer(cfg: dict) -> dict:
    try:
        return json.loads(ruta(cfg).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def hace_falta(cfg: dict, hoy: str) -> bool:
    a = _ajustes(cfg)
    if not a.get("activo", True):
        return False
    fecha = leer(cfg).get("fecha")
    if not fecha:
        return True
    try:
        return (date.fromisoformat(hoy) - date.fromisoformat(fecha)).days >= int(a.get("cada_dias", 3))
    except ValueError:
        return True


# ---------------------------------------------------------------- YouTube
def _extraer(url: str, cuantos: int) -> list[dict]:
    from yt_dlp import YoutubeDL
    reg = _Silencio()
    opciones = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
                "playlistend": cuantos, "socket_timeout": 20, "ignoreerrors": True, "logger": reg}
    with YoutubeDL(opciones) as y:
        info = y.extract_info(url, download=False) or {}
    salida = []
    for e in info.get("entries") or []:
        if not isinstance(e, dict) or not e.get("title") or e.get("view_count") is None:
            continue
        salida.append({"titulo": e["title"].strip(), "vistas": int(e["view_count"]),
                       "canal_id": e.get("channel_id") or "", "canal": e.get("channel") or e.get("uploader") or "",
                       "url": e.get("url") or (f"https://www.youtube.com/shorts/{e['id']}" if e.get("id") else "")})
    if not salida and reg.errores:
        raise RuntimeError(reg.errores[0].replace("ERROR: ", "")[:200])
    return salida


def subtitulos(url: str, idioma: str = "es", palabras: int = 260) -> str:
    """Lo que se dice en el video (subtítulos automáticos), sin descargarlo."""
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "logger": _Silencio(),
                    "socket_timeout": 20}) as y:
        info = y.extract_info(url, download=False) or {}
        pistas = {**(info.get("automatic_captions") or {}), **(info.get("subtitles") or {})}
        orden = [k for k in pistas if k.split("-")[0] == idioma and "orig" in k] + \
                [k for k in pistas if k.split("-")[0] == idioma]
        for clave in orden:
            fmt = next((f for f in pistas[clave] if f.get("ext") == "json3"), None)
            if not fmt:
                continue
            datos = json.loads(y.urlopen(fmt["url"]).read().decode("utf-8"))
            texto = " ".join("".join(s.get("utf8", "") for ev in datos.get("events") or []
                                     for s in ev.get("segs") or []).split())
            if texto:
                return " ".join(texto.split()[:palabras])
    return ""


def medir_ritmo(url: str, segundos: int = 45) -> dict | None:
    """Baja en baja calidad los primeros segundos del video y cuenta los cortes de plano (ffmpeg scdet).
    Devuelve {"plano": segundos promedio por plano, "duracion": duración total del video}."""
    import subprocess
    import tempfile
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import download_range_func
    with tempfile.TemporaryDirectory() as tmp:
        opciones = {"quiet": True, "no_warnings": True, "logger": _Silencio(), "socket_timeout": 20,
                    "format": "worstvideo[height>=240][ext=mp4]/worst[height>=240]/worst",
                    "outtmpl": f"{tmp}/v.%(ext)s", "download_ranges": download_range_func(None, [(0, segundos)]),
                    "force_keyframes_at_cuts": False}
        with YoutubeDL(opciones) as y:
            info = y.extract_info(url, download=True) or {}
        archivos = list(Path(tmp).glob("v.*"))
        if not archivos:
            return None
        r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(archivos[0]), "-an", "-vf",
                            "scale=180:-2,scdet=threshold=12", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=180)
        cortes = len(re.findall(r"lavfi\.scd\.time", r.stderr))
        dur = min(float(info.get("duration") or segundos), segundos)
        if dur < 10:
            return None
        return {"plano": round(dur / (cortes + 1), 2), "duracion": float(info.get("duration") or 0)}


def ritmo_promedio(medidas: list[dict]) -> dict | None:
    """Mediana de lo medido en los éxitos (se ignoran los extremos)."""
    planos = sorted(m["plano"] for m in medidas if m and 0.3 <= m.get("plano", 0) <= 8)
    if len(planos) < 2:
        return None
    duraciones = sorted(m["duracion"] for m in medidas if m and m.get("duracion"))
    return {"plano": planos[len(planos) // 2], "duracion": duraciones[len(duraciones) // 2] if duraciones else 0,
            "videos": len(planos)}


def buscar(cfg: dict) -> list[dict]:
    """Videos que funcionaron: outliers de canal primero, luego los de muchas vistas."""
    a = _ajustes(cfg)
    por_busqueda = int(a.get("por_busqueda", 30))
    minimas = int(a.get("vistas_minimas", 300000))
    multiplo = float(a.get("multiplo_minimo", 3))
    encontrados, canales = [], {}
    for q in a.get("busquedas") or []:
        try:
            lista = _extraer(f"ytsearch{por_busqueda}:{q}", por_busqueda)
        except Exception as e:  # noqa: BLE001
            log.warning("YouTube no respondió a «%s»: %s", q, str(e)[:150])
            continue
        for v in lista:
            if v["canal_id"]:
                canales.setdefault(v["canal_id"], {"n": 0, "vistas": 0, "nombre": v["canal"]})
                canales[v["canal_id"]]["n"] += 1
                canales[v["canal_id"]]["vistas"] += v["vistas"]
            if v["vistas"] >= minimas:
                encontrados.append({**v, "veces": None, "fuente": q})
    mejores = sorted(canales.items(), key=lambda kv: (kv[1]["n"], kv[1]["vistas"]), reverse=True)
    for cid, c in mejores[: int(a.get("canales_a_revisar", 8))]:
        try:
            try:
                lista = _extraer(f"https://www.youtube.com/channel/{cid}/shorts", int(a.get("por_canal", 30)))
            except Exception as e:  # noqa: BLE001
                if "shorts tab" not in str(e):
                    raise
                # canal sin pestaña de shorts: sus novelas están en la pestaña de videos normales
                lista = _extraer(f"https://www.youtube.com/channel/{cid}/videos", int(a.get("por_canal", 30)))
        except Exception as e:  # noqa: BLE001
            log.warning("No pude leer el canal %s: %s", c["nombre"], str(e)[:120])
            continue
        if len(lista) < 5:
            continue
        mediana = statistics.median(v["vistas"] for v in lista) or 1
        for v in lista:
            if v["vistas"] / mediana >= multiplo:
                encontrados.append({**v, "canal": v["canal"] or c["nombre"], "veces": round(v["vistas"] / mediana, 1),
                                    "fuente": "canal"})
    vistos, unicos = set(), []
    for v in sorted(encontrados, key=lambda v: ((v["veces"] or 0) * 1e9 + v["vistas"]), reverse=True):
        k = v["url"] or v["titulo"].lower()
        if k not in vistos:
            vistos.add(k)
            unicos.append(v)
    return unicos[: int(a.get("maximo", 30))]


# ---------------------------------------------------------------- análisis
PIDE_RESUMEN = """Eres analista de videos virales de telenovelas cortas (microdramas, a menudo hechos con IA)
y de microdramas en español. Para cada video (título, vistas y lo que se dice) resume en JSON:
{"videos": [{"url": "...", "premisa": "una frase", "gancho": "cómo engancha en los primeros 3 s",
             "giros": ["giro 1", "giro 2"], "final": "cómo termina (cliffhanger, karma, etc.)",
             "por_que_retiene": "una frase"}]}
Si un video no es una historia (o no hay texto), ponlo igual con premisa "no es historia"."""

PIDE_SINTESIS = """Eres el jefe de guionistas de una cuenta de telenovelas verticales con actores adultos
(dramas de telenovela con amor, celos y traiciones). Te paso los videos que mejor están funcionando AHORA en el género, con sus vistas
(y cuántas veces superan lo normal de su canal: es la mejor señal de retención) y el resumen de cada
historia. Saca SOLO lo que se REPITE en varios videos (no un solo éxito) y adáptalo a nuestro elenco:
{elenco}.
Nunca copies personajes, nombres, frases ni tramas exactas de esos videos: toma el tipo de conflicto,
el ritmo y el tipo de gancho, y cuéntalo con nuestros personajes.

Responde SOLO con JSON:
{{"tramas": [{{"trama": "una línea con nuestros personajes, lista para usarse como tema de una historia",
              "por_que": "qué patrón de los virales aprovecha", "evidencia": 3}}],
  "ganchos": ["tipo de primera línea que engancha (ejemplo nuevo, no copiado)"],
  "funciona": ["elemento que se repite en los que retienen (ritmo, giros, finales, temas)"],
  "evitar": ["lo que se ve en los que no despegan o ya está gastado"]}}
De 6 a 10 tramas, 5 ganchos, 5 "funciona", 3 "evitar". "evidencia" = en cuántos videos se apoya."""


def _resumenes(cfg: dict, videos: list[dict], api_base: str | None) -> list[dict]:
    from .guion import pedir_json
    bloque = "\n\n".join(f"- {v['url']}\n  título: {v['titulo']}\n  vistas: {v['vistas']}"
                         + (f" ({v['veces']}x lo normal del canal)" if v.get("veces") else "")
                         + f"\n  lo que se dice: {v.get('texto') or '(sin subtítulos)'}" for v in videos)
    datos, _ = pedir_json(cfg, PIDE_RESUMEN + "\n\n" + bloque, api_base, temperatura=0.3)
    return [r for r in (datos.get("videos") or []) if isinstance(r, dict)]


def _sintesis(cfg: dict, videos: list[dict], resumenes: list[dict], api_base: str | None) -> tuple[dict, str]:
    elenco = ", ".join(cfg["guion"].get("principales") or list(cfg["guion"]["personajes"]))
    pedido = PIDE_SINTESIS.format(elenco=elenco)
    tema = " ".join(str(cfg["guion"].get("tema") or "").split())
    if tema:
        pedido += ("\n\nTEMA OBLIGATORIO de la temporada: toda trama gira alrededor de esto, con drama amoroso. "
                   f"Descarta lo que no encaje y adapta el patrón al tema:\n{tema}")
    from .guion import _mundo
    pedido += _mundo(cfg["guion"])
    pedido += ("\nNada de crímenes, drogas, armas, operativos policiales, persecuciones ni violencia: "
               "el conflicto es de amor, dinero, secretos y humillación.")
    por_url = {r.get("url"): r for r in resumenes}
    material = json.dumps([{"titulo": v["titulo"], "vistas": v["vistas"], "veces": v.get("veces"),
                            **{k: x for k, x in (por_url.get(v["url"]) or {}).items() if k != "url"}}
                           for v in videos], ensure_ascii=False, indent=1)
    from . import claude
    if claude.disponible() and _ajustes(cfg).get("sintesis_con_claude", True):
        try:
            Path(cfg["carpetas"]["salida"]).mkdir(parents=True, exist_ok=True)
            texto = claude.preguntar(pedido, material, Path(cfg["carpetas"]["salida"]),
                                     cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5"), imagenes=False)
            return claude.extraer_json(texto), "claude"
        except Exception as e:  # noqa: BLE001
            log.warning("Claude no pudo hacer la síntesis (uso Gemini): %s", e)
    from .guion import pedir_json
    datos, modelo = pedir_json(cfg, pedido + "\n\nVIDEOS:\n" + material, api_base, temperatura=0.5)
    return datos, modelo


def _limpiar(s: dict) -> dict:
    def lista(k, n):
        return [str(x).strip()[:300] for x in (s.get(k) or []) if str(x).strip()][:n]
    tramas = []
    for t in s.get("tramas") or []:
        if isinstance(t, dict) and str(t.get("trama", "")).strip():
            tramas.append({"trama": str(t["trama"]).strip()[:300], "por_que": str(t.get("por_que", ""))[:300],
                           "evidencia": int(t.get("evidencia") or 1) if str(t.get("evidencia", "1")).isdigit() else 1})
    tramas = [t for t in tramas if t["evidencia"] >= 2] or tramas   # solo lo repetido, si hay
    return {"tramas": tramas[:10], "ganchos": lista("ganchos", 6), "funciona": lista("funciona", 6),
            "evitar": lista("evitar", 4)}


def actualizar(cfg: dict, hoy: str, api_base: str | None = None) -> dict | None:
    """Investiga si toca. Nunca rompe la corrida: si algo falla, se siguen usando las de antes."""
    if not hace_falta(cfg, hoy):
        return None
    a = _ajustes(cfg)
    try:
        videos = buscar(cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("No pude buscar tendencias: %s", e)
        return None
    if len(videos) < int(a.get("minimo_videos", 3)):
        log.warning("Tendencias: muy pocos videos (%d); sigo con las de antes", len(videos))
        return None
    for v in videos[: int(a.get("con_subtitulos", 12))]:
        try:
            v["texto"] = subtitulos(v["url"])
        except Exception as e:  # noqa: BLE001
            log.info("Sin subtítulos de %s: %s", v["url"], str(e)[:100])
    leidos = videos[: int(a.get("con_subtitulos", 12))]
    medidas = []
    for v in leidos[: int(a.get("medir_ritmo", 5))]:   # cómo están EDITADOS los que funcionan
        try:
            medidas.append(medir_ritmo(v["url"]))
        except Exception as e:  # noqa: BLE001
            log.info("No pude medir el ritmo de %s: %s", v["url"], str(e)[:100])
    try:
        resumenes = _resumenes(cfg, leidos, api_base)
        sintesis, quien = _sintesis(cfg, leidos, resumenes, api_base)
    except Exception as e:  # noqa: BLE001
        log.warning("No pude analizar las tendencias: %s", e)
        return None
    datos = {"fecha": hoy, "analista": quien, "temporada": str(cfg["guion"].get("temporada", "")),
             **_limpiar(sintesis), "ritmo": ritmo_promedio(medidas),
             "videos": [{k: v.get(k) for k in ("titulo", "url", "vistas", "veces", "canal")} for v in leidos]}
    if not datos["tramas"]:
        return None
    ruta(cfg).parent.mkdir(parents=True, exist_ok=True)
    ruta(cfg).write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("Tendencias nuevas (%s): %d tramas", quien, len(datos["tramas"]))
    return datos


def bloque_guion(cfg: dict) -> str:
    """Lo aprendido, para el guionista."""
    d = leer(cfg)
    if not d.get("funciona") and not d.get("ganchos"):
        return ""
    partes = ["LO QUE ESTÁ FUNCIONANDO AHORA EN EL GÉNERO (de los videos con mejor retención; adáptalo, no copies):"]
    if d.get("funciona"):
        partes += [f"- {x}" for x in d["funciona"]]
    if d.get("ganchos"):
        partes.append("Tipos de gancho que retienen: " + " / ".join(d["ganchos"]))
    if d.get("evitar"):
        partes.append("Evita: " + " / ".join(d["evitar"]))
    return "\n".join(partes)


def tramas(cfg: dict) -> list[str]:
    d = leer(cfg)
    if str(d.get("temporada", "")) != str(cfg["guion"].get("temporada", "")):
        return []   # analizadas para otra temporada/tema: no sirven como tramas
    return [t["trama"] for t in d.get("tramas") or []]


def informe(d: dict) -> str:
    """Resumen corto para Telegram."""
    lineas = [f"flow-bot: investigué lo que está funcionando ({len(d.get('videos', []))} videos, análisis: "
              f"{d.get('analista')}). Tramas para las próximas historias:"]
    lineas += [f"• {t['trama']}" for t in d.get("tramas", [])[:6]]
    if d.get("funciona"):
        lineas.append("Lo que más retiene: " + "; ".join(d["funciona"][:3]))
    return "\n".join(lineas)


def bloque_editor(cfg: dict) -> str:
    """El ritmo de edición medido en los éxitos de ahora, para el editor (vacío si no hay medida)."""
    r = (leer(cfg) or {}).get("ritmo") or {}
    if not r.get("plano"):
        return ""
    plano = max(0.8, min(3.0, float(r["plano"])))
    txt = (f"\nRITMO MEDIDO HOY en {r.get('videos', 0)} novelas cortas exitosas: cambian de plano cada "
           f"{plano:.1f} s en promedio. Usa ese ritmo (±0,3 s) en vez del de referencia")
    if r.get("duracion"):
        txt += f"; esos videos duran unos {int(r['duracion'])} s"
    return txt + ".\n"
