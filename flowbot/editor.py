"""Claude como editor: mira cada clip (un cuadro cada medio segundo), lee los diálogos y decide la
edición completa — dónde entra y sale cada clip, cada corte y zoom (y a qué cara), los subtítulos
de 1-3 palabras y los efectos de sonido. El bot arma el video exactamente con ese plan.
Si Claude no está disponible, montaje.py usa la edición viral automática."""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from . import claude
from .montaje import _cortes_de_escena, _silencios, info

log = logging.getLogger("flowbot.editor")

FUENTE = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
CADA = 0.5   # segundos entre cuadros de la hoja de contacto

SISTEMA = """Eres el editor de video de una telenovela vertical (9:16) con actores adultos.
Lo primero es que la historia SE ENTIENDA: el público tiene que seguir quién habla, a quién y por qué.
Edita como las microdramas que más retienen: ritmo ágil pero limpio, sin mareos.
- Cada clip ya trae sus propios cortes de cámara (multi-shot): respétalos. Tu zoom solo acompaña.
- Tramos de 2 a 4 s. Encuadre casi siempre completo (zoom 1.0 a 1.08); un único empuje a la cara
  (hasta 1.15) en el momento clave de cada clip: la revelación o la reacción fuerte.
- Nunca repitas el mismo instante ni cortes en medio de una frase.
- Subtítulos legibles: la frase dicha en trozos de 3 a 6 palabras, en minúsculas normales con
  mayúscula inicial (como se escribe), cada trozo en pantalla mientras se dice.
- Golpes de sonido solo en el giro y en el cliffhanger; el final congelado en el cliffhanger.
El episodio completo tiene que durar MÁS DE 60 SEGUNDOS: recorta solo silencios, respiraciones y
arranques muertos, nunca acción ni reacciones (cada clip debería quedar de 6,5 a 8 s).

Tu trabajo: decidir la edición COMPLETA de cada clip. Para eso:
1. Abre con Read la hoja de contacto de cada clip (un cuadro cada 0,5 s, con su tiempo escrito encima).
2. Mira dónde están las caras, quién reacciona, cuándo hay un gesto fuerte (shock, llanto, mirada).
3. Usa los tramos con voz que te damos para no cortar NUNCA en medio de una frase.

Reglas:
- "inicio"/"fin": segundos del clip original donde empieza y termina lo que se usa. Quita silencios
  y cuadros muertos del principio y del final, pero deja 0,1 s antes de la primera palabra y 0,3 s
  después de la última. El primer clip empieza fuerte: si arranca quieto, entra directo a la acción.
- "tramos": cubren de 0 a (fin - inicio), en orden, sin huecos, cada uno de 2 a 4 s. En cada tramo
  eliges un encuadre: "zoom" (1.0 = plano completo, hasta 1.15 = más cerca; más zoom pierde nitidez) y
  "zoom_fin" (empuje lento dentro del tramo), y el foco "foco_x"/"foco_y" (0 a 1, posición de la cara
  que importa). Un solo empuje a la cara que reacciona en el momento clave del clip.
- "subtitulos": el diálogo dado, partido en trozos de 3 a 6 palabras (escritura normal), con "desde"/"hasta"
  relativos al inicio recortado y sincronizados con la voz. No inventes palabras ni cambies el diálogo.
- "efectos": "whoosh" (al empezar cada clip menos el primero), "golpe" (en giros y revelaciones, justo
  en el gesto) y "dun" (solo en el último clip, al final, si es cliffhanger). "t" relativo al inicio
  recortado. Úsalos con medida: el exceso cansa.

Responde SOLO con un JSON:
{"clips": [{"n": 1, "inicio": 0.0, "fin": 7.2,
            "tramos": [{"desde": 0.0, "hasta": 1.4, "zoom": 1.0, "zoom_fin": 1.06, "foco_x": 0.5, "foco_y": 0.4}],
            "subtitulos": [{"desde": 0.2, "hasta": 0.7, "texto": "¿Por qué me mentiste?"}],
            "efectos": [{"tipo": "golpe", "t": 3.1}]}],
 "notas": "una frase sobre cómo lo editaste"}"""


