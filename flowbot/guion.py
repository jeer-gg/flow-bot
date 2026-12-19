"""Escribe el episodio del día con la API gratis de Gemini y arma los prompts para Veo.

La fórmula de las novelas virales:
  1. GANCHO: se empieza en el momento más fuerte, sin presentar a nadie, con una incógnita.
  2. Bucle abierto: cada escena responde algo pequeño y abre una pregunta más grande.
  3. GIRO: una revelación que cambia lo que el público creía.
  4. CLIFFHANGER: la verdad está a punto de salir... y se corta. Continúa en la parte siguiente.
  5. Historias por partes: cada parte retoma el suspenso anterior y deja uno nuevo.
"""
from __future__ import annotations

import json
import logging
import random
import re

import requests

log = logging.getLogger("flowbot.guion")
API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"


class ErrorGuion(Exception):
    pass


class ErrorClave(ErrorGuion):
    """La clave de Gemini no sirve: no tiene sentido probar otros modelos."""


# ---------- estructura ----------
ROLES = {
    "gancho": "GANCHO: arranca en el momento MÁS fuerte de la historia, a mitad de la acción, sin presentar "
              "a nadie ni dar contexto. Una frase-bomba o pregunta que abre la incógnita principal. "
              "El público tiene que pensar '¿qué pasó aquí?' en el primer segundo.",
    "pista": "PISTA: responde la incógnita solo A MEDIAS y abre una pregunta nueva. Alguien sospecha de alguien.",
    "escalada": "ESCALADA: alguien miente o esconde algo; sube lo que está en juego. Reacción exagerada.",
    "giro": "GIRO: una revelación que cambia lo que el público creía. Nadie se lo esperaba.",
    "cliffhanger": "CLIFFHANGER: alguien está a punto de revelar la gran verdad y SE CORTA a mitad de la frase "
                   "(el diálogo termina en '...'), o aparece alguien inesperado. NUNCA se resuelve.",
    "final": "FINAL: se revela por fin la gran verdad con un giro sorprendente y gracioso; cierra la historia "
             "pero con una última mirada o frase que deje una semilla de algo nuevo.",
}

CAMARA = {
    "gancho": "Open mid-action on an extreme dramatic close-up of a shocked face, fast push-in, intense telenovela mood.",
    "pista": "Medium shot with suspicious side glances between the babies, quick cut to a reaction close-up.",
    "escalada": "Tense handheld feel, quick reaction close-ups, a dramatic gasp.",
    "giro": "Sudden dramatic zoom-in on a stunned face, jaw drop, telenovela-style reveal.",
    "cliffhanger": "Slow dramatic push-in; the baby starts to reveal the secret and freezes mid-sentence, "
                   "everyone gasps, the shot ends abruptly on the frozen shocked faces.",
    "final": "Big dramatic reveal, everyone reacts in exaggerated shock, then one last mischievous look to camera.",
}


def estructura(n: int, final: bool = False) -> list[str]:
    """Rol de cada escena según cuántas escenas alcanzan los créditos."""
    cierre = "final" if final else "cliffhanger"
    base = {1: ["gancho"], 2: ["gancho", cierre], 3: ["gancho", "giro", cierre],
            4: ["gancho", "escalada", "giro", cierre], 5: ["gancho", "pista", "escalada", "giro", cierre]}
    if n in base:
        return base[n]
    return ["gancho", "pista"] + ["escalada"] * (n - 4) + ["giro", cierre]


# ---------- historias por partes ----------
def _como_dict(h) -> dict:
    return h if isinstance(h, dict) else {"titulo": str(h)}


def siguiente_parte(cfg: dict, historial: list) -> dict:
    """Decide si hoy continúa la historia de ayer o empieza una nueva."""
    g = cfg["guion"]
    hist = [_como_dict(h) for h in historial]
    ultimo = hist[-1] if hist else {}
    total = max(1, int(g.get("partes_por_historia", 3)))
    if g.get("serial", True) and ultimo.get("historia") and ultimo.get("parte", total) < total:
        parte = ultimo["parte"] + 1
        return {"historia": ultimo["historia"], "parte": parte, "total": total, "final": parte == total,
                "tropo": ultimo.get("tropo", ""), "resumen": ultimo.get("resumen", ""),
                "cliffhanger": ultimo.get("cliffhanger", ""), "nueva": False}
    tropos = list(g.get("tropos") or [])
    usados = [h.get("tropo") for h in hist[-max(1, len(tropos) - 1):]]
    libres = [t for t in tropos if t not in usados] or tropos
    return {"historia": "", "parte": 1, "total": total if g.get("serial", True) else 1,
            "final": not g.get("serial", True) or total == 1,
            "tropo": random.choice(libres) if libres else "", "resumen": "", "cliffhanger": "", "nueva": True}


