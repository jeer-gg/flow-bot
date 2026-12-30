"""Biblia de la temporada: el plan completo de la novela, escrito UNA vez, que cada capítulo sigue.

Sin esto cada 2-3 episodios se elegía una trama nueva y se sentía como capítulos sueltos. Con la biblia:
- un conflicto central para toda la temporada (premisa: protagonista + objetivo + obstáculo + gancho),
- cada personaje con lo que quiere, su secreto y su relación con los demás,
- 3-4 escenarios fijos que se repiten (el público los reconoce),
- la lista de capítulos (una línea cada uno) con un giro cada 3-5 capítulos,
- y el "libro de continuidad": lo que ya pasó en cada capítulo (sale del historial).
Cuando se acaban los capítulos se escribe la temporada siguiente, que continúa la historia.
Se guarda en episodios/biblia/<temporada>.json y viaja cifrada en el estado.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("flowbot.biblia")


def ruta(cfg: dict) -> Path:
    c = Path(cfg["carpetas"]["salida"]).expanduser() / "biblia"
    c.mkdir(parents=True, exist_ok=True)
    return c / f"{cfg['guion'].get('temporada', 't')}.json"


def leer(cfg: dict) -> list[dict]:
    try:
        return json.loads(ruta(cfg).read_text(encoding="utf-8")).get("temporadas") or []
    except (OSError, ValueError):
        return []


def _guardar(cfg: dict, temporadas: list[dict]) -> None:
    ruta(cfg).write_text(json.dumps({"temporadas": temporadas}, ensure_ascii=False, indent=1), encoding="utf-8")


def _pedido(cfg: dict, anterior: dict | None, resumen_anterior: str) -> str:
    from .guion import _mundo, _tema, REGLAS_MAESTRO
    g = cfg["guion"]
    perfiles = g.get("perfiles") or {}
    elenco = "\n".join(f"- {n}: {perfiles.get(n, '').strip()}" for n in g["personajes"])
    caps = int(g.get("capitulos_por_temporada", 20))
    ideas = "\n".join(f"- {t}" for t in (g.get("tropos") or []))
    seguir = ""
    if anterior:
        seguir = (f"\nESTA ES LA TEMPORADA {len(leer(cfg)) + 1}: continúa la novela \"{anterior['titulo']}\".\n"
                  f"Premisa anterior: {anterior['premisa']}\nCómo terminó: {resumen_anterior}\n"
                  "Mismos personajes y escenarios; un conflicto central NUEVO que nace de lo que ya pasó.\n")
    return f"""Eres el jefe de guionistas de una telenovela vertical latina profesional (capítulos de 1 minuto
{g.get('protagonizada') or 'con actores adultos, fotorrealista'}). Escribe la BIBLIA de la temporada: el plan que seguirán todos los
capítulos, como en una novela de verdad.
{_tema(g)}{_mundo(g)}{seguir}
ELENCO disponible (usa solo estos nombres; elige 4 a 6 para esta temporada):
{elenco}

Ideas de tramas que puedes aprovechar (no es obligatorio):
{ideas}

{REGLAS_MAESTRO}

REGLAS DE UNA NOVELA PROFESIONAL
- Un solo conflicto central para toda la temporada; cada capítulo lo hace avanzar. Nada de capítulos sueltos.
- Premisa en una frase: protagonista + lo que quiere + lo que se lo impide + el gancho.
- Cada personaje tiene lo que QUIERE, un SECRETO y su relación con los demás. El villano tiene un plan
  y un motivo creíble; nadie cambia de personalidad sin razón.
- 3 o 4 escenarios fijos que se repiten (descritos en inglés con detalle: paredes, muebles, objetos, luz).
  Lugares PRIVADOS o a solas (una sala, una oficina, el taller cerrado, el local después de cerrar):
  Veo llena de extras los lugares públicos llenos y rompe la escena. Nunca "busy", "crowded" ni clientes.
- {caps} capítulos. Cada uno pasa en UN escenario, con 2 o 3 personajes, y cambia algo concreto.
- Un giro grande cada 3 a 5 capítulos y una revelación enorme a la mitad. Los triunfos se ganan con algo
  que se plantó antes (una prueba, una frase, un objeto), nunca por casualidad o ayuda caída del cielo.