def _hoja(ruta: str, destino: Path, dur: float) -> None:
    """Hoja de contacto: un cuadro cada medio segundo con su tiempo, en filas de 8."""
    n = max(1, int(dur / CADA))
    filas = (n + 7) // 8
    texto = (f",drawtext=fontfile={FUENTE}:text='%{{pts\\:hms}}':x=4:y=4:fontsize=18:fontcolor=yellow"
             ":box=1:boxcolor=black@0.6" if Path(FUENTE).exists() else "")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", ruta, "-vf",
                    f"fps=1/{CADA},scale=200:-2,setpts=N*{CADA}/TB{texto},tile=8x{filas}:padding=4",
                    "-frames:v", "1", "-q:v", "4", str(destino)], check=True)


def analizar(clips: list[tuple[str, str]], roles: list[str], carpeta: Path) -> list[dict]:
    datos = []
    for n, (ruta, dialogo) in enumerate(clips, 1):
        i = info(ruta)
        hoja = carpeta / f"clip_{n}.jpg"
        _hoja(ruta, hoja, i["duracion"])
        datos.append({
            "n": n, "hoja": hoja.name, "duracion": round(i["duracion"], 2),
            "rol": roles[n - 1] if n - 1 < len(roles) else "",
            "dialogo": dialogo,
            "voz": [[round(a, 2), round(b, 2)] for a, b in (_silencios(ruta, i["duracion"]) if i["audio"] else [])],
            "cortes_de_camara": [round(c, 2) for c in _cortes_de_escena(ruta)],
        })
    return datos


def _num(x, defecto: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float(x)))
    except (TypeError, ValueError):
        return defecto


def validar(plan_clip: dict, d: dict, ultimo: bool) -> dict:
    """Pone límites al plan de Claude para que nunca rompa el video ni corte una frase."""
    dur = d["duracion"]
    inicio = _num(plan_clip.get("inicio"), 0.0, 0.0, dur - 1.0)
    fin = _num(plan_clip.get("fin"), dur, inicio + 1.0, dur)
    if d["voz"]:   # nunca cortar diálogo
        inicio = min(inicio, max(0.0, d["voz"][0][0] - 0.05))
        fin = max(fin, min(dur, d["voz"][-1][1] + 0.1))
    if fin - inicio < 1.5:
        inicio, fin = 0.0, dur
    largo = fin - inicio
    tramos, t = [], 0.0
    for tr in sorted(plan_clip.get("tramos") or [], key=lambda x: _num(x.get("desde"), 0, 0, 999)):
        a = max(t, _num(tr.get("desde"), t, 0.0, largo))
        b = _num(tr.get("hasta"), a + 1.5, a, largo)
        if a > t + 0.05:   # hueco: lo cubre el tramo anterior o uno neutro
            tramos.append({"desde": t, "hasta": a, "zoom": 1.0, "zoom_fin": 1.04, "foco_x": 0.5, "foco_y": 0.42})
        if b - a < 0.2:
            continue
        z = _num(tr.get("zoom"), 1.0, 1.0, 1.15)
        tramos.append({"desde": a, "hasta": b, "zoom": z, "zoom_fin": _num(tr.get("zoom_fin"), z, 1.0, 1.15),
                       "foco_x": _num(tr.get("foco_x"), 0.5, 0.0, 1.0),
                       "foco_y": _num(tr.get("foco_y"), 0.42, 0.0, 1.0)})
        t = b
    if largo - t > 0.05:
        tramos.append({"desde": t, "hasta": largo + 0.01, "zoom": 1.0, "zoom_fin": 1.05,
                       "foco_x": 0.5, "foco_y": 0.42})
    subs = []
    for s in plan_clip.get("subtitulos") or []:
        texto = str(s.get("texto") or "").strip()[:70]
        a = _num(s.get("desde"), 0.0, 0.0, largo)
        b = _num(s.get("hasta"), a + 0.5, a + 0.2, largo + 0.2)
        if texto:
            subs.append({"desde": a, "hasta": b, "texto": texto})
    efectos = [{"tipo": e["tipo"], "t": _num(e.get("t"), 0.0, 0.0, largo)}
               for e in plan_clip.get("efectos") or [] if e.get("tipo") in ("whoosh", "golpe", "dun")]
    if ultimo and not any(e["tipo"] == "dun" for e in efectos):
        efectos.append({"tipo": "dun", "t": max(0.0, largo - 0.1)})
    return {"inicio": inicio, "fin": fin, "tramos": tramos, "subtitulos": subs, "efectos": efectos,
            "congelar": 1.4 if ultimo else 0.0}