def _instrucciones(cfg: dict, n: int, historial: list, plan: dict) -> str:
    g = cfg["guion"]
    nombres = ", ".join(g["personajes"].keys())
    roles = estructura(n, plan["final"])
    pasos = "\n".join(f"  Escena {i + 1} ({r}): {ROLES[r]}" for i, r in enumerate(roles))
    previas = "\n".join(f"- {h.get('historia') or h.get('titulo')}" for h in
                        [_como_dict(x) for x in historial[-30:]]) or "(ninguna todavía)"
    if plan["nueva"]:
        contexto = (f"Empieza una HISTORIA NUEVA de {plan['total']} partes. Esta es la PARTE 1.\n"
                    f"Tropo principal de telenovela: {plan['tropo'] or 'el que más enganche'}.\n"
                    f"No repitas estas historias ya hechas:\n{previas}")
    else:
        contexto = (f"Esta es la PARTE {plan['parte']} de {plan['total']} de la historia \"{plan['historia']}\".\n"
                    f"Lo que pasó antes: {plan['resumen']}\n"
                    f"Quedó en suspenso: {plan['cliffhanger']}\n"
                    "La escena 1 retoma ESE suspenso en el primer segundo (respóndelo a medias o con un giro), "
                    "y enseguida abre una incógnita nueva y más grande.")
        if plan["final"]:
            contexto += "\nEs la ÚLTIMA parte: la gran incógnita se resuelve en la última escena."
    return f"""Eres el guionista de una cuenta viral de "babynovelas": mini telenovelas donde bebés actúan
dramas de telenovela exagerados. El humor sale de que son bebés tomándose todo con dramatismo total.

{contexto}

FÓRMULA (es lo que hace que la gente vea hasta el final y pida la parte 2):
- Bucle abierto: en TODO momento el público tiene al menos una pregunta sin responder.
  Cada escena responde algo pequeño y abre algo más grande.
- Nada de presentaciones ni contexto al principio: se entiende sobre la marcha.
- Cada escena termina en tensión: una mirada, un grito, un "¿quéee?".
- Frases cortas de telenovela, fáciles de recordar y de repetir en comentarios.
- Tropos clásicos llevados al mundo bebé (biberones, chupetes, guardería, pañales, juguetes, la abuela).

Escribe exactamente {n} escenas de 8 segundos, con esta estructura:
{pasos}

Personajes (usa solo estos nombres, exactos): {nombres}.
Diálogos en {g['idioma_dialogos']}, máximo {g['max_palabras_dialogo']} palabras por escena, UN solo personaje habla por escena.
Nada sexual, violento ni vulgar: son bebés.

Responde SOLO con JSON con esta forma:
{{
  "historia": "nombre de la historia (el mismo en todas sus partes)",
  "titulo": "título de esta parte, con gancho",
  "gancho_pantalla": "3 a 6 palabras en MAYÚSCULAS que plantean la incógnita sin resolverla, ej. ¿QUIÉN ES EL PAPÁ?",
  "pregunta_comentarios": "pregunta para que la gente comente su teoría",
  "descripcion": "texto corto para publicar con 2-3 hashtags",
  "resumen": "2 frases de lo que pasó en esta parte",
  "cliffhanger": "qué quedó sin resolver al final",
  "escenas": [
    {{
      "rol": "{roles[0]}",
      "personajes": ["Nombre1", "Nombre2"],
      "habla": "Nombre1",
      "dialogo": "lo que dice",
      "accion": "in English: what happens, setting, emotions (1-2 sentences)"
    }}
  ]
}}"""


def _extraer_json(texto: str) -> dict:
    texto = texto.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", texto, re.S)
    if m:
        texto = m.group(1)
    ini, fin = texto.find("{"), texto.rfind("}")
    if ini == -1 or fin == -1:
        raise ErrorGuion("Gemini no devolvió JSON")
    return json.loads(texto[ini : fin + 1])


def _gancho(texto: str, respaldo: str) -> str:
    t = re.sub(r"\s+", " ", str(texto or "")).strip().strip('"')
    if not t:
        t = respaldo
    palabras = t.split()
    if len(palabras) > 7:
        t = " ".join(palabras[:6]) + "..."
    return t.upper()


