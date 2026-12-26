"""Carga y valida la configuración (config.yaml + .env)."""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parent.parent
EJEMPLO = RAIZ / "config.example.yaml"
REEMPLAZAR = {"personajes", "voces", "perfiles", "principales", "tropos"}


class ErrorConfig(Exception):
    pass


def _fusionar(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        # los personajes se reemplazan completos: no mezclar con los de ejemplo
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in REEMPLAZAR:
            out[k] = _fusionar(out[k], v)
        else:
            out[k] = v
    return out


def cargar_env(ruta: Path) -> None:
    """Lee un .env simple (CLAVE=valor) sin pisar variables ya definidas."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        k, v = linea.split("=", 1)
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k.strip(), v)


def _ruta(p: str) -> str:
    return str(Path(os.path.expanduser(p)).resolve()) if p else p


def cargar(ruta_config: str | None = None, ruta_env: str | None = None) -> dict:
    base = yaml.safe_load(EJEMPLO.read_text(encoding="utf-8"))
    ruta = Path(ruta_config) if ruta_config else RAIZ / "config.yaml"
    usuario = {}
    if ruta.exists():
        usuario = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    cfg = _fusionar(base, usuario)
    cargar_env(Path(ruta_env) if ruta_env else RAIZ / ".env")
    cfg["secretos"] = {
        "telegram_token": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        "telegram_chat": os.environ.get("TELEGRAM_CHAT_ID", ""),
        "gemini_key": os.environ.get("GEMINI_API_KEY", ""),
    }
    # varias claves de Gemini, igual que explicativos-bot: en GEMINI_API_KEY separadas por coma, espacio
    # o salto de línea, en el orden en que se prueban (ej.: la gratis, luego la de pago).
    # GEMINI_API_KEY_PAGO (opcional) se agrega al final.
    cfg["secretos"]["gemini_keys"] = claves_gemini()
    cfg["secretos"]["gemini_key"] = (cfg["secretos"]["gemini_keys"] or [""])[0]
    cfg["navegador"]["perfil"] = _ruta(cfg["navegador"]["perfil"])
    cfg["carpetas"]["salida"] = _ruta(cfg["carpetas"]["salida"])
    if cfg["montaje"].get("musica") and cfg["montaje"]["musica"] != "auto":
        cfg["montaje"]["musica"] = _ruta(cfg["montaje"]["musica"])
    validar(cfg)
    k = int(os.environ.get("FLOWBOT_CUENTA") or 1)   # login/sesion/explorar de otra cuenta de Google
    return con_cuenta(cfg, k) if k > 1 else cfg


def escenas_por_dia(cfg: dict) -> int:
    c = cfg["creditos"]
    costo = c["costo_por_clip"] * max(1, int(cfg["flow"]["salidas_por_prompt"]))
    # los créditos de todas las cuentas con sesión (cuenta 1 + cuenta 2...) se suman
    # (cada cuenta paga sus clips por separado: con Omni a 24, 50 créditos dan 2 por cuenta y sobran 2)
    return max(0, min(int(c["maximo_escenas"]), (int(c["diarios"]) // costo) * len(cuentas_activas(cfg))))


def validar(cfg: dict) -> None:
    errores = []
    c = cfg["creditos"]
    for k in ("diarios", "costo_por_clip", "maximo_escenas"):
        if not isinstance(c.get(k), int) or c[k] <= 0:
            errores.append(f"creditos.{k} debe ser un número entero mayor que 0")
    f = cfg["flow"]
    if f.get("formato") not in ("9:16", "16:9", "1:1"):
        errores.append("flow.formato debe ser 9:16, 16:9 o 1:1")
    if f.get("salidas_por_prompt") not in (1, 2, 3, 4):
        errores.append("flow.salidas_por_prompt debe ser 1, 2, 3 o 4")
    p = f.get("pausa_entre_clips")
    if not (isinstance(p, list) and len(p) == 2 and 0 <= p[0] <= p[1]):
        errores.append("flow.pausa_entre_clips debe ser [minimo, maximo]")
    g = cfg["guion"]
    if not g.get("personajes"):
        errores.append("guion.personajes no puede estar vacío")
    else:
        raros = [n for n in (g.get("principales") or []) if n not in g["personajes"]]
        if raros:
            errores.append(f"guion.principales tiene nombres que no están en personajes: {raros}")
    if not isinstance(g.get("partes_por_historia", 3), int) or g.get("partes_por_historia", 3) < 1:
        errores.append("guion.partes_por_historia debe ser un entero de 1 en adelante")
    if not isinstance(g.get("tropos", []), list):
        errores.append("guion.tropos debe ser una lista")
    if not g.get("modelos"):
        errores.append("guion.modelos no puede estar vacío")
    if cfg["montaje"].get("musica") not in (None, "", "auto") and not Path(cfg["montaje"]["musica"]).exists():
        errores.append(f"no existe la música: {cfg['montaje']['musica']}")
    if not errores and escenas_por_dia(cfg) == 0:
        errores.append("con esos créditos no alcanza ni para una escena")
    if errores:
        raise ErrorConfig("Errores en config.yaml:\n- " + "\n- ".join(errores))


def claves_gemini() -> list[str]:
    raw = os.environ.get("GEMINI_API_KEY", "") + " " + os.environ.get("GEMINI_API_KEY_PAGO", "")
    raw = re.sub(r"\\[nrt]", " ", raw).replace("\ufeff", "").replace("\u200b", "")
    return list(dict.fromkeys(x.strip("\"'[]") for x in re.split(r"[\s,;]+", raw) if x.strip("\"'[]")))


def faltan_secretos(cfg: dict, necesarios=("telegram_token", "telegram_chat", "gemini_key")) -> list[str]:
    nombres = {
        "telegram_token": "TELEGRAM_BOT_TOKEN",
        "telegram_chat": "TELEGRAM_CHAT_ID",
        "gemini_key": "GEMINI_API_KEY",
    }
    return [nombres[n] for n in necesarios if not cfg["secretos"].get(n)]


# ---------- varias cuentas de Google (cada una con su perfil de Chrome y su sesión abierta) ----------
MAX_CUENTAS = 10


def cuentas(cfg: dict) -> int:
    """Cuántas cuentas usar. "auto": la 1 más cada cuenta a la que ya le iniciaste sesión (su perfil existe)."""
    valor = (cfg.get("flow") or {}).get("cuentas", "auto")
    if str(valor).strip().lower() == "auto":
        # la cuenta más alta (hasta 10) a la que se le inició sesión; si falta alguna en medio, se salta sola
        return max([1] + [k for k in range(2, MAX_CUENTAS + 1)
                          if Path(os.path.expanduser(perfil_de(cfg, k))).exists()])
    return max(1, int(valor or 1))


def cuentas_activas(cfg: dict) -> list[int]:
    """Las cuentas con sesión iniciada (la 1 siempre), en orden."""
    return [k for k in range(1, cuentas(cfg) + 1)
            if k == 1 or Path(os.path.expanduser(perfil_de(cfg, k))).exists()]


def perfil_de(cfg: dict, k: int) -> str:
    base = cfg["navegador"].get("_perfil_base") or cfg["navegador"]["perfil"]
    return base if k <= 1 else f"{base}-{k}"


def con_cuenta(cfg: dict, k: int) -> dict:
    """La misma configuración, pero con el perfil de Chrome de la cuenta k (1 = la de siempre)."""
    import copy
    c = copy.deepcopy(cfg)
    c["navegador"]["_perfil_base"] = cfg["navegador"].get("_perfil_base") or cfg["navegador"]["perfil"]
    c["navegador"]["perfil"] = perfil_de(cfg, k)
    c["_cuenta"] = k
    return c