- Cada complicación dura de 3 a 5 capítulos y en cada uno se le suma algo nuevo; nunca dos capítulos con el
  mismo tipo de final seguido (alterna revelación, decisión imposible, llegada inesperada, traición,
  cuenta regresiva, confesión, el público ve algo que el personaje no).
- La premisa promete una emoción grande que el público quiere ver pagada: humillación que se vuelve poder,
  una identidad secreta, un amor prohibido por el dinero, una venganza que dura toda la temporada.
- Ironía dramática: el público sabe el secreto antes que la víctima y espera el momento en que se entere.
- Todo capítulo termina en suspenso, menos el último, que cierra el conflicto con un giro de karma y deja
  una semilla para la temporada siguiente.
- Nada de niños, violencia física, armas, crímenes ni contenido sexual: el drama es de amor, dinero,
  secretos y humillación.

Responde SOLO con JSON:
{{"titulo": "nombre de la novela",
  "premisa": "una frase",
  "conflicto_central": "2 frases",
  "personajes": {{"Nombre": {{"quiere": "...", "secreto": "...", "relaciones": "..."}}}},
  "escenarios": {{"clave_corta": "in English, detailed set description"}},
  "capitulos": [{{"n": 1, "escenario": "clave_corta", "personajes": ["Nombre1", "Nombre2"],
                 "sinopsis": "qué pasa y qué cambia, 1-2 frases", "termina_en": "el suspenso final"}}]}}"""


def validar(b: dict, cfg: dict) -> dict:
    from .guion import ErrorGuion
    g = cfg["guion"]
    if not isinstance(b, dict) or not b.get("titulo") or not isinstance(b.get("capitulos"), list):
        raise ErrorGuion("Biblia sin título o sin capítulos")
    escenarios = {str(k).strip(): " ".join(str(v).split())[:450] for k, v in (b.get("escenarios") or {}).items()
                  if str(v).strip()}
    if not escenarios:
        raise ErrorGuion("Biblia sin escenarios")
    maxp = int(g.get("max_personajes_episodio", 3) or 3)
    caps = []
    for i, c in enumerate(b["capitulos"], 1):
        esc = str(c.get("escenario") or "").strip()
        if esc not in escenarios:
            esc = next(iter(escenarios))
        from .guion import nombre_del_elenco
        quienes = list(dict.fromkeys(q for q in (nombre_del_elenco(p, g["personajes"])
                                                 for p in (c.get("personajes") or [])) if q))[:maxp]
        if not quienes or not str(c.get("sinopsis") or "").strip():
            raise ErrorGuion(f"Capítulo {i} sin personajes válidos o sin sinopsis (puso "
                             f"{c.get('personajes')}; el elenco es {', '.join(g['personajes'])})")
        caps.append({"n": i, "escenario": esc, "personajes": quienes,
                     "sinopsis": str(c["sinopsis"]).strip()[:400],
                     "termina_en": str(c.get("termina_en") or "").strip()[:300]})
    if len(caps) < 5:
        raise ErrorGuion(f"Biblia con solo {len(caps)} capítulos")
    from .guion import nombre_del_elenco
    personajes = {nombre_del_elenco(n, g["personajes"]): {k: str(v.get(k, "")).strip()[:300]
                                                          for k in ("quiere", "secreto", "relaciones")}
                  for n, v in (b.get("personajes") or {}).items()
                  if nombre_del_elenco(n, g["personajes"]) and isinstance(v, dict)}
    return {"titulo": str(b["titulo"]).strip()[:100], "premisa": str(b.get("premisa") or "").strip()[:400],
            "conflicto_central": str(b.get("conflicto_central") or "").strip()[:500],
            "personajes": personajes, "escenarios": escenarios, "capitulos": caps}


def _escribir(cfg: dict, anterior: dict | None, resumen_anterior: str) -> dict:
    from . import guion
    texto = _pedido(cfg, anterior, resumen_anterior)
    procesar = lambda d: validar(d, cfg)  # noqa: E731
    if guion._claude_listo():
        try:
            b, _ = guion._pedir_json_claude(cfg, texto, procesar, paso="biblia")
            return b
        except Exception as e:  # noqa: BLE001
            log.warning("Claude no pudo escribir la biblia (%s); la escribe Gemini", str(e)[:150])
    b, _ = guion.pedir_json(cfg, texto, os.environ.get("FLOWBOT_GEMINI_API"), procesar, respaldo_claude=False)
    return b


def _sumar_cachorro(cfg: dict, b: dict, hechos: list) -> bool:
    """Una biblia escrita antes de que existiera el cachorro de la novela: se reescriben SOLO los capítulos que
    faltan para darle momentos donde aporte. Lo ya hecho no se toca. True si cambió."""
    from . import guion
    chicos = [n for n in cfg["guion"].get("cachorros") or [] if n not in b["personajes"]]
    n = len(hechos)
    if not chicos or len(b["capitulos"]) - n < 5:
        return False
    texto = f"""Eres el jefe de guionistas de esta telenovela. La novela ya está en marcha y se suma un personaje nuevo.
{guion._mundo(cfg["guion"])}
PERSONAJE NUEVO: {"; ".join(f"{c}: {(cfg['guion'].get('perfiles') or {}).get(c, '')}" for c in chicos)}

