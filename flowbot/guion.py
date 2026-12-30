"""Escribe el episodio del día (Claude o Gemini) y arma los prompts para Veo.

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
import time

import requests
from pathlib import Path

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
    "giro": "GIRO: una revelación que cambia lo que el público creía (plantada antes, nunca de la nada). "
            "Es EL giro del episodio: se ve en una cara que cambia, no se explica.",
    "consecuencia": "CONSECUENCIA: el giro cuesta algo: alguien reacciona, miente para taparlo o cambia de "
                    "bando; abre una pregunta nueva.",
    "pico": "PICO EMOCIONAL: todo explota justo antes del corte: confrontación, lágrima, una verdad a medias. "
            "Es el momento más intenso del episodio.",
    "cliffhanger": "CLIFFHANGER: alguien está a punto de revelar la gran verdad y SE CORTA a mitad de la frase "
                   "(el diálogo termina en '...'), o aparece alguien inesperado. NUNCA se resuelve.",
    "final": "FINAL: se revela por fin la gran verdad con un giro sorprendente que se plantó antes; cierra la "
             "historia con emoción, pero una última mirada o frase deja la semilla del siguiente conflicto.",
}

CAMARA = {
    "gancho": "Open mid-action on a dramatic close-up of a shocked face (whole face in frame), fast push-in, intense telenovela mood.",
    "pista": "Medium shot with suspicious side glances between the characters, quick cut to a reaction close-up.",
    "escalada": "Tense handheld feel, quick reaction close-ups, a dramatic gasp.",
    "giro": "Sudden dramatic zoom-in on a stunned face, jaw drop, telenovela-style reveal.",
    "consecuencia": "Tight close-up on the character absorbing the blow, then a cold look toward the other.",
    "pico": "Close-ups intercut faster, trembling voice, tears or clenched jaw, the peak of the confrontation.",
    "cliffhanger": "Slow dramatic push-in; the character starts to reveal the secret and freezes mid-sentence, "
                   "everyone gasps, the shot ends abruptly on the frozen shocked faces.",
    "final": "Big dramatic reveal, stunned reactions in close-up, then one last loaded look that hints at what comes next.",
}


def estructura(n: int, final: bool = False) -> list[str]:
    """Rol de cada escena según cuántas escenas alcanzan los créditos."""
    cierre = "final" if final else "cliffhanger"
    base = {1: ["gancho"], 2: ["gancho", cierre], 3: ["gancho", "giro", cierre],
            4: ["gancho", "escalada", "giro", cierre], 5: ["gancho", "pista", "escalada", "giro", cierre]}
    if n in base:
        return base[n]
    # episodios de más de 1 minuto (26 dic, investigación de micro-novelas): UN giro cerca de la mitad
    # (~30 s), su consecuencia, y un pico emocional justo antes del corte; dos giros en un minuto no aterrizan
    if n >= 7:
        relleno = (["consecuencia", "escalada", "pista"] * 4)[: n - 6]
        return ["gancho", "pista", "escalada", "giro"] + relleno + ["pico", cierre]
    return ["gancho", "pista"] + ["escalada"] * (n - 4) + ["giro", cierre]


# Tipos de gancho y de corte: se rotan entre episodios (dos iguales seguidos se sienten truco)
GANCHOS = {
    "cara": "una cara en primer plano a mitad de una reacción fuerte, antes de que se sepa la causa",
    "frase_bomba": "una sola frase que lo cambia todo, dicha en el primer segundo",
    "descubrimiento": "un descubrimiento que ya está pasando (un objeto, una prueba), sin preámbulo",
    "reloj": "un plazo urgente con un costo grave (hoy, antes de la firma, antes de que llegue alguien)",
    "identidad": "alguien no es quien parece, y el público lo nota primero",
    "caida": "el protagonista en su peor momento por culpa del dinero, a punto de perderlo todo",
}
CORTES = {
    "revelacion": "se corta justo cuando la verdad está por salir (la frase queda a medias)",
    "decision": "alguien tiene que elegir entre dos cosas imposibles y se corta antes de que elija",
    "llegada": "aparece alguien que no debía estar ahí, y se corta en las caras",
    "traicion": "alguien de confianza se revela como enemigo, y se corta en la reacción",
    "cuenta_regresiva": "el tiempo se acaba y todavía no se sabe si lo logran",
    "confesion": "alguien está por confesar lo que siente o lo que hizo, y se corta",
    "lo_ve_el_publico": "el público ve algo que el personaje todavía no ve, y se corta antes de que voltee",
}


def elegir_tipos(historial: list, final: bool = False) -> tuple[str, str]:
    """Gancho y corte de hoy, distintos a los del episodio anterior."""
    ultimo = _como_dict(historial[-1]) if historial else {}
    g = random.choice([k for k in GANCHOS if k != ultimo.get("tipo_gancho")] or list(GANCHOS))
    c = "" if final else random.choice([k for k in CORTES if k != ultimo.get("tipo_corte")] or list(CORTES))
    return g, c


# ---------- historias por partes ----------
def _como_dict(h) -> dict:
    return h if isinstance(h, dict) else {"titulo": str(h)}


def siguiente_parte(cfg: dict, historial: list) -> dict:
    """Decide si hoy continúa la historia de ayer o empieza una nueva."""
    g = cfg["guion"]
    if g.get("biblia", True):   # novela con plan de temporada: el capítulo de hoy sale de la biblia
        from . import biblia
        p = biblia.plan(cfg, historial)
        if p:
            return p
    hist = [_como_dict(h) for h in historial]
    ultimo = hist[-1] if hist else {}
    total = max(1, int(g.get("partes_por_historia", 3)))
    misma_temporada = str(ultimo.get("temporada", "")) == str(g.get("temporada", ""))
    if g.get("serial", True) and ultimo.get("historia") and ultimo.get("parte", total) < total and misma_temporada:
        parte = ultimo["parte"] + 1
        return {"historia": ultimo["historia"], "parte": parte, "total": total, "final": parte == total,
                "tropo": ultimo.get("tropo", ""), "resumen": ultimo.get("resumen", ""),
                "cliffhanger": ultimo.get("cliffhanger", ""), "nueva": False}
    from . import tendencias
    ya = {h.get("tropo") for h in hist}
    de_moda = [t for t in tendencias.tramas(cfg) if t not in ya]   # lo que funciona ahora, sin repetir
    tropos = list(g.get("tropos") or [])
    usados = [h.get("tropo") for h in hist[-max(1, len(tropos) - 1):]]
    propios = [t for t in tropos if t not in usados] or tropos
    # mitad y mitad: lo que está de moda (ya adaptado al tema) y las tramas fijas de la temporada
    libres = (de_moda[:3] if de_moda and random.random() < 0.5 else []) or propios or de_moda[:3]
    return {"historia": "", "parte": 1, "total": total if g.get("serial", True) else 1,
            "final": not g.get("serial", True) or total == 1,
            "tropo": random.choice(libres) if libres else "", "resumen": "", "cliffhanger": "", "nueva": True}


ACTOS = {
    # qué parte de la fórmula de 5 actos (prompt maestro) le toca a cada parte del día
    1: "ACTO 1 GANCHO + ACTO 2 PLAN O PROMESA: arranca en medio del conflicto con la primera línea ya dramática; "
       "el protagonista toma una decisión por amor o por dinero (irse a trabajar lejos, poner un negocio, "
       "pedir matrimonio, juntar para algo) y suele haber una promesa. Al final asoma la amenaza.",
    2: "ACTO 3 TRAICIÓN O REVELACIÓN: llega alguien inesperado o se descubre algo (celular, llamada, visita, "
       "otra persona en la casa, un mensaje, un beso que alguien ve). Un giro nuevo en cada escena. Puedes usar saltos de tiempo "
       "('1 año después', 'Mientras tanto en Monterrey…').",
    3: "ACTO 4 CLÍMAX + ACTO 5 REMATE: confrontación, boda interrumpida, lectura del testamento o despedida; y al final un giro "
       "irónico o de karma (el traidor pierde todo, el rico termina lavando trastes en la taquería). "
       "Última línea corta y emocional.",
}

REGLAS_MAESTRO = """TONO Y LENGUAJE
- Drama de telenovela SERIO y apasionado (amor, celos, engaños, traiciones, secretos), actuado a lo grande,
  con miradas intensas, pausas dramáticas y frases que se vuelven meme.
