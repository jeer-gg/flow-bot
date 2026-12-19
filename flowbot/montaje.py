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
           gancho: str = "", cierre: str = "") -> str:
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
        preparar_clip(ruta, str(dst), texto, cfg, arriba, final)
        listos.append(dst)
    lista = carpeta / "lista.txt"
    lista.write_text("".join(f"file '{p.name}'\n" for p in listos), encoding="utf-8")
    unido = carpeta / "unido.mp4"
    _correr(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lista),
             "-c", "copy", "-movflags", "+faststart", str(unido)])
    m = cfg["montaje"]
    if m.get("musica"):
        _correr([
            "ffmpeg", "-y", "-v", "error", "-i", str(unido), "-stream_loop", "-1", "-i", m["musica"],
            "-filter_complex",
            f"[1:a]volume={float(m['volumen_musica'])}[mus];"
            "[0:a][mus]amix=inputs=2:duration=first:dropout_transition=0[a]",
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
