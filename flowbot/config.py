"""Carga y valida la configuración (config.yaml + .env)."""
from __future__ import annotations

import copy
import os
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
    cfg["navegador"]["perfil"] = _ruta(cfg["navegador"]["perfil"])
    cfg["carpetas"]["salida"] = _ruta(cfg["carpetas"]["salida"])
    if cfg["montaje"].get("musica"):
        cfg["montaje"]["musica"] = _ruta(cfg["montaje"]["musica"])
    validar(cfg)
    return cfg


def escenas_por_dia(cfg: dict) -> int:
    c = cfg["creditos"]
    costo = c["costo_por_clip"] * max(1, int(cfg["flow"]["salidas_por_prompt"]))
    return max(0, min(int(c["maximo_escenas"]), int(c["diarios"]) // costo))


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
    if cfg["montaje"].get("musica") and not Path(cfg["montaje"]["musica"]).exists():
        errores.append(f"no existe la música: {cfg['montaje']['musica']}")
    if not errores and escenas_por_dia(cfg) == 0:
        errores.append("con esos créditos no alcanza ni para una escena")
    if errores:
        raise ErrorConfig("Errores en config.yaml:\n- " + "\n- ".join(errores))


def faltan_secretos(cfg: dict, necesarios=("telegram_token", "telegram_chat", "gemini_key")) -> list[str]:
    nombres = {
        "telegram_token": "TELEGRAM_BOT_TOKEN",
        "telegram_chat": "TELEGRAM_CHAT_ID",
        "gemini_key": "GEMINI_API_KEY",
    }
    return [nombres[n] for n in necesarios if not cfg["secretos"].get(n)]