- Cada línea de diálogo tiene 2 a 7 palabras, nunca más de 8. Suena natural, con jerga.
- Se llaman por nombre o apodo ("Vale", "Rodri"), "compa", "mi amor", "mi reina", "cariño".
- Sin groserías fuertes (Veo rechaza las escenas groseras).
- Cada parte necesita al menos 1 momento NUEVO de humor o exageración de telenovela que rompa la tensión
  (el mesero que interrumpe, una frase absurda dicha con total seriedad, una reacción exagerada).

OFICIO DE NOVELA PROFESIONAL
- El primer segundo ya es conflicto: una cara en shock, una frase que golpea o algo que no debería estar ahí.
- En los primeros segundos queda claro quién es el protagonista, en qué lío está y qué quiere.
- Nadie explica la historia en voz alta ("como sabes, tu padre…"): el público lo entiende por lo que ve,
  por un objeto o por una reacción. Nada de voz en off ni pensamientos dichos en voz alta.
- Cada réplica trae algo NUEVO (un dato, una acción o un costo); si repite lo anterior, sobra.
- El villano tiene un plan y juega sus cartas; el bueno gana con algo que se plantó antes, nunca por suerte.
- Lo que se siente se actúa: un gesto, una mirada, una mano que suelta algo. Diálogo corto con doble sentido.
- Se corta en el punto más alto: la última escena nunca termina tranquila.

OFICIO (de drama-writer y screenwriting-skills, adaptado)
- Prueba del espectador en frío: en los primeros 8 s y SIN SONIDO, un desconocido debe poder decir quién es la
  protagonista, contra quién está, qué relación tienen, quién tiene el poder y qué está mal. Se muestra con
  cosas que se ven (anillo, sobre, cheque, quién está sentado y quién de pie), nunca con explicación.
- El gancho tiene cuatro cosas: una persona, una situación visible, UN detalle que no encaja, y una pregunta.
- Detalle doble: un objeto o gesto que en la escena 1 parece normal y en el corte cambia de significado
  (el collar, una llave, una firma). Gancho y corte son una sola cadena.
- Escalar no es repetir: cada escena quita una salida fácil, suma un testigo, sube el precio, acorta el reloj o
  vuelve la prueba contra la protagonista. Dos escenas con la misma emoción seguidas: cambia una.
