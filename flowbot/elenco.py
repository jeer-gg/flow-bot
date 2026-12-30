"""Fotos fijas del elenco (una por personaje) para que Veo mantenga la misma cara en todas las escenas.

Se hacen UNA vez por temporada con la API de Gemini (modelos de imagen "Nano Banana"), con tus claves
de Gemini (la de pago primero si la normal no tiene imagen). Se guardan en episodios/elenco/ y viajan
cifradas en el estado entre corridas. Si no se pueden hacer, el bot sigue como antes (solo texto).

En Flow, cada escena lleva como referencia ("ingredientes") la foto de los personajes que salen y,
si sigue en el mismo lugar, el último cuadro del clip anterior para que empiece donde terminó.
"""
from __future__ import annotations

import base64
import json
import logging
import subprocess
from pathlib import Path

import requests

from . import config as cfgmod

log = logging.getLogger("flowbot.elenco")

API = "https://generativelanguage.googleapis.com"
MODELOS = ["gemini-3-pro-image-preview", "gemini-3-pro-image", "gemini-3-flash-image",
           "gemini-2.5-flash-image", "gemini-2.5-flash-image-preview"]


def carpeta(cfg: dict) -> Path:
    c = Path(cfg["carpetas"]["salida"]).expanduser() / "elenco" / str(cfg["guion"].get("temporada", "t"))
    c.mkdir(parents=True, exist_ok=True)
    return c


def foto(cfg: dict, nombre: str) -> Path | None:
    p = carpeta(cfg) / f"{_slug(nombre)}.png"
    if not (p.exists() and p.stat().st_size > 5000):
        return None
    alto, ancho = _medidas(p)
    if ancho and alto / ancho > 1.6:
        # 26 dic: las fotos sacadas de un clip eran una tira alta (boca, cuello y una mano en el pecho): Flow
        # mostraba al personaje sin cara y Omni copiaba el gesto. Se descarta y se vuelve a sacar bien.
        log.info("Descarto la foto de %s (recorte viejo de clip, demasiado alto)", nombre)
        p.unlink(missing_ok=True)
        return None
    return p


def _medidas(p: Path) -> tuple[int, int]:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(p)], capture_output=True, text=True,
                           timeout=20)
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return h, w
    except Exception:  # noqa: BLE001
        return 0, 0


def _slug(n: str) -> str:
    import unicodedata
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode()
    return "".join(c if c.isalnum() else "_" for c in n).strip("_").lower() or "x"


def _pedido(cfg: dict, nombre: str) -> str:
    g = cfg["guion"]
    plano = g.get("foto_plano") or ("Waist-up portrait, facing the camera, neutral light gray studio background, soft "
                                    "even light, sharp face in focus, natural expression, wearing the exact outfit "
                                    "described")
    from .guion import estilo
    sujeto = g.get("foto_sujeto") or "A fictional adult person (not a celebrity). Only one person."
    if nombre in (g.get("cachorros") or []):
        sujeto = ("A real, ordinary, healthy puppy with a natural dog body on four legs. No clothes, no human posture, "
                  "not a cartoon. No humans. Only one dog.")
    return (f"{estilo(g, [nombre])} Character reference photo for a TV series, the character "
            f"{nombre}: {g['personajes'][nombre].strip()}. {plano}. "
            f"{sujeto} "
            "No text, no logo, no watermark.")


def _modelos(clave: str, api_base: str) -> list[str]:
    try:
        r = requests.get(f"{api_base}/v1beta/models", params={"key": clave, "pageSize": 200}, timeout=30)
        nombres = [m["name"].split("/")[-1] for m in r.json().get("models", [])
                   if "generateContent" in (m.get("supportedGenerationMethods") or [])]
        extra = [n for n in nombres if "image" in n and "imagen" not in n and n not in MODELOS]
    except Exception:  # noqa: BLE001
        extra = []
    return MODELOS + extra


