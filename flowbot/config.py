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


def claves_gemini(con_nombre: bool = False) -> list:
    """Todas las claves de Gemini de los secretos (GEMINI_API_KEY, GEMINI_API_KEY_PAGO, GEMINI_API_KEY_1 …).
    Primero las gratis y al final las de pago: el guion gasta primero las gratis y las fotos (que no tienen
    nivel gratis) prueban primero las de pago (elenco las recorre al revés)."""
    nombres = sorted((n for n in os.environ if re.fullmatch(r"GEMINI_(API_)?KEY\w*", n)),
                     key=lambda n: ("PAGO" in n, len(n), n))
    vistas, salida = set(), []
    for n in nombres:
        raw = re.sub(r"\\[nrt]", " ", os.environ.get(n, "")).replace("\ufeff", "").replace("\u200b", "")
        for x in re.split(r"[\s,;]+", raw):
            x = x.strip("\"'[]")
            if x and x not in vistas:
                vistas.add(x)
                salida.append((n, x) if con_nombre else x)
    return salida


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
    """Las cuentas con sesión iniciada (la 1 siempre), en orden. En la novela de una cuenta, solo esa."""
    if cfg.get("_solo_cuenta"):
        return [int(cfg["_solo_cuenta"])]
    return [k for k in range(1, cuentas(cfg) + 1)
            if k == 1 or Path(os.path.expanduser(perfil_de(cfg, k))).exists()]


def novelas_activas(cfg: dict) -> bool:
    return bool((cfg.get("novelas") or {}).get("activo")) and not cfg.get("_solo_cuenta")


def carpeta_global(cfg: dict) -> Path:
    """Lo que comparten todas las novelas: notas de Telegram, tendencias, candado, offset de Telegram."""
    return Path(os.path.expanduser(str(cfg["carpetas"].get("global") or cfg["carpetas"]["salida"])))


