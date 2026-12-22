"""Une los clips, les quema subtítulos y (opcional) pone música, con ffmpeg."""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("flowbot.montaje")


MAX_TELEGRAM = 45 * 1024 * 1024


class ErrorMontaje(Exception):
    pass


def _correr(args: list[str]) -> str:
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode != 0:
        raise ErrorMontaje(f"{args[0]} falló:\n{p.stderr[-1500:]}")
    return p.stdout


def info(ruta: str) -> dict:
    out = _correr(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", ruta])
    j = json.loads(out)
    video = next((s for s in j["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise ErrorMontaje(f"{ruta} no tiene video")
    return {
        "duracion": float(j["format"].get("duration") or video.get("duration") or 0),
        "ancho": int(video["width"]),
        "alto": int(video["height"]),
        "audio": any(s["codec_type"] == "audio" for s in j["streams"]),
    }


def _escapar_ass(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _partir(texto: str, max_chars: int = 26) -> str:
    lineas, actual = [], ""
    for w in texto.split():
        if actual and len(actual) + 1 + len(w) > max_chars:
            lineas.append(actual)
            actual = w
        else:
            actual = f"{actual} {w}".strip()
    if actual:
        lineas.append(actual)
    return r"\N".join(lineas)


def _t(seg: float) -> str:
    seg = max(0.0, seg)
    return f"{int(seg // 3600)}:{int(seg % 3600 // 60):02d}:{seg % 60:05.2f}"


def _ass(texto: str, duracion: float, ancho: int, alto: int, ruta: Path,
         arriba: str = "", final: str = "") -> None:
    """Subtítulo abajo; opcional: incógnita grande arriba y cartel final al centro."""
    tam = round(alto * 0.04)
    # cuántas letras caben por línea (letra en negrita ≈ 0.62 del tamaño)
    max_chars = max(10, int((ancho - 100) / (tam * 0.62)))
    tam_g = round(alto * 0.05)
    chars_g = max(8, int((ancho - 80) / (tam_g * 0.66)))
    tam_f = round(alto * 0.065)
    fin = max(0.5, duracion - 0.05)
    eventos = []
    if texto:
        eventos.append(f"Dialogue: 0,{_t(0.1)},{_t(fin)},Base,{_partir(_escapar_ass(texto), max_chars)}")
    if arriba:
        eventos.append(f"Dialogue: 1,{_t(0)},{_t(fin)},Gancho,{_partir(_escapar_ass(arriba), chars_g)}")
    if final:
        eventos.append(f"Dialogue: 2,{_t(max(0, duracion - 1.8))},{_t(fin)},Final,"
                       r"{\fad(200,0)}" + _escapar_ass(final))
    borde = max(3, tam // 10)
    ruta.write_text(
        f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ancho}
PlayResY: {alto}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: Base,DejaVu Sans,{tam},&H00FFFFFF,&H00000000,&H80000000,1,1,{borde},2,2,40,40,{round(alto * 0.22)}
Style: Gancho,DejaVu Sans,{tam_g},&H0000E1FF,&H00000000,&HA0000000,1,3,{borde},0,8,30,30,{round(alto * 0.07)}
Style: Final,DejaVu Sans,{tam_f},&H00FFFFFF,&H000000C0,&H80000000,1,1,{borde + 2},3,5,30,30,0

[Events]
Format: Layer, Start, End, Style, Text
""" + "\n".join(eventos) + "\n",
        encoding="utf-8",
    )


def preparar_clip(entrada: str, salida: str, texto: str, cfg: dict,
                  arriba: str = "", final: str = "") -> None:
    """Normaliza a vertical 720x1280 30fps con audio, y quema los textos."""
    m = cfg["montaje"]
    W, H = m["ancho"], m["alto"]
    i = info(entrada)
    filtro = (
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30"
    )
    ass = Path(salida).with_suffix(".ass")
    texto = texto if m.get("subtitulos") else ""
    if texto or arriba or final:
        _ass(texto, i["duracion"], W, H, ass, arriba, final)
        # rutas con caracteres raros rompen el filtro: usamos ruta relativa desde su carpeta
        filtro += f",subtitles=filename='{ass.name}'"
    args = ["ffmpeg", "-y", "-v", "error", "-i", os.path.abspath(entrada)]
    if not i["audio"]:
        args += ["-f", "lavfi", "-t", str(i["duracion"]), "-i", "anullsrc=r=44100:cl=stereo"]
    args += [
        "-vf", filtro, "-map", "0:v:0", "-map", "0:a:0" if i["audio"] else "1:a:0",
        "-c:v", "libx264", "-preset", m["preset"], "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-shortest",
        os.path.abspath(salida),
    ]
    p = subprocess.run(args, capture_output=True, text=True, cwd=str(ass.parent))
    if p.returncode != 0:
        raise ErrorMontaje(f"ffmpeg falló en {entrada}:\n{p.stderr[-1500:]}")


def montar(clips: list[tuple[str, str]], salida: str, cfg: dict,
           gancho: str = "", cierre: str = "", roles: list[str] | None = None,
           planes: list[dict] | None = None) -> str:
    """clips = [(ruta_mp4, subtítulo), ...]. gancho va arriba en el primer clip,
    cierre ("CONTINUARÁ...") al final del último. Devuelve la ruta del video final."""
    if not clips:
        raise ErrorMontaje("No hay clips para montar")
    carpeta = Path(salida).parent / "montaje"
    carpeta.mkdir(parents=True, exist_ok=True)
    listos = []
    for n, (ruta, texto) in enumerate(clips, 1):
        dst = carpeta / f"parte_{n:02d}.mp4"
        m = cfg["montaje"]
        arriba = gancho if (n == 1 and m.get("texto_gancho", True)) else ""
        final = cierre if (n == len(clips) and m.get("texto_final", True)) else ""
        if m.get("estilo", "viral") == "viral":
            sonidos = _sonidos(carpeta) if m.get("efectos_sonido", True) else None
            rol = (roles or [])[n - 1] if roles and n - 1 < len(roles) else ""
            if planes and n - 1 < len(planes) and planes[n - 1]:
                renderizar_plan(ruta, str(dst), cfg, planes[n - 1], arriba, final, sonidos)
            else:
                preparar_clip_viral(ruta, str(dst), texto, cfg, rol, arriba, final, n == 1, sonidos)
        else:
            preparar_clip(ruta, str(dst), texto, cfg, arriba, final)
        listos.append(dst)
    lista = carpeta / "lista.txt"
    lista.write_text("".join(f"file '{p.name}'\n" for p in listos), encoding="utf-8")
    unido = carpeta / "unido.mp4"
    _correr(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lista),
             "-c", "copy", "-movflags", "+faststart", str(unido)])
    m = cfg["montaje"]
    musica = m.get("musica")
    if musica == "auto":   # fondo dramático generado por el bot (sin derechos de autor)
        musica = generar_musica(str(carpeta / "musica.m4a"), (info(str(unido))["duracion"] or 60) + 2)
    if musica:
        _correr([
            "ffmpeg", "-y", "-v", "error", "-i", str(unido), "-stream_loop", "-1", "-i", musica,
            "-filter_complex",
            f"[1:a]volume={float(m['volumen_musica'])}[mus];"
            "[0:a][mus]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", salida,
        ])
    else:
        os.replace(unido, salida)
    # Telegram no acepta videos de más de 50 MB: si se pasa, se comprime más
    if os.path.getsize(salida) > MAX_TELEGRAM:
        dur = info(salida)["duracion"] or 60
        kbps = int(MAX_TELEGRAM * 8 / 1000 / dur * 0.85) - 128
        tmp = str(Path(salida).with_suffix(".liviano.mp4"))
        _correr(["ffmpeg", "-y", "-v", "error", "-i", salida, "-c:v", "libx264", "-preset", m["preset"],
                 "-b:v", f"{max(kbps, 300)}k", "-maxrate", f"{max(kbps, 300)}k", "-bufsize", f"{2 * max(kbps, 300)}k",
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp])
        os.replace(tmp, salida)
    return salida


# =====================================================================
# Estilo VIRAL (como las novelas virales de referencia: un corte o zoom cada ~1.5 s,
# subtítulos de 1-3 palabras que cambian cada medio segundo, silencios recortados,
# golpes de sonido en los giros y final congelado con zoom + "CONTINUARÁ")
# =====================================================================
import re as _re

ROLES_GOLPE = {"giro", "cliffhanger", "final"}


def _silencios(ruta: str, dur: float) -> list[tuple[float, float]]:
    """Tramos con voz (lo que no es silencio)."""
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", ruta, "-af", "silencedetect=noise=-32dB:d=0.25",
                        "-f", "null", "-"], capture_output=True, text=True)
    ini = [float(x) for x in _re.findall(r"silence_start: (-?[\d.]+)", p.stderr)]
    fin = [float(x) for x in _re.findall(r"silence_end: ([\d.]+)", p.stderr)]
    silencios = [(max(0.0, a), fin[k] if k < len(fin) else dur) for k, a in enumerate(ini)]
    voz, t = [], 0.0
    for a, b in silencios:
        if a - t > 0.12:
            voz.append((t, a))
        t = max(t, b)
    if dur - t > 0.12:
        voz.append((t, dur))
    return voz


def _cortes_de_escena(ruta: str) -> list[float]:
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", ruta, "-vf", "select='gt(scene,0.3)',showinfo",
                        "-an", "-f", "null", "-"], capture_output=True, text=True)
    return [float(x) for x in _re.findall(r"pts_time:([\d.]+)", p.stderr)]


def _segmentos(inicio: float, fin: float, cortes: list[float], maximo: float = 1.6) -> list[tuple[float, float]]:
    """Parte [inicio, fin] en tramos de <= `maximo` s, respetando los cortes que ya trae Veo."""
    puntos = sorted({inicio, fin, *[c for c in cortes if inicio + 0.4 < c < fin - 0.4]})
    segs = []
    for a, b in zip(puntos, puntos[1:]):
        n = max(1, round((b - a) / maximo + 0.49))
        paso = (b - a) / n
        segs += [(a + k * paso, a + (k + 1) * paso) for k in range(n)]
    return segs


ESTILOS_ZOOM = [(1.00, 1.04), (1.10, 1.10), (1.04, 1.07), (1.14, 1.15)]   # suaves: más zoom = menos nitidez


def _tramos_auto(segs: list[tuple[float, float]]) -> list[dict]:
    """Plan automático: alterna empujes suaves y 'punch-in' (simula cambio de cámara en cada tramo)."""
    return [{"desde": a, "hasta": b, "zoom": ESTILOS_ZOOM[k % 4][0], "zoom_fin": ESTILOS_ZOOM[k % 4][1],
             "foco_x": 0.5, "foco_y": 0.42} for k, (a, b) in enumerate(segs)]


def _por_tramo(tramos: list[dict], valor, defecto: str) -> str:
    expr = defecto
    for t in reversed(tramos):
        expr = f"if(between(it,{t['desde']:.3f},{t['hasta']:.3f}),{valor(t)},{expr})"
    return expr


def _expr_zoom(tramos: list[dict], congelar_desde: float | None, fin_total: float) -> str:
    """z por cuadro según el plan de tramos (empuje de zoom0 a zoom_fin dentro de cada tramo)."""
    partes = []
    for t in tramos:
        a, z0, z1 = t["desde"], t["zoom"], t["zoom_fin"]
        d = max(0.01, t["hasta"] - a)
        partes.append((a, t["hasta"], f"({z0}+({z1}-{z0})*(it-{a:.3f})/{d:.3f})"))
    if congelar_desde is not None:   # final congelado: zoom lento hacia la cara
        d = max(0.01, fin_total - congelar_desde)
        partes.append((congelar_desde, fin_total + 1, f"(1.03+0.15*(it-{congelar_desde:.3f})/{d:.3f})"))
    expr = "1"
    for a, b, e in reversed(partes):
        expr = f"if(between(it,{a:.3f},{b:.3f}),{e},{expr})"
    return expr


def _trozos(palabras: list[str]) -> list[str]:
    """Frases de 3-6 palabras que se leen de un vistazo (1 palabra por pantalla no se entendía)."""
    trozos, actual = [], []
    for w in palabras:
        actual.append(w)
        largo = sum(len(x) for x in actual)
        if len(actual) >= 6 or largo >= 26 or (len(actual) >= 2 and w.endswith((".", "?", "!", "...", ","))):
            trozos.append(" ".join(actual))
            actual = []
    if actual:
        trozos.append(" ".join(actual))
    return trozos


def _tiempos_subtitulos(texto: str, voz: list[tuple[float, float]], inicio: float,
                        fin: float) -> list[tuple[float, float, str]]:
    """Reparte los trozos del diálogo sobre los tramos con voz, según su largo."""
    trozos = _trozos(texto.split())
    if not trozos:
        return []
    tramos = [(max(a, inicio), min(b, fin)) for a, b in voz if b > inicio and a < fin] or [(inicio, fin)]
    total = sum(b - a for a, b in tramos)
    pesos = [max(2, len(t)) for t in trozos]
    suma = sum(pesos)
    eventos, acum = [], 0.0

    def en_tiempo(x: float) -> float:   # x = segundos de voz acumulados -> tiempo real
        for a, b in tramos:
            if x <= b - a:
                return a + x
            x -= b - a
        return tramos[-1][1]

    for t, p in zip(trozos, pesos):
        d = total * p / suma
        a, b = en_tiempo(acum), en_tiempo(acum + d)
        eventos.append((a - inicio, max(b - inicio, a - inicio + 0.3), t))
        acum += d
    return eventos


def _frase(t: str) -> str:
    """Escritura normal (no TODO MAYÚSCULAS): se lee mejor una frase entera."""
    t = t.strip()
    if t.isupper():
        t = t.lower()
        t = _re.sub(r"^([¿¡\"'.…]*)(\w)", lambda m: m.group(1) + m.group(2).upper(), t)
        for n in ("rodrigo", "valeria", "leonardo", "fernanda", "aurelio", "toño", "remedios", "paloma",
                  "bruno", "ramírez", "chuy", "chema", "luna"):
            t = _re.sub(rf"\b{n}\b", n.capitalize(), t)
    return t


def _ass_viral(eventos, duracion, ancho, alto, ruta: Path, arriba: str, final: str,
               final_desde: float) -> None:
    tam = round(alto * 0.046)
    tam_g = round(alto * 0.045)
    chars_g = max(8, int((ancho - 80) / (tam_g * 0.66)))
    tam_f = round(alto * 0.07)
    borde = max(4, tam // 8)
    lineas = []
    for a, b, t in eventos:
        lineas.append(f"Dialogue: 0,{_t(a)},{_t(b)},Viral,"
                      r"{\fad(60,60)}" + _partir(_escapar_ass(_frase(t)), max(12, int((ancho - 120) / (tam * 0.6)))))
    if arriba:
        lineas.append(f"Dialogue: 1,{_t(0)},{_t(min(duracion, 4.5))},Gancho,"
                      r"{\fad(0,250)}" + _partir(_escapar_ass(arriba), chars_g))
    if final:
        lineas.append(f"Dialogue: 2,{_t(final_desde + 0.15)},{_t(duracion)},Final,"
                      r"{\fscx60\fscy60\t(0,220,\fscx100\fscy100)}" + _escapar_ass(final))
    ruta.write_text(
        f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ancho}
PlayResY: {alto}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: Viral,DejaVu Sans,{tam},&H00FFFFFF,&H00000000,&H90000000,1,1,{borde},3,2,30,30,{round(alto * 0.24)}
Style: Gancho,DejaVu Sans,{tam_g},&H0000E1FF,&H00000000,&HA0000000,1,3,{borde},0,8,30,30,{round(alto * 0.07)}
Style: Final,DejaVu Sans,{tam_f},&H00FFFFFF,&H000000C0,&H80000000,1,1,{borde + 2},3,5,30,30,0

[Events]
Format: Layer, Start, End, Style, Text
""" + "\n".join(lineas) + "\n",
        encoding="utf-8",
    )


def _sonidos(carpeta: Path) -> dict:
    """Efectos sintéticos (sin derechos de autor): 'whoosh' de transición y golpes dramáticos."""
    s = {"whoosh": carpeta / "whoosh.wav", "golpe": carpeta / "golpe.wav", "dun": carpeta / "dun.wav"}
    if not s["whoosh"].exists():
        _correr(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=0.45:c=pink:a=0.6",
                 "-af", "highpass=f=400,lowpass=f=5000,afade=t=in:d=0.25,afade=t=out:st=0.25:d=0.2,volume=0.5",
                 "-ar", "44100", "-ac", "2", str(s["whoosh"])])
    if not s["golpe"].exists():
        _correr(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=55:d=1.1", "-f", "lavfi",
                 "-i", "anoisesrc=d=0.15:c=brown:a=0.8", "-filter_complex",
                 "[0]afade=t=out:st=0.05:d=1.05,volume=1.6[a];[1]volume=0.7[b];[a][b]amix=inputs=2:duration=longest",
                 "-ar", "44100", "-ac", "2", str(s["golpe"])])
    if not s["dun"].exists():   # "dun, dun, duuun" del cliffhanger
        _correr(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=98:d=0.35", "-f", "lavfi",
                 "-i", "sine=f=92:d=0.35", "-f", "lavfi", "-i", "sine=f=73:d=1.3", "-filter_complex",
                 "[0]afade=t=out:st=0.1:d=0.25[a];[1]afade=t=out:st=0.1:d=0.25,adelay=420|420[b];"
                 "[2]afade=t=out:st=0.3:d=1.0,adelay=840|840[c];[a][b][c]amix=inputs=3:duration=longest,volume=2.2",
                 "-ar", "44100", "-ac", "2", str(s["dun"])])
    return s


def plan_auto(entrada: str, texto: str, cfg: dict, rol: str = "", primero: bool = False,
              final: bool = False) -> dict:
    """La edición viral por reglas (respaldo si Claude no está disponible)."""
    i = info(entrada)
    dur = i["duracion"]
    voz = _silencios(entrada, dur) if i["audio"] else []
    inicio = max(0.0, voz[0][0] - 0.15) if voz and not primero else 0.0
    fin = min(dur, voz[-1][1] + 0.35) if voz else dur
    if fin - inicio < 2.0:
        inicio, fin = 0.0, dur
    largo = fin - inicio
    cortes = [c - inicio for c in _cortes_de_escena(entrada)]
    subs = []
    if texto and cfg["montaje"].get("subtitulos"):
        subs = [{"desde": a, "hasta": b, "texto": t} for a, b, t in _tiempos_subtitulos(texto, voz, inicio, fin)]
    efectos = []
    if not primero:
        efectos.append({"tipo": "whoosh", "t": 0.0})
    if rol in ROLES_GOLPE:
        efectos.append({"tipo": "golpe", "t": 0.05})
    if final:
        efectos.append({"tipo": "dun", "t": max(0.0, largo - 0.1)})
    return {"inicio": inicio, "fin": fin, "tramos": _tramos_auto(_segmentos(0.0, largo, cortes)),
            "subtitulos": subs, "efectos": efectos, "congelar": 1.4 if final else 0.0}


def renderizar_plan(entrada: str, salida: str, cfg: dict, plan: dict, arriba: str = "", final: str = "",
                    sonidos: dict | None = None) -> None:
    """Arma un clip según un plan de edición (del editor Claude o del automático)."""
    m = cfg["montaje"]
    W, H = m["ancho"], m["alto"]
    i = info(entrada)
    inicio, fin = plan["inicio"], plan["fin"]
    largo = fin - inicio
    congela = float(plan.get("congelar") or 0.0) if final or plan.get("congelar") else 0.0
    tramos = plan["tramos"] or _tramos_auto([(0.0, largo)])
    zoom = _expr_zoom(tramos, largo if congela else None, largo + congela)
    fx = _por_tramo(tramos, lambda t: f"{t.get('foco_x', 0.5):.3f}", "0.5")
    fy = _por_tramo(tramos, lambda t: f"{t.get('foco_y', 0.42):.3f}", "0.42")
    subs = [(x["desde"], x["hasta"], x["texto"]) for x in plan.get("subtitulos", [])]
    ass = Path(salida).with_suffix(".ass")
    _ass_viral(subs, largo + congela, W, H, ass, arriba, final, largo)

    # el zoom se hace sobre una copia más grande (lanczos) para no perder nitidez;
    # en Full HD basta 1.5x (más sería muy lento para la máquina de GitHub)
    f = 2 if W < 1000 else 1.5
    ZW, ZH = int(W * f) // 2 * 2, int(H * f) // 2 * 2
    filtro = (f"scale={ZW}:{ZH}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={ZW}:{ZH},setsar=1,fps=30")
    if congela:
        filtro += f",tpad=stop_mode=clone:stop_duration={congela}"
    filtro += (f",zoompan=z='{zoom}':d=1:x='iw*({fx})-iw/zoom*({fx})':y='ih*({fy})-ih/zoom*({fy})'"
               f":s={W}x{H}:fps=30,unsharp=5:5:0.45:5:5:0")
    if congela:   # final congelado en blanco y negro con viñeta, típico del cliffhanger
        filtro += f",hue=s=0:enable='gte(t,{largo:.3f})',vignette=PI/4:enable='gte(t,{largo:.3f})'"
    filtro += f",subtitles=filename='{ass.name}'"

    args = ["ffmpeg", "-y", "-v", "error", "-ss", f"{inicio:.3f}", "-to", f"{fin:.3f}", "-i", os.path.abspath(entrada)]
    if not i["audio"]:
        args += ["-f", "lavfi", "-t", f"{largo:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
    extra = [(e["tipo"], float(e["t"]), {"whoosh": 0.9, "golpe": 1.0, "dun": 1.0}[e["tipo"]])
             for e in plan.get("efectos", []) if sonidos and e.get("tipo") in sonidos]
    for nombre, _, _ in extra:
        args += ["-i", str(sonidos[nombre])]
    voz_in = "0:a" if i["audio"] else "1:a"
    base = 1 if i["audio"] else 2
    af = [f"[{voz_in}]aresample=44100,aformat=channel_layouts=stereo"
          + (f",apad=pad_dur={congela}" if congela else "") + "[v0]"]
    mezcla = ["[v0]"]
    for k, (nombre, cuando, vol) in enumerate(extra):
        ms = int(max(0.0, cuando) * 1000)
        af.append(f"[{base + k}:a]adelay={ms}|{ms},volume={vol}[e{k}]")
        mezcla.append(f"[e{k}]")
    af.append("".join(mezcla) + f"amix=inputs={len(mezcla)}:duration=first:normalize=0[aout]")
    args += ["-filter_complex", f"[0:v]{filtro}[vout];" + ";".join(af),
             "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-preset", m.get("preset_viral", "veryfast"), "-crf", "18",
             # en Full HD, tope de bitrate para que 1+ minuto quepa en los 49 MB de Telegram sin recomprimir
             *(["-maxrate", "4600k", "-bufsize", "9200k"] if W >= 1000 else []),
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
             "-t", f"{largo + congela:.3f}", os.path.abspath(salida)]
    p = subprocess.run(args, capture_output=True, text=True, cwd=str(ass.parent))
    if p.returncode != 0:
        raise ErrorMontaje(f"ffmpeg (viral) falló en {entrada}:\n{p.stderr[-1500:]}")


def preparar_clip_viral(entrada: str, salida: str, texto: str, cfg: dict, rol: str = "",
                        arriba: str = "", final: str = "", primero: bool = False,
                        sonidos: dict | None = None) -> None:
    plan = plan_auto(entrada, texto, cfg, rol, primero, bool(final))
    renderizar_plan(entrada, salida, cfg, plan, arriba, final, sonidos)


def ajustar_peso(ruta: str, max_mb: float = 45.0) -> str:
    """Telegram no acepta videos de más de ~49 MB: si pasa de max_mb, se recomprime al bitrate justo."""
    if os.path.getsize(ruta) <= max_mb * 1024 * 1024:
        return ruta
    dur = info(ruta)["duracion"] or 60
    kbps = max(800, int(max_mb * 8 * 1024 / dur * 0.92) - 160)   # deja sitio al audio
    salida = str(Path(ruta).with_name(Path(ruta).stem + "_tg.mp4"))
    _correr(["ffmpeg", "-y", "-v", "error", "-i", ruta, "-c:v", "libx264", "-preset", "veryfast",
             "-b:v", f"{kbps}k", "-maxrate", f"{kbps * 1.3:.0f}k", "-bufsize", f"{kbps * 2}k",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", salida])
    os.replace(salida, ruta)
    return ruta


# acordes de telenovela (menor, con tensión): La m – Fa – Re m – Mi, 8 s cada uno
ACORDES = [(110.00, 130.81, 164.81), (87.31, 110.00, 130.81), (73.42, 87.31, 110.00), (82.41, 103.83, 123.47)]


def generar_musica(salida: str, duracion: float, seg_acorde: float = 8.0) -> str:
    """Fondo de cuerdas sintéticas: acordes menores lentos con trémolo suave y un bajo que respira."""
    def nota(f: float, peso: float) -> str:
        # cuerda: fundamental + 2 armónicos y un segundo oscilador desafinado (coro)
        return (f"{peso}*(sin(2*PI*{f}*t)+0.5*sin(2*PI*{2 * f}*t)+0.25*sin(2*PI*{3 * f}*t)"
                f"+0.7*sin(2*PI*{f * 1.004}*t))")
    tramos = []
    for i, (a, b, c) in enumerate(ACORDES):
        acorde = "+".join([nota(a, 0.30), nota(b, 0.22), nota(c, 0.18), nota(a / 2, 0.35)])
        tramos.append((i, acorde))
    ciclo = seg_acorde * len(ACORDES)
    expr = "0"
    for i, acorde in reversed(tramos):
        expr = f"if(lt(mod(t\\,{ciclo})\\,{seg_acorde * (i + 1)})\\,{acorde}\\,{expr})"
    # que cada acorde entre y salga suave (sin clics) y respire con un trémolo lento
    envolvente = (f"pow(sin(PI*mod(t\\,{seg_acorde})/{seg_acorde})\\,0.4)"
                  "*(0.85+0.15*sin(2*PI*0.25*t))")
    _correr(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", f"aevalsrc=exprs='0.5*({expr})*{envolvente}':s=44100:d={duracion:.1f}",
             "-af", "lowpass=f=1800,aecho=0.8:0.6:60|180:0.25|0.15,afade=t=in:d=2,"
                    f"afade=t=out:st={max(0.0, duracion - 2.5):.1f}:d=2.5,alimiter=limit=0.7",
             "-ac", "2", "-c:a", "aac", "-b:a", "128k", salida])
    return salida