def _generar(clave: str, modelo: str, texto: str, api_base: str) -> bytes:
    from . import gemini_claves as gk
    ambito = f"imagen:{modelo}"
    b = gk.bloqueo(clave, ambito)
    if b:   # ya falló hace poco con esta clave (sin cuota de fotos, inválida...): no gastar otra petición
        raise RuntimeError(f"{modelo}: {b['motivo']} (en espera)")
    try:
        r = requests.post(
            f"{api_base}/v1beta/models/{modelo}:generateContent", params={"key": clave}, timeout=180,
            json={"contents": [{"parts": [{"text": texto}]}],
                  "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "3:4"}}})
    except requests.RequestException:
        gk.registrar(clave, ambito)
        raise
    gk.registrar(clave, ambito, r)
    if r.status_code != 200:
        raise RuntimeError(f"{modelo}: HTTP {r.status_code}, {gk.motivo(r)}")
    for c in r.json().get("candidates") or []:
        for p in (c.get("content") or {}).get("parts") or []:
            dato = p.get("inlineData") or p.get("inline_data")
            if dato and dato.get("data"):
                return base64.b64decode(dato["data"])
    raise RuntimeError(f"{modelo}: sin imagen (¿bloqueada?)")


def preparar(cfg: dict, nombres: list[str], api_base: str | None = None) -> dict[str, str]:
    """Asegura la foto de cada personaje. Devuelve {nombre: ruta} de las que hay."""
    api_base = (api_base or API).split("/v1beta")[0]
    hechas = {n: str(foto(cfg, n)) for n in nombres if foto(cfg, n)}
    faltan = [n for n in nombres if n not in hechas and n in cfg["guion"]["personajes"]]
    if not faltan or not cfg.get("elenco", {}).get("fotos", True):
        return hechas
    claves = _claves(cfg)
    for nombre in faltan:
        for clave in claves:
            hecho = False
            for modelo in _modelos(clave, api_base):
                try:
                    datos = _generar(clave, modelo, _pedido(cfg, nombre), api_base)
                except Exception as e:  # noqa: BLE001
                    log.info("Foto de %s con %s: %s", nombre, modelo, str(e)[:120])
                    continue
                destino = carpeta(cfg) / f"{_slug(nombre)}.png"
                destino.write_bytes(datos)
                hechas[nombre] = str(destino)
                log.info("Foto del elenco lista: %s (%s)", nombre, modelo)
                hecho = True
                break
            if hecho:
                break
        if nombre not in hechas:
            log.warning("No pude hacer la foto de %s: esa escena va solo con texto", nombre)
    if faltan and any(n not in hechas for n in faltan) and claves:
        from . import gemini_claves as gk
        renglones = []
        for c in claves:
            bs = [b for m in MODELOS if (b := gk.bloqueo(c, f"imagen:{m}"))]
            renglones.append(gk.estado_clave(c, f"imagen:{MODELOS[0]}") if not bs else
                             f"Clave {gk.claves().index(c) + 1 if c in gk.claves() else '?'} (termina en {c[-4:]}): "
                             f"{bs[0]['motivo']}.")
        gk.avisar(cfg, "fotos del elenco", renglones,
                  "Ninguna clave pudo hacer las fotos de " + ", ".join(n for n in faltan if n not in hechas)
                  + ". Las saco del primer clip donde salgan.")
    return hechas


def _claves(cfg: dict) -> list[str]:
    """La de pago (la última) primero: la gratis normalmente no genera imágenes."""
    claves = cfg.get("secretos", {}).get("gemini_keys") or cfgmod.claves_gemini()
    return list(reversed([c for c in claves if c]))


def preparar_lugar(cfg: dict, clave_lugar: str, descripcion: str, api_base: str | None = None) -> str | None:
    """Foto del escenario vacío (para la primera escena del capítulo: misma casa, mismos muebles)."""
    if not clave_lugar or not descripcion or not cfg.get("elenco", {}).get("fotos", True):
        return None
    destino = carpeta(cfg) / f"lugar_{_slug(clave_lugar)}.png"
    if destino.exists() and destino.stat().st_size > 5000:
        return str(destino)
    api_base = (api_base or API).split("/v1beta")[0]
    texto = (f"{cfg['guion']['estilo_visual'].strip()} Establishing photo of an empty film set, no people: "
             f"{descripcion}. Vertical 9:16, eye-level, the whole room visible. No text, no signs, no logos.")
    for clave in _claves(cfg):
        for modelo in _modelos(clave, api_base):
            try:
                destino.write_bytes(_generar(clave, modelo, texto, api_base))
                log.info("Foto del escenario lista: %s (%s)", clave_lugar, modelo)
                return str(destino)
            except Exception as e:  # noqa: BLE001
                log.info("Foto del escenario con %s: %s", modelo, str(e)[:120])
    return None


def foto_desde_clip(cfg: dict, nombre: str, clip: str, segundo, lado: str, altura=None) -> str | None:
    """Respaldo sin costo: si Gemini no pudo hacer la foto del personaje, se toma del primer clip donde
    salió bien (el supervisor dice en qué segundo y de qué lado). Queda guardada para todos los días."""
    if nombre not in cfg["guion"]["personajes"] or foto(cfg, nombre):
        return str(foto(cfg, nombre)) if foto(cfg, nombre) else None
    try:
        t = max(0.3, min(7.6, float(segundo) + 0.5))
    except (TypeError, ValueError):
        t = 3.5
    # retrato 3:4 (cabeza, hombros y pecho) con la cara en el tercio de arriba, no una tira de todo el alto
    x = {"left": "0", "right": "iw*0.38"}.get(str(lado).lower(), "iw*0.19")
    try:
        cy = max(0.12, min(0.7, float(altura)))
    except (TypeError, ValueError):
        cy = 0.3
    recorte = rf"iw*0.62:iw*0.8267:{x}:max(0\,min(ih-iw*0.8267\,ih*{cy:.3f}-iw*0.8267*0.38))"
    destino = carpeta(cfg) / f"{_slug(nombre)}.png"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", clip, "-frames:v", "1",
                        "-vf", f"crop={recorte}", str(destino)], check=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    if destino.exists() and destino.stat().st_size > 5000:
        log.info("Foto de %s tomada del clip (segundo %.1f, %s)", nombre, t, lado)
        return str(destino)
    destino.unlink(missing_ok=True)
    return None


def ultimo_cuadro(clip: str, destino: Path) -> str | None:
    """Último cuadro nítido de un clip (para que el siguiente empiece justo ahí)."""
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-sseof", "-0.25", "-i", clip, "-frames:v", "1",
                        "-q:v", "2", str(destino)], check=True, timeout=60)
        return str(destino) if destino.exists() and destino.stat().st_size > 3000 else None
    except Exception:  # noqa: BLE001
        return None