def _actores_en_marcha(base: Path, temporada: str, validos: set) -> set:
    """Personajes de la biblia y del episodio a medias de la temporada que ya estaba en marcha."""
    import json
    ya: set = set()
    for b in (base / "c1" / "biblia" / f"{temporada}.json", base / "biblia" / f"{temporada}.json"):
        try:
            for t in json.loads(b.read_text(encoding="utf-8")).get("temporadas") or []:
                ya |= set((t.get("personajes") or {}).keys())
                for cap in t.get("capitulos") or []:
                    ya |= set(cap.get("personajes") or [])
            break
        except (OSError, ValueError, AttributeError):
            continue
    for carpeta in (base / "c1", base):
        if not carpeta.is_dir():
            continue
        for d in carpeta.iterdir():
            e_ruta = d / "estado.json"
            if d.is_dir() and d.name[:4].isdigit() and e_ruta.exists():
                try:
                    e = json.loads(e_ruta.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                if e.get("episodio") and not e.get("enviado"):
                    for esc in e["episodio"].get("escenas") or []:
                        ya |= set(esc.get("personajes") or [])
    return ya & validos


def mundo_de(cfg: dict, k: int) -> tuple[str, dict]:
    """El mundo (elenco nuevo, p. ej. perritos) que le toca a la cuenta k, o ("", {}) si sigue con los actores.
    novelas.mundos.<nombre>.cuentas dice cuándo cambia: "ya" (lo que esté a medias se aparta) o "al_terminar"
    (primero termina el episodio que tiene en marcha)."""
    base = Path(os.path.expanduser(str(cfg["carpetas"]["salida"]))) / f"c{k}"
    for nombre, m in ((cfg.get("novelas") or {}).get("mundos") or {}).items():
        cuando = {int(a): str(b) for a, b in (m.get("cuentas") or {}).items()}.get(k)
        if cuando == "ya" or (cuando == "al_terminar"
                              and not _termina_antes(base, str(m["temporada"]),
                                                     int((cfg.get("novelas") or {}).get("dias_maximos", 10)))):
            return str(nombre), m
    return "", {}


def _termina_antes(base: Path, temporada: str, dias: int) -> bool:
    """¿El último episodio de esta cuenta es del mundo anterior y sigue a medias? (los más viejos que
    quedaron sin terminar detrás de él no cuentan)."""
    import datetime as dt
    import json
    if not base.is_dir():
        # antes de separar las novelas por cuenta: la 1 hereda el episodio a medias (main._migrar_a_novelas)
        return False
    for d in sorted((x for x in base.iterdir() if x.is_dir() and x.name[:4].isdigit()), reverse=True):
        try:
            e = json.loads((d / "estado.json").read_text(encoding="utf-8"))
            viejo = (dt.date.today() - dt.date.fromisoformat(d.name[:10])).days > dias
        except (OSError, ValueError):
            continue
        if not e.get("episodio"):
            continue
        del_mundo = str(e["episodio"].get("temporada", "")).startswith(temporada)
        return not (del_mundo or e.get("enviado") or e.get("omitido") or viejo)
    return False


def con_novela(cfg: dict, k: int) -> dict:
    """La configuración de la novela de la cuenta k: su carpeta, su temporada (biblia y fotos propias),
    su elenco, sus tramas y solo esa cuenta de Flow."""
    import copy
    c = copy.deepcopy(cfg)
    nov = cfg.get("novelas") or {}
    base = Path(os.path.expanduser(str(cfg["carpetas"]["salida"])))
    c["carpetas"]["global"] = str(base)
    c["carpetas"]["salida"] = str(base / f"c{k}")
    c["_solo_cuenta"] = k
    c["_novela"] = k
    g = c["guion"]
    mundo, m = mundo_de(cfg, k)
    if mundo:   # elenco, estilo y reglas de otro mundo (perritos): nada se mezcla con los actores de antes
        c["_mundo"] = mundo
        g.update(copy.deepcopy(m.get("guion") or {}))
        g["temporada"] = f"{m['temporada']}-c{k}"
        n = {int(a): b for a, b in (m.get("novelas") or {}).items()}.get(k) or {}
        nombres = [x for x in n.get("elenco") or [] if x in g["personajes"]] or list(g["personajes"])[:4]
        for clave in ("personajes", "voces", "voces_flow", "perfiles"):
            g[clave] = {x: v for x, v in (g.get(clave) or {}).items() if x in nombres}
        g["cachorros"] = [x for x in g.get("cachorros") or [] if x in nombres]
        g["principales"] = [x for x in nombres if x not in g["cachorros"]]
        g["tropos"] = list(n.get("tropos") or [])
        if n.get("historia"):
            g["tema"] = f"{g.get('tema', '').strip()} HISTORIA DE ESTA NOVELA: {n['historia'].strip()}"
        c["creditos"]["maximo_escenas"] = int(nov.get("escenas_por_episodio", c["creditos"]["maximo_escenas"]))
        return c
    if k != 1:   # la cuenta 1 sigue con la temporada que ya estaba en marcha
        g["temporada"] = f"{g.get('temporada', 't')}-c{k}"
    elencos = {int(a): list(b) for a, b in (nov.get("elencos") or {}).items()}
    # la novela que ya estaba en marcha (cuenta 1) se queda con todos los actores que ya salen en ella
    ya = _actores_en_marcha(base, str(cfg["guion"].get("temporada", "t")), set(cfg["guion"]["personajes"]))
    for otra in elencos:
        elencos[otra] = [n for n in elencos[otra] if n not in ya] if otra != 1 else elencos[otra] + sorted(ya - set(elencos[otra]))
    nombres = [n for n in elencos.get(k, []) if n in g["personajes"]]
    if not nombres:   # sin elenco escrito: se reparten los actores entre las cuentas
        todos = list(g["personajes"])
        n_c = max(1, cuentas(cfg))
        nombres = todos[(k - 1) % n_c::n_c]
    for clave in ("personajes", "voces", "voces_flow", "perfiles"):
        if isinstance(g.get(clave), dict):
            g[clave] = {n: v for n, v in g[clave].items() if n in nombres}
    if isinstance(g.get("principales"), list):
        g["principales"] = [n for n in g["principales"] if n in nombres] or nombres[:3]
    tropos = list(g.get("tropos") or [])
    if tropos and k != 1:   # cada novela empieza por tramas distintas (todas siguen disponibles)
        rot = (k - 1) * max(1, len(tropos) // 4)
        g["tropos"] = tropos[rot:] + tropos[:rot]
    c["creditos"]["maximo_escenas"] = int(nov.get("escenas_por_episodio", c["creditos"]["maximo_escenas"]))
    return c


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