def validar_episodio(ep: dict, cfg: dict, n: int, plan: dict | None = None) -> dict:
    personajes = cfg["guion"]["personajes"]
    plan = plan or {"historia": "", "parte": 1, "total": 1, "final": True, "tropo": "", "nueva": True}
    if not isinstance(ep, dict) or not ep.get("titulo") or not isinstance(ep.get("escenas"), list):
        raise ErrorGuion("Falta título o escenas")
    escenas = ep["escenas"][:n]
    if len(escenas) < n:
        raise ErrorGuion(f"Gemini dio {len(escenas)} escenas y se pidieron {n}")
    roles = estructura(n, plan["final"])
    maxp = cfg["guion"]["max_palabras_dialogo"]
    limpias = []
    for i, e in enumerate(escenas, 1):
        nombres = [p for p in (e.get("personajes") or []) if p in personajes]
        habla = e.get("habla") if e.get("habla") in personajes else None
        if habla and habla not in nombres:
            nombres.append(habla)
        if not nombres:
            raise ErrorGuion(f"Escena {i} sin personajes válidos: {e.get('personajes')}")
        accion = str(e.get("accion") or "").strip()
        if not accion:
            raise ErrorGuion(f"Escena {i} sin acción")
        dialogo = re.sub(r"\s+", " ", str(e.get("dialogo") or "")).strip().replace('"', "'")
        palabras = dialogo.split()
        if len(palabras) > maxp:
            dialogo = " ".join(palabras[:maxp]).rstrip(",;") + "..."
        rol = roles[i - 1]  # el rol lo fija la estructura, no Gemini
        if rol == "cliffhanger" and dialogo and not dialogo.endswith("..."):
            # se corta ANTES de revelar: quita la última palabra (suele ser el nombre o la respuesta)
            pal = dialogo.rstrip(".!?¡¿ ").split()
            dialogo = " ".join(pal[:-1] if len(pal) > 2 else pal) + "..."
        limpias.append({"rol": rol, "personajes": nombres, "habla": habla or nombres[0],
                        "dialogo": dialogo, "accion": accion})
    titulo = str(ep["titulo"]).strip()[:120]
    return {
        "historia": (plan["historia"] or str(ep.get("historia") or titulo)).strip()[:120],
        "parte": plan["parte"],
        "total": plan["total"],
        "final": plan["final"],
        "tropo": plan.get("tropo", ""),
        "titulo": titulo,
        "gancho_pantalla": _gancho(ep.get("gancho_pantalla"), titulo),
        "pregunta_comentarios": str(ep.get("pregunta_comentarios") or "").strip()[:200],
        "descripcion": str(ep.get("descripcion") or titulo).strip()[:700],
        "resumen": str(ep.get("resumen") or "").strip()[:500],
        "cliffhanger": "" if plan["final"] else str(ep.get("cliffhanger") or limpias[-1]["dialogo"]).strip()[:300],
        "escenas": limpias,
    }


# palabras que suelen hacer que Veo rechace la escena; en el reintento se suavizan
SUAVIZAR = {
    r"\b(slap|slaps|slapping|hit|hits|hitting|punch\w*|kick\w*|fight\w*|attack\w*)\b": "confronts",
    r"\b(angrily|furious\w*|rage\w*)\b": "dramatically",
    r"\b(cry|cries|crying|sob\w*)\b": "pouts",
    r"\b(blood\w*|wound\w*|injur\w*|hurt\w*)\b": "upset",
    r"\b(kiss\w*)\b": "hugs",
    r"\b(naked|nude|diaper only|bath\w*)\b": "fully dressed",
}


def suavizar(texto: str) -> str:
    for patron, cambio in SUAVIZAR.items():
        texto = re.sub(patron, cambio, texto, flags=re.I)
    return texto


def prompt_veo(escena: dict, cfg: dict, suave: bool = False) -> str:
    """Prompt final para Veo: las fichas de los personajes las ponemos nosotros (no Gemini)
    para que sean idénticas en todas las escenas, y la cámara sale del rol de la escena.
    suave=True: versión más tranquila para reintentar si Flow rechazó la escena."""
    g = cfg["guion"]
    fichas = "; ".join(f"{n} is {g['personajes'][n].strip()}" for n in escena["personajes"])
    accion = suavizar(escena["accion"]) if suave else escena["accion"]
    partes = [g["estilo_visual"].strip(), f"Characters: {fichas}.", f"Scene: {accion}"]
    camara = CAMARA.get(escena.get("rol", ""))
    if camara:
        partes.append(f"Camera: {camara}")
    if escena["dialogo"]:
        corte = " The line is cut off mid-sentence." if escena["dialogo"].endswith("...") else ""
        partes.append(
            f'{escena["habla"]} says in Spanish ({g["idioma_dialogos"]}), lip-synced, clear baby-like voice, '
            f'dramatic telenovela delivery: "{escena["dialogo"]}"{corte}'
        )
    if suave:
        partes.append("Wholesome, playful, family-friendly cartoon comedy tone; all babies fully dressed.")
    partes.append("No subtitles, no text on screen.")
    return " ".join(partes)


