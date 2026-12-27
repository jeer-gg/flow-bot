"""Varias claves de Gemini con el mismo sistema que explicativos-bot (bot/gemini_claves.py):

- todas las claves del secreto GEMINI_API_KEY (separadas por coma, espacio o renglón) y los demás secretos
  GEMINI_API_KEY_*; se prueban en orden y se salta a la siguiente cuando una falla;
- cada fallo se clasifica (clave inválida, facturación, cuota diaria, cuota por minuto, gasto, servicio caído);
- la clave que falla queda bloqueada para ese uso el tiempo justo: la inválida hasta que la cambies (para todos
  los usos), la cuota diaria hasta la medianoche del Pacífico (cuando Google la renueva), la de por minuto con
  esperas que crecen (1, 2, 4, 8, 15 min), respetando el Retry-After de Google;
- los bloqueos se guardan entre corridas (gemini_cuotas.json, con huellas: nunca la clave);
- un diagnóstico por clave ("Clave 2: cuota diaria; espera 5 h") va a Actions y a Telegram, sin repetirse.

Los usos ("ámbitos") van por modelo: texto:<modelo> para guion/supervisor y imagen:<modelo> para las fotos."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("flowbot.gemini")

AUTH = "credencial"          # ámbito compartido: una clave inválida no sirve para nada
AVISO_REPETIDO = 1800        # el mismo diagnóstico no se repite en Telegram antes de 30 min
_avisados: dict[str, float] = {}


def claves() -> list[str]:
    from .config import claves_gemini
    return claves_gemini()


def _archivo() -> Path:
    if os.environ.get("FLOWBOT_GEMINI_CUOTAS"):
        return Path(os.environ["FLOWBOT_GEMINI_CUOTAS"])
    base = Path(os.path.expanduser(os.environ.get("FLOWBOT_HOME") or "~/.flowbot"))
    return base / "gemini_cuotas.json"


def _huella(clave: str, ambito: str) -> str:
    return hashlib.sha256((clave + "\0" + ambito).encode()).hexdigest()


def _leer() -> dict:
    try:
        datos = json.loads(_archivo().read_text())
        return {k: v for k, v in datos.items() if float(v.get("hasta", 0)) > time.time()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _escribir(datos: dict) -> None:
    try:
        a = _archivo()
        a.parent.mkdir(parents=True, exist_ok=True)
        tmp = a.with_suffix(".tmp")
        tmp.write_text(json.dumps(datos))
        tmp.replace(a)
    except OSError:
        log.warning("Gemini: no pude guardar el estado de cuotas")


def bloqueo(clave: str, ambito: str) -> dict | None:
    """El bloqueo vigente de esa clave para ese uso (o por clave inválida), o None."""
    datos = _leer()
    vigentes = [datos[h] for h in (_huella(clave, ambito), _huella(clave, AUTH)) if h in datos]
    return max(vigentes, key=lambda v: v["hasta"], default=None)


def motivo(r) -> str:
    codigo = r.status_code
    cuerpo = (r.text or "").lower()
    if any(s in cuerpo for s in ("api_key_invalid", "api key not valid", "invalid api key", "api_key_expired",
                                 "api key expired")):
        codigo_g = "API_KEY_EXPIRED" if "expired" in cuerpo else "API_KEY_INVALID"
        return f"credencial inválida o vencida ({codigo_g})"
    if any(s in cuerpo for s in ("billing_disabled", "billing_not_enabled", "billing is not enabled",
                                 "enable billing", "billing account is disabled")):
        return "facturación no habilitada"
    if codigo == 402:
        return "límite de gasto o saldo (HTTP 402)"
    if codigo == 429:
        if any(x in cuerpo for x in ("spend cap", "spending limit", "prepay", "insufficient balance",
                                     "billing limit", "spend_cap")):
            return "límite de gasto o saldo (HTTP 429)"
        if "limit: 0" in cuerpo or "limit:0" in cuerpo:
            return "sin cuota para este modelo en el plan gratis (HTTP 429)"
        if any(x in cuerpo for x in ("perday", "per_day", "per day", "daily limit", "daily quota",
                                     "requestsperday", "tokensperday")):
            return "cuota diaria (HTTP 429)"
        if any(x in cuerpo for x in ("perminute", "per_minute", "per minute", "rpm", "tpm")):
            return "cuota por minuto (HTTP 429)"
        return "límite de solicitudes (HTTP 429)"
    if codigo == 401:
        return "autenticación rechazada (HTTP 401)"
    if codigo == 403:
        return "acceso denegado (HTTP 403)"
    if codigo == 404:
        return "modelo no disponible (HTTP 404)"
    if codigo >= 500:
        return f"fallo del servicio (HTTP {codigo})"
    return f"solicitud rechazada (HTTP {codigo})"


def _hasta_medianoche_pacifico() -> float:
    ahora = datetime.now(ZoneInfo("America/Los_Angeles"))
    manana = (ahora + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (manana.astimezone(timezone.utc) - ahora.astimezone(timezone.utc)).total_seconds() + 5


def _espera(r, mot: str, fallos: int) -> float:
    segundos = []
    valor = (getattr(r, "headers", None) or {}).get("Retry-After")
    if valor:
        try:
            segundos.append(float(valor))
        except ValueError:
            try:
                segundos.append((parsedate_to_datetime(valor) - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError):
                pass
    try:
        for d in r.json().get("error", {}).get("details", []):
            v = d.get("retryDelay", "")
            if isinstance(v, str) and re.fullmatch(r"\d+(?:\.\d+)?s", v):
                segundos.append(float(v[:-1]))
    except (ValueError, AttributeError, TypeError):
        pass
    minimo = max([v for v in segundos if math.isfinite(v) and v >= 0], default=0) + 2
    if "diaria" in mot or "plan gratis" in mot:
        return max(minimo, _hasta_medianoche_pacifico())
    if "gasto" in mot or "facturación" in mot:
        return max(minimo, 3600)
    if r.status_code in (400, 402, 403, 404):
        return max(minimo, 3600)
    return max(minimo, min(900, 60 * 2 ** min(fallos - 1, 4))) + random.uniform(2, 8)


def _es_clave_mala(mot: str) -> bool:
    return "credencial inválida" in mot or "autenticación rechazada" in mot


def registrar(clave: str, ambito: str, r=None, error: Exception | None = None) -> str:
    """Anota cómo le fue a la clave. Devuelve el motivo del fallo ('' si salió bien)."""
    datos = _leer()
    h = _huella(clave, ambito)
    if r is not None and 200 <= r.status_code < 300:
        datos.pop(h, None)
        _escribir(datos)
        return ""
    fallos = int(datos.get(h, {}).get("fallos", 0)) + 1
    if r is None:
        mot = "error de conexión o tiempo de espera"
        espera = min(900, 60 * 2 ** min(fallos - 1, 4))
    else:
        mot = motivo(r)
        espera = _espera(r, mot, fallos)
        if r.status_code == 400 and mot.startswith("solicitud rechazada"):
            return mot   # la petición estaba mal: cambiar de clave no lo arregla, no se bloquea
    datos[h] = {"hasta": time.time() + espera, "motivo": mot, "fallos": fallos}
    if _es_clave_mala(mot):   # inválida: fuera para todos los usos hasta que la cambies
        datos[_huella(clave, AUTH)] = {"hasta": time.time() + 100 * 365 * 86400, "motivo": mot, "fallos": fallos}
    _escribir(datos)
    return mot


def disponibles(ambito: str, lista: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(claves que se pueden usar ahora para ese uso, renglones de diagnóstico de las bloqueadas)."""
    todas = claves()
    lista = todas if lista is None else lista
    libres, estados = [], []
    for c in lista:
        b = bloqueo(c, ambito)
        i = todas.index(c) + 1 if c in todas else "?"
        if not b:
            libres.append(c)
        elif _es_clave_mala(b["motivo"]):
            estados.append(f"Clave {i} de {len(todas)} (termina en {c[-4:]}): {b['motivo']}; sustitúyela.")
        else:
            estados.append(f"Clave {i} de {len(todas)} (termina en {c[-4:]}): {b['motivo']} "
                           f"(espera {_tiempo(b['hasta'] - time.time())}).")
    return libres, estados