def referencias(cfg: dict, escena: dict, fotos: dict, clip_anterior: str | None, tmp: Path) -> list[dict]:
    """Hasta 3 imágenes (límite de Veo): las caras de quien sale y, si sigue en el mismo lugar,
    el último cuadro del clip anterior. Cada una con lo que el prompt debe decir de ella."""
    refs = []
    if not (escena.get("continua") and clip_anterior) and fotos.get("@lugar"):
        refs.append({"ruta": fotos["@lugar"], "es": "the set: this exact room, furniture and lighting"})
    if escena.get("continua") and clip_anterior:
        cuadro = ultimo_cuadro(clip_anterior, tmp / f"cuadro_{Path(clip_anterior).stem}.jpg")
        if cuadro:
            refs.append({"ruta": cuadro, "es": "the last frame of the previous clip: start exactly from this "
                         "moment, same room, same positions, same lighting"})
    voces = cfg["guion"].get("voces_flow") or {}
    usar_pj = cfg.get("elenco", {}).get("personajes_flow", False)
    for n in escena["personajes"]:
        en_flow = usar_pj and n in (cfg.get("_en_flow") or ())   # guardado en Flow aunque aquí no haya foto
        if (n in fotos or en_flow) and len(refs) < 3:
            rasgos = cfg["guion"].get("rasgos") or "hair and outfit"
            es_foto = f"{n}: keep exactly this face, {rasgos} (not the pose or gesture)"
            if usar_pj:   # 25 dic: personaje de Flow (cara, ropa y voz guardados juntos en el proyecto)
                refs.append({"personaje": n, "ruta": fotos.get(n, ""), "voz_pj": voces.get(n, ""),
                             "info": cfg["guion"]["personajes"].get(n, "").strip(), "es_foto": es_foto,
                             "es": f"the Flow character '{n}' is {n}: same face, {rasgos.replace(' and ', ', ')} and voice (pose and gestures follow this scene)"})
            else:
                refs.append({"ruta": fotos[n], "es": es_foto})
    hablan = list(dict.fromkeys(l["habla"] for l in escena.get("dialogos") or [] if l.get("habla")))
    # 25 dic: Veo 3.1 - Lite admite como máximo 1 referencia de audio (con 2 el agente pregunta)
    for n in (hablan[:int(cfg.get('elenco', {}).get('max_voces', 1))] if refs else []):   # voz fija de quien habla (Flow no acepta voz sin una imagen)
        if voces.get(n):
            refs.append({"voz": voces[n], "quien": n,
                         "es": f"the voice '{voces[n]}' is {n}'s voice: every line by {n} uses it"})
    return refs


def nota_prompt(refs: list[dict]) -> str:
    if not refs:
        return ""
    personajes = [r for r in refs if r.get("personaje")]
    imagenes = [r for r in refs if not r.get("voz") and not r.get("personaje")]
    voces = [r for r in refs if r.get("voz")]
    partes = []
    if personajes:
        partes.append("Characters attached: " + "; ".join(r["es"] for r in personajes) + ".")
    if imagenes:
        partes.append("Reference images attached, in order: " + "; ".join(
            f"image {i} = {r['es']}" for i, r in enumerate(imagenes, 1)) + ".")
    if voces:
        partes.append("Voices attached: " + "; ".join(r["es"] for r in voces) + ".")
    return " ".join(partes)


if __name__ == "__main__":   # prueba manual: python -m flowbot.elenco
    c = cfgmod.cargar()
    print(json.dumps(preparar(c, list(c["guion"]["principales"])), indent=1, ensure_ascii=False))