def planear(clips: list[tuple[str, str]], roles: list[str], cfg: dict, carpeta: Path,
            cierre: str = "") -> tuple[list[dict], str]:
    """Devuelve (planes por clip, notas de Claude). Lanza excepción si no se puede."""
    carpeta.mkdir(parents=True, exist_ok=True)
    datos = analizar(clips, roles, carpeta)
    pedido = ("Edita este episodio. Clips en orden (abre cada hoja con Read antes de decidir):\n"
              + json.dumps(datos, ensure_ascii=False, indent=1)
              + f"\n\nEl último clip termina congelado con el cartel \"{cierre or 'FIN'}\".")
    modelo = cfg.get("claude", {}).get("modelo", "claude-sonnet-5-5")
    from . import tendencias
    sistema = SISTEMA + tendencias.bloque_editor(cfg)   # el ritmo de los éxitos de ahora, si se midió
    respuesta = claude.preguntar(sistema, pedido, carpeta, modelo)
    try:
        plan = claude.extraer_json(respuesta)
    except ValueError:   # un JSON roto no tira la edición: se le pide a Claude que lo corrija (sin imágenes)
        arreglado = claude.preguntar("Corrige este JSON para que sea JSON válido. Responde SOLO el JSON, "
                                     "sin explicaciones ni comentarios.", respuesta, carpeta, modelo, imagenes=False)
        plan = claude.extraer_json(arreglado)
    por_n = {int(c.get("n", k + 1)): c for k, c in enumerate(plan.get("clips") or [])}
    if not por_n:
        raise ValueError("Claude no devolvió el plan de los clips")
    planes = [validar(por_n.get(d["n"], {}), d, d["n"] == len(datos)) for d in datos]
    planes = asegurar_minimo(planes, [por_n.get(d["n"], {}) for d in datos], datos,
                             float(cfg.get("montaje", {}).get("minimo_segundos", 61)))
    return planes, str(plan.get("notas") or "")


def asegurar_minimo(planes: list[dict], originales: list[dict], datos: list[dict], minimo: float) -> list[dict]:
    """26 dic (Jeremi: episodios de al menos 1 minuto): si los recortes de Claude dejan el episodio por debajo
    del mínimo, se devuelven primero los finales recortados y luego los arranques, hasta pasarlo."""
    def total() -> float:
        return sum(p["fin"] - p["inicio"] + p.get("congelar", 0.0) for p in planes)
    if total() >= minimo:
        return planes
    ultimo = len(datos)
    for i in sorted(range(len(planes)), key=lambda k: datos[k]["duracion"] - planes[k]["fin"], reverse=True):
        if total() >= minimo:
            break
        if datos[i]["duracion"] - planes[i]["fin"] > 0.05:
            planes[i] = validar(dict(originales[i], inicio=planes[i]["inicio"], fin=datos[i]["duracion"]),
                                datos[i], datos[i]["n"] == ultimo)
    for i in sorted(range(len(planes)), key=lambda k: planes[k]["inicio"], reverse=True):
        if total() >= minimo:
            break
        corrido = planes[i]["inicio"]
        if corrido > 0.05:   # todo lo del clip se corre lo que se agrega al principio
            o = dict(originales[i], inicio=0.0, fin=planes[i]["fin"])
            o["tramos"] = [dict(t, desde=_num(t.get("desde"), 0, 0, 99) + corrido,
                                hasta=_num(t.get("hasta"), 0, 0, 99) + corrido) for t in originales[i].get("tramos") or []]
            o["subtitulos"] = [dict(x, desde=_num(x.get("desde"), 0, 0, 99) + corrido,
                                    hasta=_num(x.get("hasta"), 0, 0, 99) + corrido) for x in originales[i].get("subtitulos") or []]
            o["efectos"] = [dict(x, t=_num(x.get("t"), 0, 0, 99) + corrido) for x in originales[i].get("efectos") or []]
            planes[i] = validar(o, datos[i], datos[i]["n"] == ultimo)
    if total() < minimo:
        log.info("El episodio dura %.1f s aunque no recorte nada (faltan clips)", total())
    return planes