def texto_publicacion(ep: dict) -> str:
    parte = f" | Parte {ep['parte']}" if ep.get("total", 1) > 1 else ""
    lineas = [f"{ep['titulo']}{parte}"]
    if ep.get("pregunta_comentarios"):
        lineas.append(ep["pregunta_comentarios"])
    lineas.append(ep["descripcion"])
    if ep.get("total", 1) > 1 and not ep.get("final"):
        lineas.append(f"Parte {ep['parte'] + 1} mañana.")
    return "\n\n".join(lineas)


def _motivo(r: requests.Response) -> str:
    """Explica en corto por qué Google respondió con error (sin repetir la clave)."""
    try:
        err = r.json().get("error", {})
        razones = [d.get("reason") for d in err.get("details", []) if d.get("reason")]
        return f"{r.status_code} {err.get('status', '')} {' '.join(razones)} {err.get('message', '')[:160]}".strip()
    except ValueError:
        return f"{r.status_code} {r.text[:160]}"


def _modelos_disponibles(clave: str, api_base: str | None) -> list[str]:
    """Si los nombres de la config ya no existen, pregunta a Google cuáles hay y elige
    los "flash" más nuevos (los del plan gratis)."""
    base = (api_base or API).split("/models/")[0]
    try:
        r = requests.get(f"{base}/models", headers={"x-goog-api-key": clave}, timeout=30,
                         params={"pageSize": 200})
        if r.status_code in (401, 403):
            r = requests.get(f"{base}/models", timeout=30, params={"pageSize": 200, "key": clave})
        r.raise_for_status()
        modelos = r.json().get("models", [])
    except (requests.RequestException, ValueError) as e:
        log.warning("No pude listar modelos de Gemini: %s", e)
        return []
    nombres = []
    for m in modelos:
        nombre = m.get("name", "").removeprefix("models/")
        if ("generateContent" in m.get("supportedGenerationMethods", []) and "flash" in nombre
                and not re.search(r"image|tts|audio|live|embedding|thinking|exp", nombre)):
            nombres.append(nombre)

    def version(n: str):
        num = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return (float(num.group(1)) if num else 0.0, "lite" not in n, "preview" not in n)
    return sorted(set(nombres), key=version, reverse=True)[:4]


def escribir_episodio(cfg: dict, n: int, historial: list, api_base: str | None = None,
                      plan: dict | None = None) -> dict:
    clave = cfg["secretos"]["gemini_key"]
    if not clave:
        raise ErrorGuion("Falta GEMINI_API_KEY en .env")
    plan = plan or siguiente_parte(cfg, historial)
    cuerpo = {
        "contents": [{"role": "user", "parts": [{"text": _instrucciones(cfg, n, historial, plan)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.0},
    }
    errores = []
    modelos = list(cfg["guion"]["modelos"])
    probados: set[str] = set()
    descubiertos = False
    while modelos:
        modelo = modelos.pop(0)
        if modelo in probados:
            continue
        probados.add(modelo)
        for intento in range(2):
            url = (api_base or API).format(modelo=modelo)
            try:
                r = requests.post(url, json=cuerpo, headers={"x-goog-api-key": clave}, timeout=120)
                if r.status_code in (401, 403):
                    # claves nuevas "AQ." : algunas cuentas solo las aceptan como parámetro ?key=
                    r = requests.post(url, json=cuerpo, params={"key": clave}, timeout=120)
                if r.status_code in (401, 403):
                    raise ErrorClave("Google rechazó la clave de Gemini: " + _motivo(r)
                                     + "\nRevisa que GEMINI_API_KEY esté copiada exacta (sin espacios).")
                if r.status_code in (400, 404):
                    errores.append(f"{modelo}: {r.status_code} {_motivo(r)}")
                    break  # modelo no existe o petición rechazada: pasar al siguiente
                r.raise_for_status()
                datos = r.json()
                texto = "".join(p.get("text", "") for p in datos["candidates"][0]["content"]["parts"])
                ep = validar_episodio(_extraer_json(texto), cfg, n, plan)
                ep["modelo"] = modelo
                return ep
            except (requests.RequestException, KeyError, IndexError, ValueError, ErrorGuion) as e:
                if isinstance(e, ErrorClave):
                    raise
                errores.append(f"{modelo} intento {intento + 1}: {e}")
                log.warning("Gemini %s falló: %s", modelo, e)
        if not modelos and not descubiertos:
            descubiertos = True
            nuevos = [m for m in _modelos_disponibles(clave, api_base) if m not in probados]
            if nuevos:
                log.info("Probando modelos que ofrece Google ahora: %s", ", ".join(nuevos))
                modelos.extend(nuevos)
    raise ErrorGuion("Ningún modelo de Gemini funcionó:\n" + "\n".join(errores[-6:]))