- Lazos encadenados: la respuesta a una pregunta abre el problema siguiente ("Sí, firmó. El día que ella
  estaba en el hospital.").
- Pagos parciales: el público recibe algo de lo que quiere en cada episodio, nunca todo.
- Cortar en la inhalación: justo antes de la respuesta (la puerta que se abre, el aire antes de hablar), no
  después de la reacción.
- Tensión sin movimiento (va mejor con video IA): miradas, una mano que se cierra, un sobre boca abajo, una
  mentira que el público ve decir. Una acción simple por plano; nada de peleas, carreras ni manos con objetos
  chicos; un abrazo o una cachetada se muestran justo antes y justo después.
- Antagonistas con razones y competencia: el villano cree que tiene razón y es inteligente; nada de caricaturas.
- Diálogo: cada línea es una jugada (ataca, esquiva, prueba, esconde, confiesa). Habla de dominicanos y
  latinos de verdad: sin pronombres de más ("¿Vienes?"), marcadores como "mira", "oye", "pues", "o sea",
  diminutivos de cariño, tú o usted según la relación; con ¿ y ¡. Prohibido: nombrar la emoción ("me siento
  traicionada"), frases hechas ("Tenemos que hablar", "No es lo que parece", "¡Cómo te atreves!", "No
  entiendes"), el nombre en cada línea, discursos, y cerrar escenas con "¿Qué quieres decir?".

RETENCIÓN EN 60-75 SEGUNDOS (como un guionista profesional de micro-novelas)
- Mapa del episodio: 0-3 s gancho que abre la pregunta principal; cada 2 escenas (unos 16 s) una revelación
  o un giro chico; a la mitad, un giro que cambia lo que el público creía; en los últimos 2 s, el corte.
- Siempre hay una pregunta abierta: nunca respondas una sin abrir otra más fuerte.
- Ironía dramática: el público sabe un secreto que un personaje todavía no sabe, y lo ve acercarse.
- Lo que está en juego es concreto (cuánto dinero, la herencia, la casa, la boda) y tiene un reloj
  (hoy, antes de la firma, antes de que llegue alguien).
- Cada escena termina con un "botón": una reacción fuerte, un objeto que aparece o una frase que obliga
  a ver la siguiente. Ninguna escena es de relleno: si se quita y no pasa nada, sobra.
- Cada personaje quiere algo y tiene una contradicción (ama a alguien pero necesita el dinero del otro).
- La emoción cambia de escena a escena: tensión, ternura, un respiro de humor, shock. Nunca todo gritos.
- Una voz por escena: cada escena es acción y reacción; la respuesta llega en la siguiente, en boca del otro
  (ese ida y vuelta mantiene el ritmo). Frases cortas, con subtexto, que se puedan citar en comentarios.
- El gancho de pantalla y la primera frase prometen el conflicto; la pregunta para comentarios divide al
  público en dos bandos (¿quién tiene razón?).

REGLA DE ORIGINALIDAD
- Todo debe ser ORIGINAL. Nunca uses personajes, nombres, frases, títulos ni tramas de otras cuentas del
  género (Abelito, Aldo, Sofi, Chacal, Bryan, Camila, Chalino). Usa solo el elenco de abajo.
- Copia la estructura y el ritmo, no el contenido. Si una línea se parece a una frase famosa, reescríbela."""


def _elenco(g: dict, plan: dict) -> str:
    perfiles = g.get("perfiles") or {}
    if plan.get("personajes_cap"):   # capítulo de la biblia: solo quienes salen hoy
        return "\n".join(f"- {n}: {perfiles.get(n, '').strip() or 'personaje del elenco'}"
                         for n in plan["personajes_cap"])
    principales = [n for n in (g.get("principales") or []) if n in g["personajes"]] or list(g["personajes"])
    secundarios = [n for n in g["personajes"] if n not in principales]
    def linea(n):
        return f"- {n}: {perfiles.get(n, '').strip() or 'personaje del elenco'}"
    txt = "Principales:\n" + "\n".join(linea(n) for n in principales)
    if secundarios:
        txt += (f"\nSecundarios (máximo {g.get('max_secundarios', 2)} por historia; "
                "si la historia ya usó alguno, sigue con el mismo):\n" + "\n".join(linea(n) for n in secundarios))
    return txt


LECCIONES = Path(__file__).resolve().parent.parent / "aprendizaje" / "lecciones.md"


def _bloque_tendencias(cfg: dict) -> str:
    from . import tendencias
    partes = []
    b = tendencias.bloque_guion(cfg)
    if b:
        partes.append(b)
    try:   # lo que Claude aprende cada día revisando los episodios (aprendizaje/lecciones.md)
        lecciones = [l.strip() for l in LECCIONES.read_text(encoding="utf-8").splitlines()
                     if l.strip().startswith("- ")][:15]
        if lecciones:
            partes.append("LECCIONES DE ESTA CUENTA (aprendidas de los episodios anteriores):\n"
                          + "\n".join(lecciones))
    except OSError:
        pass
    try:   # lo que el director aprendió de los capítulos ya hechos
        from . import director
        b = director.bloque_guion(cfg)
        if b:
            partes.append(b)
    except Exception:  # noqa: BLE001
        pass
    try:   # tus notas por Telegram ("nota: ...") mandan por encima de todo
        notas = json.loads((__import__("flowbot.config", fromlist=["x"]).carpeta_global(cfg) / "notas.json").read_text(encoding="utf-8"))
        if notas.get("notas"):
            partes.append("NOTAS DEL PRODUCTOR (obligatorias, por encima de las lecciones):\n"
                          + "\n".join(f"- {n}" for n in notas["notas"][-15:]))
    except (OSError, ValueError):
        pass
    return ("\n" + "\n\n".join(partes) + "\n") if partes else ""


def _tema(g: dict) -> str:
    """Tema central de la temporada (config guion.tema): todo el episodio gira alrededor de él."""
    tema = " ".join(str(g.get("tema") or "").split())
    return f"TEMA CENTRAL DE ESTA TEMPORADA (obligatorio en cada episodio): {tema}\n" if tema else ""


REGLAS_CACHORRO = """- CACHORROS: {quienes}. Es el único personaje que sí es un cachorro. Sale SOLO en los capítulos o escenas donde
  cambia algo: ablanda a alguien, revela sin querer un secreto, encuentra la prueba, obliga a decidir o muestra lo
  que está en juego. Si se puede quitar y la escena funciona igual, no va. Más o menos 1 de cada 4 capítulos, y en
  ellos 1 a 3 escenas.
- El cachorro es hijo, hermanito o testigo inocente. Nunca participa del romance, los celos ni los engaños de
  pareja, no está en escenas de besos o coqueteo, y nadie le habla de eso. Nunca sale herido, golpeado, encerrado ni
  en peligro: lo emotivo es su ternura, su espera o su pregunta. Siempre hay un adulto que lo cuida.
- Es chiquitito, parece recién nacido: NO habla nunca. Solo gemidos suaves, bostezos, temblores, pasos torpes y su
  mirada; se acurruca, busca calor, se queda dormido donde no debe. Nunca le pongas diálogo ni acciones difíciles."""


def estilo(g: dict, personajes: list) -> str:
    """Estilo visual de la escena: si sale un cachorro no se puede pedir "no puppies" ni que todos sean adultos."""
    t = g["estilo_visual"].strip()
    chicos = [n for n in personajes if n in (g.get("cachorros") or [])]
    if not chicos:
        return t
    t = t.replace("no humans, no puppies.", "no humans.").replace(
        "Every character is an ordinary ADULT small-breed dog that stays", "Every character is an ordinary real dog that stays")
    return (f"{t} {' and '.join(chicos)} is a real tiny baby puppy that looks almost newborn, with a baby face, a round chubby body and very short legs, many times smaller than the adult dogs; it never talks, only soft whimpers; every other "
            "dog is a fully grown adult.")


def _mundo(g: dict) -> str:
    """Reglas del mundo de esta novela (config guion.reglas_mundo; p. ej. perritos en vez de actores)."""
    r = str(g.get("reglas_mundo") or "").strip()
    if r and g.get("cachorros"):
        r += "\n" + REGLAS_CACHORRO.format(quienes=", ".join(g["cachorros"]))
    return f"\nMUNDO DE ESTA NOVELA (manda sobre cualquier otra regla):\n{r}\n" if r else ""


def _instrucciones(cfg: dict, n: int, historial: list, plan: dict) -> str:
    g = cfg["guion"]
    roles = estructura(n, plan["final"])
    pasos = "\n".join(f"  Escena {i + 1} ({r}): {ROLES[r]}" for i, r in enumerate(roles))
    previas = "\n".join(f"- {h.get('historia') or h.get('titulo')}" for h in
                        [_como_dict(x) for x in historial[-30:]]) or "(ninguna todavía)"
    if plan["total"] <= 1:
        acto = "Historia completa en una sola parte: gancho, plan, traición, clímax y remate."
    elif plan["final"]:
        acto = ACTOS[3]
    elif plan["parte"] == 1:
        acto = ACTOS[1]
    else:
        acto = ACTOS[2]
    if plan.get("biblia_txt"):
        contexto = plan["biblia_txt"]
        acto = "Cumple EXACTAMENTE lo que dice ESTE CAPÍTULO, con esa causa y ese efecto."
        k, d = plan["escenario_fijo"]
        contexto += (f"\nESCENARIO FIJO de este capítulo (en \"escenarios\" pon exactamente esta clave y esta "
                     f"descripción, y úsala en todas las escenas):\n{k}: {d}\n")
    elif plan["nueva"]:
        contexto = (f"Empieza una HISTORIA NUEVA de {plan['total']} partes. Esta es la PARTE 1.\n"
                    f"Trama: {plan['tropo'] or 'la que más enganche'}.\n"
                    f"No repitas estas historias ya hechas:\n{previas}")
    else:
        contexto = (f"Esta es la PARTE {plan['parte']} de {plan['total']} de la historia \"{plan['historia']}\".\n"
                    f"Lo que pasó antes: {plan['resumen']}\n"
                    f"Quedó en suspenso: {plan['cliffhanger']}\n"
                    "La escena 1 retoma ESE suspenso en el primer segundo (respóndelo a medias o con un giro), "
                    "y enseguida abre una incógnita nueva y más grande.")
        if plan["final"]:
            contexto += "\nEs la ÚLTIMA parte: la gran incógnita se resuelve en la última escena."
    tg, tc = plan.get("tipo_gancho") or "", plan.get("tipo_corte") or ""
    if tg in GANCHOS:
        contexto += f"\nGANCHO DE HOY (escena 1): {GANCHOS[tg]}."
    if tc in CORTES:
        contexto += (f"\nCORTE DE HOY (última escena): {CORTES[tc]}. Escribe PRIMERO ese corte y construye el "
                     "episodio hacia atrás para llegar a él; se corta dos segundos antes de lo que parece seguro.")
    return f"""Eres guionista y director de una telenovela vertical latina {g.get('protagonizada') or """con actores ADULTOS guapos y
fotorrealistas"""}, que viven dramas de telenovela (amor, celos, infidelidades, exes, bodas, traiciones,
herencias, secretos, dinero).
{_tema(g)}{_mundo(g)}
{contexto}

LO QUE LE TOCA A ESTA PARTE: {acto}

FÓRMULA VIRAL:
- En TODO momento el público tiene al menos una pregunta sin responder.
- Nada de presentaciones: se entiende sobre la marcha. Cada escena termina en tensión.

{REGLAS_MAESTRO}
{_bloque_tendencias(cfg)}
ELENCO (usa solo estos nombres, exactos; su ropa y su voz las ponemos nosotros):
{_elenco(g, plan)}

Escribe exactamente {n} escenas. Cada escena = 1 video de 8 segundos cortado en 2 a 4 planos
(multi-shot, 1 a 4 s cada uno, que suman 8). Piensa cada plano como un director de fotografía:
- "tipo" (close-up, medium close-up, medium shot, two-shot, over-the-shoulder, wide shot) y "camara"
  (movimiento y lente: static, slow push-in, handheld, dolly, rack focus; 35mm, 50mm, 85mm, shallow depth of field).
- Alterna: plano general corto para ubicar → primer plano de quien habla → plano de reacción del otro.
- "dice": el número (desde 0) de la línea de "dialogos" que se dice EN ESE plano (la boca que se ve es la
  de quien habla), o null si nadie habla. Cada línea va en un solo plano.
- "emocion": la emoción exacta del plano; "sfx": un sonido concreto si hace falta (un portazo, una taza).
Estructura:
{pasos}

COHERENCIA (lo más importante: el capítulo anterior salió incoherente y el público no lo entendió):
- PRIMERO piensa la historia de esta parte en 1 frase por escena, como cadena de causa y efecto:
  cada escena pasa PORQUE pasó la anterior. Si una escena no se entiende sin explicación, cámbiala.
- Lugares privados o a solas (sala, oficina, taller cerrado, el local ya cerrado): nada de lugares llenos de
  gente, porque Veo los llena de extras. Nunca escribas "busy", "crowded" ni clientes en el escenario.
- UN SOLO ESCENARIO en toda esta parte, descrito una vez en "escenarios" (cuarto, color de paredes,
  muebles, objetos, luz, hora). Todas las escenas pasan ahí, en el mismo momento, seguidas, como una
  sola escena de novela partida en clips: la siguiente empieza justo donde terminó la anterior.
- MÁXIMO {g.get('max_personajes_episodio', 3)} PERSONAJES en toda esta parte, siempre con la misma ropa. Que el público sepa
  quién es quién: el nombre se dice en voz alta en las primeras escenas.
- Cada escena: como mucho 2 personajes en cuadro. Cada plano dice quién está, dónde está parado,
  qué hace y su expresión, en una frase visual.
- UNA SOLA PERSONA HABLA EN CADA ESCENA (8 s): el otro reacciona en silencio (mirada, gesto, lágrima). La
  respuesta va en la escena siguiente, en boca del otro. Así cada voz se fija y no cambia entre clips.
- Solo actúan los adultos del ELENCO: nunca niños, adolescentes ni gente extra al fondo.
- El romance va en palabras, miradas, abrazos y como mucho un beso corto. Nada sexual ni ropa
  reveladora. El drama va en lo que DICEN y en sus caras: nada de golpes, peleas, armas, sangre ni
  peligro (Veo rechaza esas escenas). Una cachetada de telenovela se cuenta con la reacción.
- NADA DE TEXTO LEGIBLE en el video (Veo lo escribe mal): ni letreros, nombres, logos, menús, etiquetas,
  pantallas de celular ni papeles con letras. Un cheque, una carta o un testamento se ven de lejos,
  doblados o de espaldas, y lo que dicen se cuenta con el DIÁLOGO.

Diálogos en {g['idioma_dialogos']}. Por escena: 1 o 2 líneas, máximo {g.get('max_palabras_linea', 8)} palabras
cada una y {g['max_palabras_dialogo']} en total. Cada línea con su tono de actuación.

Responde SOLO con JSON con esta forma:
{{
  "historia": "nombre de la historia (el mismo en todas sus partes)",
  "titulo": "formato del canal: [Personaje] [hace algo] pero [giro]",
  "gancho_pantalla": "3 a 6 palabras en MAYÚSCULAS que plantean la incógnita sin resolverla",
  "pregunta_comentarios": "pregunta para que la gente comente su teoría",
  "descripcion": "texto corto para publicar + #telenovela #novela #drama y 2 hashtags del tema",
  "resumen": "2 frases de lo que pasó en esta parte",
  "cliffhanger": "qué quedó sin resolver al final",
  "escenarios": {{
    "nombre_corto": "in English, detailed: e.g. bright modern nursery, pale gray walls, white wooden crib with pink blanket, beige rug, window with daylight on the left"
  }},
  "escenas": [
    {{
      "rol": "{roles[0]}",
      "escenario": "nombre_corto",
      "personajes": ["Nombre1", "Nombre2"],
      "planos": [
        {{"tipo": "close-up", "camara": "in English: movement + lens, e.g. slow push-in, 85mm, shallow depth of field",
          "segundos": 2, "accion": "in English: who, where they stand, starting pose, the action, the facial reaction, how the shot ends",
          "emocion": "in English: e.g. betrayal turning into rage", "dice": 0, "sfx": "in English or empty"}},
        {{"tipo": "two-shot", "camara": "static, 35mm", "segundos": 3, "accion": "...", "emocion": "...", "dice": 1, "sfx": ""}}
      ],
      "ambiente": "in English: the background sound of the place (e.g. quiet hum of a fridge, distant traffic)",
      "dialogos": [
        {{"habla": "Nombre1", "linea": "lo que dice", "tono": "in English: e.g. crying but determined"}}
      ],
      "efectos": ["in English: sound effect"],
      "accion": "in English: one-sentence summary of the scene"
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


def _limpio(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip().replace('"', "'")


def _planos(crudos) -> list[dict]:
    """2 a 4 planos que suman 8 s (multi-shot, con tiempos [00:00-00:02] para Veo)."""
    planos = []
    for p in (crudos or [])[:4] if isinstance(crudos, list) else []:
        if not isinstance(p, dict) or not _limpio(p.get("accion")):
            continue
        try:
            seg = max(1, min(4, round(float(p.get("segundos") or 2))))
        except (TypeError, ValueError):
            seg = 2
        try:
            dice = int(p["dice"]) if p.get("dice") is not None and str(p.get("dice")).strip() != "" else None
        except (TypeError, ValueError):
            dice = None
        tipo = _limpio(p.get("tipo"))[:30] or "medium shot"
        # 26 dic: un "extreme close-up" abrió la escena 4 con solo el cuello en cuadro: la cara siempre entera
        tipo = re.sub(r"(?i)extreme close[- ]?up|macro|insert", "close-up", tipo)
        planos.append({"tipo": tipo, "segundos": seg,
                       "accion": _limpio(p.get("accion"))[:300], "camara": _limpio(p.get("camara"))[:90],
                       "emocion": _limpio(p.get("emocion"))[:90], "sfx": _limpio(p.get("sfx"))[:90], "dice": dice})
    total = sum(p["segundos"] for p in planos)
    while planos and total != 8:   # que sumen exactamente 8 s (lo que dura el clip)
        i = max(range(len(planos)), key=lambda k: planos[k]["segundos"]) if total > 8 else \
            min(range(len(planos)), key=lambda k: planos[k]["segundos"])
        paso = -1 if total > 8 else 1
        if not 1 <= planos[i]["segundos"] + paso <= 4:
            break
        planos[i]["segundos"] += paso
        total += paso
    return planos


def _lineas(e: dict, personajes: dict, nombres: list, habla, cfg: dict) -> list[dict]:
    """Normaliza los diálogos: acepta el formato nuevo (dialogos con tono) y el viejo (dialogo + habla)."""
    g = cfg["guion"]
    maxl = int(g.get("max_palabras_linea", g["max_palabras_dialogo"]))
    total = int(g["max_palabras_dialogo"])
    crudos = e.get("dialogos")
    if not isinstance(crudos, list) or not crudos:
        crudos = [{"habla": habla, "linea": e.get("dialogo"), "tono": ""}] if _limpio(e.get("dialogo")) else []
    lineas, usadas = [], 0
    for d in crudos[:2]:
        if not isinstance(d, dict):
            continue
        texto = _limpio(d.get("linea") or d.get("dialogo"))
        if not texto:
            continue
        quien = d.get("habla") if d.get("habla") in personajes else (habla or nombres[0])
        tope = min(maxl, total - usadas)
        if tope < 2:
            break
        pal = texto.split()
        if len(pal) > tope:   # se recorta sin "..." (los "..." solo marcan el corte del cliffhanger)
            texto = " ".join(pal[:tope]).rstrip(",;:")
        usadas += len(texto.split())
        lineas.append({"habla": quien, "linea": texto, "tono": _limpio(d.get("tono"))[:100]})
    return lineas


def nombre_del_elenco(p, validos) -> str | None:
    """El nombre tal como está en el elenco aunque el modelo lo escriba distinto ("Tono" o "toño" -> "Toño",
    "Chema" -> "Don Chema", "Remedios" -> "Doña Remedios"). None si no es nadie del elenco.
    26 dic: la biblia de la cuenta 3 falló 10 veces seguidas con "sin personajes válidos"."""
    import unicodedata
    if isinstance(p, dict):   # {"nombre": "Toño", ...}
        p = p.get("nombre") or p.get("name") or ""
    if not isinstance(p, str) or not p.strip():
        return None
    p = re.split(r"\s*[:(]|\s+[-–—]", p.strip())[0].strip() or p   # "Toño (el mecánico)" -> "Toño"
    if p in validos:
        return p
    llano = lambda t: "".join(c for c in unicodedata.normalize("NFKD", t) if c.isalnum() or c == " ").lower().split()  # noqa: E731
    q = llano(p)
    for v in validos:
        if llano(v) == q:
            return v
    titulos = {"don", "dona", "dr", "doctor", "doctora", "la", "el", "senor", "senora"}
    candidatos = [v for v in validos if q and (set(q) - titulos) and (set(q) - titulos) <= set(llano(v))]
    return candidatos[0] if len(candidatos) == 1 else None


def _arreglar_nombres(escenas: list, validos) -> None:
    for e in escenas:
        if not isinstance(e, dict):
            continue
        if isinstance(e.get("personajes"), list):
            e["personajes"] = [nombre_del_elenco(p, validos) or p for p in e["personajes"]]
        if e.get("habla"):
            e["habla"] = nombre_del_elenco(e["habla"], validos) or e["habla"]
        for d in e.get("dialogos") or []:
            if isinstance(d, dict) and d.get("habla"):
                d["habla"] = nombre_del_elenco(d["habla"], validos) or d["habla"]


def validar_episodio(ep: dict, cfg: dict, n: int, plan: dict | None = None) -> dict:
    personajes = cfg["guion"]["personajes"]
    plan = plan or {"historia": "", "parte": 1, "total": 1, "final": True, "tropo": "", "nueva": True}
    if not isinstance(ep, dict) or not ep.get("titulo") or not isinstance(ep.get("escenas"), list):
        raise ErrorGuion("Falta título o escenas")
    escenas = ep["escenas"][:n]
    _arreglar_nombres(escenas, personajes)
    if len(escenas) < n:
        raise ErrorGuion(f"Gemini dio {len(escenas)} escenas y se pidieron {n}")
    roles = estructura(n, plan["final"])
    escenarios = {str(k).strip(): re.sub(r"\s+", " ", str(v)).strip()[:450]
                  for k, v in (ep.get("escenarios") or {}).items() if str(v).strip()} \
        if isinstance(ep.get("escenarios"), dict) else {}
    if plan.get("escenario_fijo"):   # capítulo de la biblia: el escenario es el de la biblia, siempre igual
        k, d = plan["escenario_fijo"]
        escenarios = {k: d}
        for e in escenas:
            e["escenario"] = k
    usados = []
    for e in escenas:
        for p in (e.get("personajes") or []):
            if p in personajes and p not in usados:
                usados.append(p)
    maxper = int(cfg["guion"].get("max_personajes_episodio", 3) or 3)
    if len(usados) > maxper:
        raise ErrorGuion(f"Usó {len(usados)} personajes ({', '.join(usados)}); máximo {maxper}")
    lugares = {str(e.get("escenario") or "").strip() for e in escenas} - {""}
    if len(lugares) > 1 and escenarios and cfg["guion"].get("un_escenario", True):
        raise ErrorGuion(f"Usó {len(lugares)} escenarios; tiene que ser uno solo")
    limpias = []
    anterior = None
    for i, e in enumerate(escenas, 1):
        nombres = [p for p in (e.get("personajes") or []) if p in personajes]
        habla = e.get("habla") if e.get("habla") in personajes else None
        if habla and habla not in nombres:
            nombres.append(habla)
        if not nombres:
            raise ErrorGuion(f"Escena {i} sin personajes válidos: {e.get('personajes')} "
                             f"(el elenco es {', '.join(personajes)})")
        planos = _planos(e.get("planos"))
        accion = str(e.get("accion") or "").strip() or "; ".join(p["accion"] for p in planos)
        if not accion:
            raise ErrorGuion(f"Escena {i} sin acción")
        chicos = cfg["guion"].get("cachorros") or []
        if habla in chicos:
            habla = next((x for x in nombres if x not in chicos), None)
        crudas = e.get("dialogos") if isinstance(e.get("dialogos"), list) else []
        if chicos and any(isinstance(d, dict) and d.get("habla") in chicos for d in crudas):   # los cachorros no hablan
            quedan = [n for n, d in enumerate(crudas) if not (isinstance(d, dict) and d.get("habla") in chicos)]
            for p_ in planos:
                p_["dice"] = quedan.index(p_["dice"]) if p_.get("dice") in quedan else None
            e["dialogos"] = [crudas[n] for n in quedan]
        lineas = _lineas(e, personajes, nombres, habla, cfg)
        if lineas and cfg["guion"].get("un_hablante", True):
            # 26 dic: con dos que hablan en el mismo clip la segunda voz salía distinta cada vez (Flow fija
            # una sola voz por clip). Se queda quien más dice; el otro reacciona en silencio.
            quien = max(dict.fromkeys(l["habla"] for l in lineas),
                        key=lambda q: sum(len(l["linea"].split()) for l in lineas if l["habla"] == q))
            if any(l["habla"] != quien for l in lineas):
                log.info("Escena %d: dejo hablar solo a %s (una voz por clip)", i, quien)
                nuevo = {}
                for viejo, l in enumerate(lineas):
                    if l["habla"] == quien:
                        nuevo[viejo] = len(nuevo)
                for p_ in planos:   # los planos apuntan a las líneas que quedaron (o a nadie)
                    p_["dice"] = nuevo.get(p_.get("dice")) if p_.get("dice") is not None else None
                lineas = [l for l in lineas if l["habla"] == quien]
        for l in lineas:
            if l["habla"] not in nombres:
                nombres.append(l["habla"])
        rol = roles[i - 1]  # el rol lo fija la estructura, no Gemini
        if rol == "cliffhanger" and lineas and not lineas[-1]["linea"].endswith("..."):
            # se corta ANTES de revelar: quita la última palabra (suele ser el nombre o la respuesta)
            pal = lineas[-1]["linea"].rstrip(".!?¡¿ ").split()
            lineas[-1]["linea"] = " ".join(pal[:-1] if len(pal) > 2 else pal) + "..."
        dialogo = " ".join(l["linea"] for l in lineas)
        efectos = [re.sub(r"\s+", " ", str(x)).strip()[:80] for x in (e.get("efectos") or []) if str(x).strip()][:3]
        clave = str(e.get("escenario") or "").strip()
        lugar = escenarios.get(clave) or str(e.get("lugar") or "").strip()[:450]
        limpias.append({"rol": rol, "personajes": nombres, "habla": lineas[0]["habla"] if lineas else (habla or nombres[0]),
                        "dialogo": dialogo, "dialogos": lineas, "planos": planos, "efectos": efectos,
                        "lugar": lugar, "escenario": clave, "accion": accion,
                        "ambiente": _limpio(e.get("ambiente"))[:120],
                        "continua": bool(lugar) and lugar == anterior})
        anterior = lugar
    titulo = str(ep["titulo"]).strip()[:120]
    return {
        "historia": (plan["historia"] or str(ep.get("historia") or titulo)).strip()[:120],
        "parte": plan["parte"],
        "total": plan["total"],
        "final": plan["final"],
        "tropo": plan.get("tropo", ""),
        "titulo": titulo,
        "temporada": str(cfg["guion"].get("temporada", "")),
        "capitulo": plan.get("capitulo"),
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


def _linea_veo(l: dict, voces: dict, g: dict, s) -> str:
    voz = voces.get(l["habla"], "clear expressive adult voice")
    tono = s(l.get("tono") or "dramatic telenovela delivery")
    corte = " The line is cut off mid-sentence." if l["linea"].endswith("...") else ""
    return (f'{l["habla"]} ({voz}), lips moving in sync, says in Spanish ({g["idioma_dialogos"]}), {tono}: '
            f'"{l["linea"]}"{corte}')


_PRENDAS = (r"dress|gown|suit|tuxedo|blazer|shirt|blouse|jacket|coat|vest|skirt|jeans|trousers|pants|hat|cap|"
            r"tie|necklace|earrings|hoodie|sweater|cardigan|apron|uniform|outfit|vestido|traje|camisa|blusa|sombrero")


def sin_ropa(texto: str) -> str:
    """Quita la ropa que el guion describe en las acciones: la única ropa es la de la ficha
    (25 dic: el guion pedía vestido verde y Valeria salió de verde, no con su vestido rojo)."""
    t = re.sub(rf"(?i),?\s*\b(wearing|dressed in|vestid[oa] (de|con)|con (su|un|una))\b[^,.;]*?\b({_PRENDAS})\b[^,.;]*,?",
               "", texto)
    t = re.sub(rf"(?i)\s+\bin (her|his|a|an|the|their)\s+(\w+\s+){{0,4}}?({_PRENDAS})\b", "", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def prompt_veo(escena: dict, cfg: dict, suave: bool = False) -> str:
    """Prompt final para Veo, con la fórmula de la guía de Google: [cámara] + [sujeto] + [acción] +
    [contexto] + [estilo], y los planos con tiempos ([00:00-00:02] ...) para que cada diálogo caiga en el
    plano de quien habla. Fichas (ropa) y voces las ponemos nosotros: idénticas en todas las escenas.
    suave=True: versión más tranquila para reintentar si Flow rechazó la escena."""
    g = cfg["guion"]
    voces = g.get("voces") or {}
    s = (lambda t: sin_ropa(suavizar(t))) if suave else sin_ropa
    fichas = "; ".join(f"{n} is {g['personajes'][n].strip()}" for n in escena["personajes"])
    quienes = " and ".join(escena["personajes"])
    partes = [f"Cast (same face, {g.get('rasgos') or 'hair and outfit'} in every shot): {fichas}. {quienes} "
              f"{'is' if len(escena['personajes']) == 1 else 'are'} the only {g.get('seres') or 'people'} in the room. "
              + (g.get("regla_ropa") or "Outfits are exactly the ones listed here in every shot; never change "
                                        "their colors or garments.")]
    if escena.get("lugar"):
        lugar = re.sub(r"(?i)\b(busy|crowded|bustling|packed|lively)\s+", "", escena["lugar"])
        lugar = re.sub(r"(?i)[^,.;]*\b(customers?|diners?|patrons?|passers?-by|crowds?|people|murmur|chatter)\b[^,.;]*",
                       "", lugar)
        lugar = re.sub(r"\s*,\s*(,\s*)+", ", ", lugar).strip(" ,.;")
        partes.append(f"Setting (keep exactly the same): {lugar}. The place is closed to the public and "
                      f"empty except for {quienes}: empty tables and chairs, nobody in the background.")
    if escena.get("continua"):
        partes.append("Continuity: this picks up the exact moment where the previous clip ended, same room, "
                      "same lighting, same character positions.")
    lineas = escena.get("dialogos") or (
        [{"habla": escena["habla"], "linea": escena["dialogo"], "tono": ""}] if escena.get("dialogo") else [])
    planos = escena.get("planos") or []
    usadas = set()
    if planos:
        t = 0
        for p in planos:
            fin = min(8, t + p["segundos"])
            toma = f"[00:{t:02d}-00:{fin:02d}] {p['tipo'].capitalize()}"
            if p.get("camara"):
                toma += f", {p['camara']}"
            toma += f": {s(p['accion']).rstrip('.')}."
            if p.get("emocion"):
                toma += f" Emotion: {s(p['emocion'])}."
            d = p.get("dice")
            if d is not None and 0 <= d < len(lineas) and d not in usadas:
                toma += " " + _linea_veo(lineas[d], voces, g, s)
                usadas.add(d)
            if p.get("sfx"):
                toma += f" SFX: {p['sfx']}."
            partes.append(toma)
            t = fin
    else:
        partes.append(f"Scene: {s(escena['accion'])}")
        camara = CAMARA.get(escena.get("rol", ""))
        if camara:
            partes.append(f"Camera: {camara}")
    for i, l in enumerate(lineas):   # las que no quedaron en un plano
        if i not in usadas:
            partes.append(_linea_veo(l, voces, g, s))
    if escena.get("efectos"):
        partes.append("SFX: " + ", ".join(escena["efectos"]) + ".")
    if escena.get("ambiente"):   # sin murmullo de gente: invita a Veo a llenar el fondo de extras
        amb = re.sub(r"(?i)[^,.;]*\b(busy|crowds?|customers?|diners?|people|murmur|chatter|voices)\b[^,.;]*", "",
                     escena["ambiente"]).strip(" ,.;")
        partes.append(f"Ambient noise: {amb or 'quiet room tone'}.")
    if suave:
        partes.append(g.get("nota_suave") or
                      "Wholesome, family-friendly tone; everyone fully dressed, no physical contact beyond a hug.")
    partes.append(f"Style: {estilo(g, escena['personajes'])} Only dialogue, sound effects and room tone, no music. "
                  "Every surface is plain and unmarked, papers show only their blank side, clean frame with "
                  "no subtitles, captions, logos or watermarks.")
    return " ".join(partes)


def texto_publicacion(ep: dict) -> str:
    parte = f" | Parte {ep['parte']}" if ep.get("total", 1) > 1 else ""
    lineas = [f"{ep['titulo']}{parte}"]
    if ep.get("pregunta_comentarios"):
        lineas.append(ep["pregunta_comentarios"])
    lineas.append(ep["descripcion"])
    lineas.append("Video hecho con IA.")   # Facebook, Instagram y TikTok piden marcar el contenido realista con IA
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
    """El guion lo escribe Claude (guion.escritor: claude) y, si falla, Gemini (y al revés)."""
    plan = dict(plan or siguiente_parte(cfg, historial))
    if not plan.get("tipo_gancho"):
        plan["tipo_gancho"], plan["tipo_corte"] = elegir_tipos(historial, bool(plan.get("final")))
    texto = _instrucciones(cfg, n, historial, plan)
    procesar = lambda d: validar_episodio(d, cfg, n, plan)  # noqa: E731
    ep = None
    if cfg["guion"].get("escritor", "gemini") == "claude" and _claude_listo():
        try:
            ep, modelo = _pedir_json_claude(cfg, texto, procesar, paso="escritor")
        except Exception as e:  # noqa: BLE001 - Gemini lo intenta después
            log.warning("Claude no pudo escribir el guion (%s); lo escribe Gemini", str(e)[:200])
    if ep is None:
        try:
            ep, modelo = pedir_json(cfg, texto, api_base, procesar,
                                    respaldo_claude=cfg["guion"].get("escritor", "gemini") != "claude")
        except ErrorClave:
            raise
        except ErrorGuion as e:
            # último intento con las reglas de coherencia más flexibles: mejor un capítulo que ninguno
            log.warning("Ningún guion cumplió las reglas (%s); pruebo con reglas flexibles", str(e)[:200])
            import copy
            flexible = copy.deepcopy(cfg)
            flexible["guion"]["un_escenario"] = False
            flexible["guion"]["max_personajes_episodio"] = 5
            procesar = lambda d: validar_episodio(d, flexible, n, plan)  # noqa: E731
            ep, modelo = pedir_json(flexible, texto, api_base, procesar, respaldo_claude=True)
    if cfg["guion"].get("revisar_guion", True) and _claude_listo():
        ep = _revisar(cfg, texto, ep, procesar)
    ep["modelo"] = modelo
    ep["tipo_gancho"], ep["tipo_corte"] = plan.get("tipo_gancho", ""), plan.get("tipo_corte", "")
    return ep


REVISOR = """Eres el script doctor de una telenovela vertical. Antes de gastar créditos en video revisas el
guion escena por escena como lo vería alguien que NO conoce la historia y lo ve en el celular:
1. ¿Se entiende quién es cada personaje y qué quiere? ¿Se dice su nombre en voz alta pronto?
2. ¿Cada escena pasa PORQUE pasó la anterior (causa y efecto)? ¿Hay saltos o cosas sin explicar?
3. ¿Todo pasa en UN escenario, con los mismos personajes y la misma ropa, y la escena siguiente
   empieza justo donde terminó la anterior?
4. ¿La primera escena engancha en 2 segundos y la última deja una pregunta clara?
5. RETENCIÓN: para cada escena pregúntate "¿por qué alguien seguiría mirando?". Si no hay una pregunta
   abierta, algo nuevo que se revela o un botón al final, reescríbela. Revisa que haya un giro a la mitad,
   algo concreto en juego con un reloj, y que ninguna escena sea de relleno o repita la anterior.
6. SIN SONIDO: alguien que lo ve sin audio, ¿entiende quién es quién, qué relación tienen, qué está mal y
   qué viene? El giro tiene que verse en las caras y en los objetos, no solo oírse.
6b. OFICIO: ¿hay un detalle doble que se plantó en la escena 1 y cambia de sentido en el corte? ¿Cada escena
   empeora algo (sin repetir la misma emoción)? ¿El corte cambia la situación y deja UNA pregunta exacta,
   cortando antes de la reacción? ¿El villano tiene razones? Revisa cada línea con la prueba de "tapar los
   nombres" (¿se sabe quién habla?) y quita las señas de diálogo de IA (emociones nombradas, frases hechas,
   discursos, nombres repetidos). Arregla la causa (un deseo más filoso, un mejor giro), no solo la frase.
7. ¿Hay texto legible (letreros, papeles con letras, pantallas), extras, niños o violencia? Quítalo.
Corrige todo lo que falle, sin cambiar la trama ni el número de escenas, y devuelve el guion COMPLETO
en el MISMO formato JSON que piden las instrucciones originales. Responde SOLO con el JSON."""


def _revisar(cfg: dict, instrucciones: str, ep: dict, procesar) -> dict:
    """Segunda pasada de Claude sobre el guion (gratis con la suscripción): corrige la coherencia."""
    crudo = {k: ep.get(k) for k in ("historia", "titulo", "gancho_pantalla", "pregunta_comentarios",
                                    "descripcion", "resumen", "cliffhanger")}
    crudo["escenarios"] = {e["escenario"] or "lugar": e["lugar"] for e in ep["escenas"] if e.get("lugar")}
    crudo["escenas"] = [{k: e.get(k) for k in ("rol", "escenario", "personajes", "planos", "dialogos",
                                                "efectos", "accion")} for e in ep["escenas"]]
    pedido = (f"{REVISOR}\n\n=== INSTRUCCIONES ORIGINALES ===\n{instrucciones}\n\n"
              f"=== GUION A REVISAR ===\n{json.dumps(crudo, ensure_ascii=False, indent=1)}")
    try:
        nuevo, _ = _pedir_json_claude(cfg, pedido, procesar, paso="revisor")
        log.info("Guion revisado por Claude (coherencia y oficio)")
        return nuevo
    except Exception as e:  # noqa: BLE001 - se queda el guion original
        log.warning("La revisión del guion falló (%s); uso el original", str(e)[:150])
        return ep


def pedir_json(cfg: dict, texto: str, api_base: str | None = None, procesar=lambda d: d,
               temperatura: float = 1.0, respaldo_claude: bool = True, partes: list | None = None):
    """Le pide un JSON a Gemini. Devuelve (resultado, modelo).
    Varias claves (como en explicativos-bot): GEMINI_API_KEY puede tener varias separadas por coma,
    y GEMINI_API_KEY_PAGO se usa después. Empieza por la primera; si con ella no funciona ningún modelo
    (saturado, sin cuota, clave mala) sigue con la próxima. Si ninguna clave funciona y está Claude,
    el guion lo escribe Claude con tu suscripción para no perder el día."""
    from . import gemini_claves as gk
    todas = cfg["secretos"].get("gemini_keys") or [k for k in [cfg["secretos"].get("gemini_key")] if k]
    claves, bloqueadas = gk.disponibles("texto", todas)   # las inválidas quedan fuera hasta que las cambies
    fallos = list(bloqueadas)
    todas_malas = bool(todas) and not claves
    if not todas:
        fallos.append("Falta GEMINI_API_KEY")
    for n, clave in enumerate(claves):
        try:
            return _pedir_json_con(cfg, clave, texto, api_base, procesar, temperatura, partes)
        except ErrorGuion as e:
            todas_malas = todas_malas and isinstance(e, ErrorClave)
            fallos.append(f"Clave {todas.index(clave) + 1} de {len(todas)} (termina en {clave[-4:]}): {str(e)[:220]}")
            if n + 1 < len(claves):
                log.warning("Gemini no funcionó con la clave %s; pruebo con la siguiente", todas.index(clave) + 1)
    if todas:
        gk.avisar(cfg, "guion", fallos,
                  "Ninguna clave sirvió para esta operación." + (" La escribe Claude." if respaldo_claude else ""))
    if respaldo_claude and cfg.get("claude", {}).get("guion_respaldo", True) and _claude_listo():
        try:
            log.warning("Gemini no respondió con ninguna clave; el guion lo escribe Claude")
            return _pedir_json_claude(cfg, texto, procesar)
        except Exception as e:  # noqa: BLE001 - se informa junto con los fallos de Gemini
            fallos.append(f"Claude (respaldo): {str(e)[:300]}")
    raise (ErrorClave if todas_malas else ErrorGuion)("\n".join(fallos))


def _claude_listo() -> bool:
    from . import claude
    try:
        return claude.disponible()
    except Exception:  # noqa: BLE001
        return False


def _pedir_json_claude(cfg: dict, texto: str, procesar, paso: str = ""):
    import tempfile
    from . import claude, oficio
    lecturas = oficio.archivos(paso) if paso and cfg["guion"].get("oficio", True) else []
    texto = (oficio.aviso(paso) if lecturas else "") + texto
    modelo = cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5")
    sistema = ("Eres un guionista y director experto en telenovelas virales de video corto. Sigue al pie de la "
               "letra las instrucciones del usuario, cuida que todas las escenas sean coherentes entre sí "
               "(mismos lugares, mismo momento, mismos personajes) y responde SOLO con el objeto JSON pedido, "
               "sin texto antes ni después.")
    error = None
    with tempfile.TemporaryDirectory() as carpeta:
        for _ in range(2):
            pedido = texto if error is None else (texto + f"\n\nTu respuesta anterior no sirvió ({error}). "
                                                  "Corrígelo y responde solo el JSON.")
            respuesta = claude.preguntar(sistema, pedido, Path(carpeta), modelo, imagenes=False,
                                         espera=1200 if lecturas else 900, lecturas=lecturas or None)
            try:
                return procesar(claude.extraer_json(respuesta)), modelo
            except (ValueError, ErrorGuion) as e:
                error = str(e)[:300]
    raise ErrorGuion(f"Claude tampoco dio un guion válido: {error}")


def _corto(r: requests.Response) -> str:
    """Motivo en pocas palabras (sin URL ni clave), como en explicativos-bot."""
    cuerpo = r.text.lower()
    c = r.status_code
    if c == 429:
        if any(x in cuerpo for x in ("perday", "per_day", "per day", "daily")):
            return "se acabó la cuota del día (429)"
        if any(x in cuerpo for x in ("spend", "billing", "prepay", "balance")):
            return "límite de gasto o saldo (429)"
        return "demasiadas peticiones por minuto (429)"
    if c == 402:
        return "sin saldo o límite de gasto (402)"
    if c in (500, 502, 503, 504):
        return f"Google saturado ({c})"
    return _motivo(r)


def _pedir_json_con(cfg: dict, clave: str, texto: str, api_base, procesar, temperatura: float,
                    partes: list | None = None):
    cuerpo = {
        "contents": [{"role": "user", "parts": list(partes or []) + [{"text": texto}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": temperatura},
    }
    errores = []
    modelos = list(cfg["guion"]["modelos"])
    probados: set[str] = set()
    descubiertos = False
    pausa = cfg["guion"].get("pausa_saturado", 20)
    from . import gemini_claves as gk
    while modelos:
        modelo = modelos.pop(0)
        if modelo in probados:
            continue
        probados.add(modelo)
        ambito = f"texto:{modelo}"
        b = gk.bloqueo(clave, ambito)
        if b:   # esa clave ya falló con este modelo hace poco (cuota del día, por minuto...): no insistir
            errores.append(f"{modelo}: {b['motivo']} (en espera)")
            if "credencial" in b["motivo"] or "autenticación" in b["motivo"]:
                raise ErrorClave("Google rechazó la clave: " + b["motivo"])
            continue
        for intento in range(3):
            url = (api_base or API).format(modelo=modelo)
            try:
                r = requests.post(url, json=cuerpo, headers={"x-goog-api-key": clave}, timeout=120)
                if r.status_code in (401, 403):
                    # claves nuevas "AQ." : algunas cuentas solo las aceptan como parámetro ?key=
                    r = requests.post(url, json=cuerpo, params={"key": clave}, timeout=120)
                if r.status_code != 200 and r.status_code < 500:
                    gk.registrar(clave, ambito, r)
                elif r.status_code == 200:
                    gk.registrar(clave, ambito, r)
                if r.status_code in (401, 403):
                    raise ErrorClave("Google rechazó la clave: " + _motivo(r)
                                     + " (revisa que esté copiada exacta, sin espacios)")
                if r.status_code in (400, 404):
                    errores.append(f"{modelo}: {r.status_code} {_motivo(r)}")
                    break  # modelo no existe o petición rechazada: pasar al siguiente
                motivo = _corto(r) if r.status_code in (402, 429) else ""
                if "saldo" in motivo or "cuota del día" in motivo:
                    errores.append(f"{modelo}: {motivo}")
                    break  # reintentar no sirve: otro modelo (o la próxima clave)
                if r.status_code == 429 or r.status_code >= 500:
                    errores.append(f"{modelo}: {_corto(r)}")
                    if r.status_code == 429 and intento == 2:
                        break
                    if intento < 2:
                        time.sleep(pausa * (intento + 1))   # saturado: esperar un poco y reintentar
                    continue
                r.raise_for_status()
                datos = r.json()
                texto = "".join(p.get("text", "") for p in datos["candidates"][0]["content"]["parts"])
                return procesar(_extraer_json(texto)), modelo
            except requests.RequestException as e:
                errores.append(f"{modelo}: sin conexión ({type(e).__name__})")
                log.warning("Gemini %s falló: %s", modelo, e)
            except (KeyError, IndexError, ValueError, ErrorGuion) as e:
                if isinstance(e, ErrorClave):
                    raise
                errores.append(f"{modelo}: respuesta inválida ({str(e)[:120]})")
                log.warning("Gemini %s falló: %s", modelo, e)
        if not modelos and not descubiertos:
            descubiertos = True
            nuevos = [m for m in _modelos_disponibles(clave, api_base) if m not in probados]
            if nuevos:
                log.info("Probando modelos que ofrece Google ahora: %s", ", ".join(nuevos))
                modelos.extend(nuevos)
    # resumen corto: un renglón por modelo con su último motivo
    ultimos = {}
    for e in errores:
        ultimos[e.split(":", 1)[0]] = e
    raise ErrorGuion("ningún modelo funcionó — " + "; ".join(list(ultimos.values())[-5:]))


# ---------- subtítulos con lo que de verdad se dijo ----------
PIDE_TRANSCRIPCION = """Transcribe EXACTAMENTE lo que dicen las voces en este audio (español). Es un clip de
una telenovela; el guion decía: "{esperado}". Si dicen lo mismo o casi, usa la ortografía y los signos del
guion; si dicen otra cosa, escribe lo que de verdad se oye. No agregues ruidos, música ni nombres de quién habla.
Responde SOLO con JSON: {{"texto": "lo que se dice", "hay_voz": true}}"""


def transcribir(cfg: dict, ruta_clip: str, esperado: str, api_base: str | None = None) -> str:
    """Devuelve lo que de verdad se dice en el clip (para los subtítulos). Si algo falla, el guion."""
    import base64
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        audio = str(Path(tmp) / "voz.mp3")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", ruta_clip, "-vn", "-ac", "1", "-ar", "16000",
                            "-b:a", "48k", audio], capture_output=True)
        if r.returncode or not Path(audio).exists():
            return esperado
        datos = base64.b64encode(Path(audio).read_bytes()).decode()

    def procesar(d):
        if not isinstance(d, dict) or "texto" not in d:
            raise ErrorGuion("transcripción sin texto")
        return d
    d, _ = pedir_json(cfg, PIDE_TRANSCRIPCION.format(esperado=esperado.replace('"', "'")), api_base, procesar,
                      temperatura=0.0, respaldo_claude=False,
                      partes=[{"inline_data": {"mime_type": "audio/mp3", "data": datos}}])
    texto = re.sub(r"\s+", " ", str(d.get("texto") or "")).strip()
    if d.get("hay_voz") is False or not texto:
        return esperado
    if esperado.rstrip().endswith("...") and not texto.endswith("..."):
        texto = texto.rstrip(".!?, ") + "..."    # el corte del cliffhanger se mantiene
    return texto[:200]
