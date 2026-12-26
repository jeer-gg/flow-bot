"""Acción probar_gemini: prueba cada clave de Gemini de los secretos (texto y fotos) y manda por Telegram
cuál sirve para qué. No usa Flow ni el Android. La foto de prueba es una sola imagen pequeña por clave
(en una clave de pago cuesta unos centavos de dólar). Nunca muestra la clave: solo el nombre del secreto
y sus 4 últimos caracteres."""
from __future__ import annotations

import logging
import os

import requests

from . import config as cfgmod
from . import elenco

log = logging.getLogger("flowbot.probar_gemini")

TEXTO = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash-preview"]
MOTIVOS = {400: "petición rechazada (clave mal pegada o de otro servicio)",
           401: "clave inválida (mal copiada, borrada o vencida)",
           403: "sin permiso (API de Gemini no activada en ese proyecto o clave restringida)",
           404: "modelo no disponible para esa clave",
           429: "sin cuota (en fotos: el proyecto no tiene la facturación activada)"}


def _texto(clave: str, api: str) -> str:
    ultimo = 0
    for modelo in TEXTO:
        try:
            r = requests.post(f"{api}/v1beta/models/{modelo}:generateContent", params={"key": clave}, timeout=60,
                              json={"contents": [{"parts": [{"text": "Responde solo: ok"}]}]})
        except requests.RequestException as e:
            return f"error de red ({str(e)[:60]})"
        if r.status_code == 200:
            return "sirve"
        ultimo = r.status_code
        if ultimo in (400, 401, 403):
            break
    return f"no sirve: HTTP {ultimo}, {MOTIVOS.get(ultimo, 'error')}"


def _foto(clave: str, api: str) -> str:
    codigos = []
    for modelo in elenco._modelos(clave, api):
        try:
            elenco._generar(clave, modelo, "A small red apple on a white table. No text.", api)
            return f"sirve ({modelo})"
        except Exception as e:  # noqa: BLE001
            txt = str(e)
            cod = int(txt.split("HTTP ")[1][:3]) if "HTTP " in txt else 0
            codigos.append(cod)
            if cod in (400, 401, 403):
                break
    cod = next((c for c in (401, 403, 400, 429) if c in codigos), codigos[-1] if codigos else 0)
    return f"no sirve: HTTP {cod}, {MOTIVOS.get(cod, 'error')}"


def correr(cfg: dict) -> int:
    from .main import _telegram

    api = (os.environ.get("FLOWBOT_GEMINI_API") or elenco.API).split("/v1beta")[0]
    claves = cfgmod.claves_gemini(con_nombre=True)
    lineas = [f"flow-bot: prueba de claves de Gemini ({len(claves)} encontradas en los secretos)"]
    fotos_ok = 0
    for nombre, clave in claves:
        t, f = _texto(clave, api), _foto(clave, api)
        fotos_ok += f.startswith("sirve")
        lineas.append(f"\n{nombre} (termina en {clave[-4:]}):\n- guion: {t}\n- fotos: {f}")
    if not claves:
        lineas.append("\nNo encontré ninguna. Nombres que lee el bot: GEMINI_API_KEY, GEMINI_API_KEY_PAGO, "
                      "GEMINI_API_KEY_1 a GEMINI_API_KEY_8, GEMINI_API_KEY_PAGO_1 a GEMINI_API_KEY_PAGO_4.")
    lineas.append("\nFotos del elenco: " + ("listo, al menos una clave las puede hacer." if fotos_ok else
                  "ninguna clave puede hacerlas. Hace falta una clave de un proyecto con facturación activada."))
    texto = "\n".join(lineas)
    print(texto)
    try:
        _telegram(cfg).avisar(texto)
    except Exception as e:  # noqa: BLE001
        log.warning("No pude mandar el resultado a Telegram: %s", e)
    return 0
