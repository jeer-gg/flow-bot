"""Une los clips, les quema subtítulos y (opcional) pone música, con ffmpeg."""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("flowbot.montaje")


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


def _ass(texto: str, duracion: float, ancho: int, alto: int, ruta: Path) -> None:
    fin = max(0.5, duracion - 0.1)
    h, m, s = int(fin // 3600), int(fin % 3600 // 60), fin % 60
    tam = round(alto * 0.04)
    # cuántas letras caben por línea (letra en negrita ≈ 0.62 del tamaño)
    max_chars = max(10, int((ancho - 100) / (tam * 0.62)))
    ruta.write_text(
        f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ancho}
PlayResY: {alto}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: Base,DejaVu Sans,{tam},&H00FFFFFF,&H00000000,&H80000000,1,1,{max(3, tam // 10)},2,2,40,40,{round(alto * 0.22)}

[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.10,{h}:{m:02d}:{s:05.2f},Base,{_partir(_escapar_ass(texto), max_chars)}
""",
        encoding="utf-8",
    )


def preparar_clip(entrada: str, salida: str, texto: str, cfg: dict) -> None:
    """Normaliza a vertical 720x1280 30fps con audio, y quema el subtítulo."""
    m = cfg["montaje"]
    W, H = m["ancho"], m["alto"]
    i = info(entrada)
    filtro = (
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30"
    )
    ass = Path(salida).with_suffix(".ass")
    if m.get("subtitulos") and texto:
        _ass(texto, i["duracion"], W, H, ass)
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


def montar(clips: list[tuple[str, str]], salida: str, cfg: dict) -> str:
    """clips = [(ruta_mp4, subtítulo), ...]. Devuelve la ruta del video final."""
    if not clips:
        raise ErrorMontaje("No hay clips para montar")
    carpeta = Path(salida).parent / "montaje"
    carpeta.mkdir(parents=True, exist_ok=True)
    listos = []
    for n, (ruta, texto) in enumerate(clips, 1):
        dst = carpeta / f"parte_{n:02d}.mp4"
        preparar_clip(ruta, str(dst), texto, cfg)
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
    return salida