def estado_clave(clave: str, ambito: str) -> str:
    todas = claves()
    i = todas.index(clave) + 1 if clave in todas else "?"
    b = bloqueo(clave, ambito)
    if not b:
        return f"Clave {i} de {len(todas)} (termina en {clave[-4:]}): disponible."
    if _es_clave_mala(b["motivo"]):
        return f"Clave {i} de {len(todas)} (termina en {clave[-4:]}): {b['motivo']}; sustitúyela."
    return f"Clave {i} de {len(todas)} (termina en {clave[-4:]}): {b['motivo']}; espera {_tiempo(b['hasta'] - time.time())}."


def _tiempo(s: float) -> str:
    s = max(1, int(s))
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    if s >= 60:
        return f"{s // 60} min"
    return f"{s} s"


def avisar(cfg: dict | None, ambito: str, renglones: list[str], cierre: str) -> None:
    """Diagnóstico por clave a Actions y a Telegram (sin repetir el mismo antes de 30 min)."""
    texto = f"flow-bot: Gemini ({ambito}): {len(claves())} claves.\n" + "\n".join(renglones) + "\n" + cierre
    log.warning(texto.replace("\n", " | "))
    firma = re.sub(r"espera [^.;)]+", "", texto)
    ahora = time.monotonic()
    if ahora - _avisados.get(firma, -math.inf) < AVISO_REPETIDO or not cfg:
        return
    _avisados[firma] = ahora
    try:
        from .main import _telegram
        _telegram(cfg).avisar(texto)
    except Exception:  # noqa: BLE001
        log.info("Gemini: no pude mandar el diagnóstico a Telegram")