BIBLIA ACTUAL:
{json.dumps(b, ensure_ascii=False, indent=1)}

Los capítulos 1 a {n} YA SE HICIERON: no los cambies ni los contradigas. Reescribe los capítulos {n + 1} a
{len(b["capitulos"])} (la misma cantidad, mismos escenarios, mismo conflicto y mismo final) para que el personaje
nuevo aparezca en unos pocos donde de verdad cambia algo. Los demás capítulos quedan casi iguales. Máximo
{cfg["guion"].get("max_personajes_episodio", 3)} personajes por capítulo.
Responde SOLO con JSON:
{{"personajes": {{"{chicos[0]}": {{"quiere": "...", "secreto": "...", "relaciones": "..."}}}},
  "capitulos": [{{"n": {n + 1}, "escenario": "clave_corta", "personajes": ["..."], "sinopsis": "...", "termina_en": "..."}}]}}"""

    def procesar(d):
        nuevos = (d or {}).get("capitulos") or []
        if len(nuevos) != len(b["capitulos"]) - n:
            raise guion.ErrorGuion(f"Se pedían {len(b['capitulos']) - n} capítulos y llegaron {len(nuevos)}")
        r = validar({**b, "capitulos": b["capitulos"][:n] + nuevos,
                     "personajes": {**b["personajes"], **(d.get("personajes") or {})}}, cfg)
        salen = sum(any(c in cap["personajes"] for c in chicos) for cap in r["capitulos"][n:])
        if not 1 <= salen <= max(2, len(nuevos) // 2):
            raise guion.ErrorGuion(f"El cachorro sale en {salen} capítulos: tienen que ser pocos (cerca de 1 de cada 4)")
        if any(c not in r["personajes"] for c in chicos):
            raise guion.ErrorGuion("Falta la ficha del personaje nuevo")
        return r
    if guion._claude_listo():
        try:
            nueva, _ = guion._pedir_json_claude(cfg, texto, procesar, paso="biblia")
        except Exception as e:  # noqa: BLE001
            log.warning("Claude no pudo sumar al cachorro (%s); lo intenta Gemini", str(e)[:150])
            nueva, _ = guion.pedir_json(cfg, texto, os.environ.get("FLOWBOT_GEMINI_API"), procesar, respaldo_claude=False)
    else:
        nueva, _ = guion.pedir_json(cfg, texto, os.environ.get("FLOWBOT_GEMINI_API"), procesar, respaldo_claude=False)
    b.update(nueva)
    log.info("Biblia: %s entra en los capítulos %s", ", ".join(chicos), ", ".join(
        str(c["n"]) for c in b["capitulos"][n:] if any(x in c["personajes"] for x in chicos)))
    return True


def _hechos(cfg: dict, historial: list, titulo: str) -> list[dict]:
    t = str(cfg["guion"].get("temporada", ""))
    return [h for h in historial if isinstance(h, dict) and str(h.get("temporada", "")) == t
            and h.get("historia") == titulo]


def plan(cfg: dict, historial: list) -> dict | None:
    """Plan del capítulo de hoy según la biblia (la escribe si no existe). None = no se pudo (se sigue
    con el sistema de tramas sueltas)."""
    temporadas = leer(cfg)
    try:
        if not temporadas:
            temporadas.append(_escribir(cfg, None, ""))
            _guardar(cfg, temporadas)
            log.info("Biblia nueva: %s", temporadas[-1]["titulo"])
        b = temporadas[-1]
        hechos = _hechos(cfg, historial, b["titulo"])
        if len(hechos) >= len(b["capitulos"]):   # temporada terminada: la siguiente continúa la historia
            fin = hechos[-1].get("resumen", "") if hechos else ""
            nueva = _escribir(cfg, b, fin)
            if nueva["titulo"] == b["titulo"]:
                nueva["titulo"] = f"{b['titulo']} {len(temporadas) + 1}"
            temporadas.append(nueva)
            _guardar(cfg, temporadas)
            b, hechos = nueva, []
        try:
            if _sumar_cachorro(cfg, b, hechos):
                _guardar(cfg, temporadas)
        except Exception as e:  # noqa: BLE001 - la novela sigue con su plan; se intenta en el próximo capítulo
            log.warning("No pude sumar al cachorro a la novela: %s", str(e)[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("Sin biblia de temporada (%s): sigo con tramas sueltas", str(e)[:200])
        return None
    n = len(hechos) + 1
    cap = b["capitulos"][n - 1]
    siguiente = b["capitulos"][n] if n < len(b["capitulos"]) else None
    ultimo = hechos[-1] if hechos else {}
    return {"historia": b["titulo"], "parte": n, "total": len(b["capitulos"]), "final": siguiente is None,
            "tropo": cap["sinopsis"], "resumen": ultimo.get("resumen", ""),
            "cliffhanger": ultimo.get("cliffhanger", ""), "nueva": n == 1 and len(temporadas) == 1,
            "capitulo": n, "escenario_fijo": [cap["escenario"], b["escenarios"][cap["escenario"]]],
            "personajes_cap": cap["personajes"], "biblia_txt": texto_capitulo(b, cap, siguiente, hechos)}


def texto_capitulo(b: dict, cap: dict, siguiente: dict | None, hechos: list) -> str:
    fichas = "\n".join(f"- {n}: quiere {v['quiere']}; secreto: {v['secreto']}; {v['relaciones']}"
                       for n, v in b["personajes"].items())
    pasado = "\n".join(f"- Cap. {i}: {h.get('resumen', '')}" for i, h in enumerate(hechos, 1)
                       if h.get("resumen"))[-2500:] or "(es el primer capítulo)"
    previo = hechos[-1] if hechos else {}
    txt = f"""NOVELA: "{b['titulo']}" — CAPÍTULO {cap['n']} de {len(b['capitulos'])}.
Premisa: {b['premisa']}
Conflicto central: {b['conflicto_central']}
Personajes (lo que quieren y lo que esconden; respeta su lógica):
{fichas}

LO QUE YA PASÓ (libro de continuidad: no lo contradigas, nadie se entera dos veces de lo mismo):
{pasado}
"""
    if previo.get("cliffhanger"):
        txt += (f"\nEl capítulo anterior quedó en: {previo['cliffhanger']}\n"
                "La escena 1 retoma ESE momento en el primer segundo (misma frase o la reacción a ella).\n")
    txt += f"""
ESTE CAPÍTULO: {cap['sinopsis']}
Personajes de este capítulo: {', '.join(cap['personajes'])} (solo ellos).
Termina en: {cap['termina_en'] or 'un suspenso claro'}
"""
    if siguiente:
        txt += f"(El próximo capítulo será: {siguiente['sinopsis']} — deja el suspenso apuntando ahí.)\n"
    else:
        txt += "Es el ÚLTIMO capítulo de la temporada: cierra el conflicto con un giro de karma.\n"
    return txt
