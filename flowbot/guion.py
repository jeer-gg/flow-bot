"""Escribe el episodio del día con la API gratis de Gemini y arma los prompts para Veo."""
from __future__ import annotations

import json
import logging
import re

import requests

log = logging.getLogger("flowbot.guion")
API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"


class ErrorGuion(Exception):
    pass


def _instrucciones(cfg: dict, n: int, historial: list[str]) -> str:
    g = cfg["guion"]
    nombres = ", ".join(g["personajes"].keys())
    previos = "\n".join(f"- {t}" for t in historial[-20:]) or "(ninguno todavía)"
    return f"""Eres guionista de "babynovelas": mini telenovelas virales donde bebés actúan dramas
exagerados (celos, traiciones, chismes, herencias, embarazos falsos de muñecas, etc.) en tono de comedia.

Escribe UN episodio nuevo de exactamente {n} escenas. Cada escena dura 8 segundos.
Personajes disponibles (usa solo estos nombres, exactos): {nombres}.
Los diálogos van en {g['idioma_dialogos']}, cortos y con gancho, máximo {g['max_palabras_dialogo']} palabras por escena,
y los dice UN solo personaje por escena.
La escena 1 debe enganchar en el primer segundo. La última termina en suspenso o en un giro.
Nada sexual, violento ni de lenguaje vulgar: son bebés.

No repitas estas historias ya hechas:
{previos}

Responde SOLO con JSON con esta forma:
{{
  "titulo": "título corto del episodio",
  "descripcion": "texto para publicar con 2-3 hashtags",
  "escenas": [
    {{
      "personajes": ["Nombre1", "Nombre2"],
      "habla": "Nombre1",
      "dialogo": "lo que dice",
      "accion": "in English: what happens, setting, camera shot, emotions (1-2 sentences)"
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


def validar_episodio(ep: dict, cfg: dict, n: int) -> dict:
    personajes = cfg["guion"]["personajes"]
    if not isinstance(ep, dict) or not ep.get("titulo") or not isinstance(ep.get("escenas"), list):
        raise ErrorGuion("Falta título o escenas")
    escenas = ep["escenas"][:n]
    if len(escenas) < n:
        raise ErrorGuion(f"Gemini dio {len(escenas)} escenas y se pidieron {n}")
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
        maxp = cfg["guion"]["max_palabras_dialogo"]
        if len(palabras) > maxp:
            dialogo = " ".join(palabras[:maxp]).rstrip(",;") + "..."
        limpias.append({"personajes": nombres, "habla": habla or nombres[0], "dialogo": dialogo, "accion": accion})
    return {
        "titulo": str(ep["titulo"]).strip()[:120],
        "descripcion": str(ep.get("descripcion") or ep["titulo"]).strip()[:900],
        "escenas": limpias,
    }


def prompt_veo(escena: dict, cfg: dict) -> str:
    """Prompt final para Veo: las descripciones de los personajes las ponemos nosotros
    (no Gemini) para que sean idénticas en todas las escenas."""
    g = cfg["guion"]
    fichas = "; ".join(f"{n} is {g['personajes'][n].strip()}" for n in escena["personajes"])
    partes = [g["estilo_visual"].strip(), f"Characters: {fichas}.", f"Scene: {escena['accion']}"]
    if escena["dialogo"]:
        partes.append(
            f'{escena["habla"]} says in Spanish ({g["idioma_dialogos"]}), lip-synced, clear baby-like voice: '
            f'"{escena["dialogo"]}"'
        )
    partes.append("No subtitles, no text on screen.")
    return " ".join(partes)


def escribir_episodio(cfg: dict, n: int, historial: list[str], api_base: str | None = None) -> dict:
    clave = cfg["secretos"]["gemini_key"]
    if not clave:
        raise ErrorGuion("Falta GEMINI_API_KEY en .env")
    cuerpo = {
        "contents": [{"role": "user", "parts": [{"text": _instrucciones(cfg, n, historial)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.0},
    }
    errores = []
    for modelo in cfg["guion"]["modelos"]:
        for intento in range(2):
            url = (api_base or API).format(modelo=modelo)
            try:
                r = requests.post(url, json=cuerpo, headers={"x-goog-api-key": clave}, timeout=120)
                if r.status_code in (400, 404):
                    errores.append(f"{modelo}: {r.status_code} {r.text[:200]}")
                    break  # modelo no existe o petición rechazada: pasar al siguiente
                r.raise_for_status()
                datos = r.json()
                texto = "".join(
                    p.get("text", "") for p in datos["candidates"][0]["content"]["parts"]
                )
                ep = validar_episodio(_extraer_json(texto), cfg, n)
                ep["modelo"] = modelo
                return ep
            except (requests.RequestException, KeyError, IndexError, ValueError, ErrorGuion) as e:
                errores.append(f"{modelo} intento {intento + 1}: {e}")
                log.warning("Gemini %s falló: %s", modelo, e)
    raise ErrorGuion("Ningún modelo de Gemini funcionó:\n" + "\n".join(errores[-6:]))
