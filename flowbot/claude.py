"""Claude con tu suscripción (Claude Code en modo no interactivo), igual que en explicativos-bot.

El secreto ANTHROPIC_API_KEY puede ser:
- un token de tu suscripción (empieza por "sk-ant-oat", creado con `claude setup-token` o con la
  acción "token_claude"): usa tu plan de Claude, sin pagar nada extra (comparte su límite de uso);
- o una clave de la API ("sk-ant-api..."): también funciona con Claude Code, pero se paga por uso.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

log = logging.getLogger("flowbot.claude")


class LimiteClaude(RuntimeError):
    pass


def clave() -> str:
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def disponible() -> bool:
    return bool(clave())


def instalar() -> None:
    if shutil.which("claude"):
        return
    log.info("Instalando Claude Code...")
    for comando in (["npm", "install", "-g", "@anthropic-ai/claude-code"],
                    ["sudo", "npm", "install", "-g", "@anthropic-ai/claude-code"]):
        if subprocess.run(comando, capture_output=True).returncode == 0 and shutil.which("claude"):
            return
    raise RuntimeError("No se pudo instalar Claude Code")


def preguntar(system: str, texto: str, carpeta: Path, modelo: str, imagenes: bool = True,
              espera: int = 1500, lecturas: list[Path] | None = None) -> str:
    """Corre `claude -p`. Con imagenes=True puede abrir con Read los archivos de `carpeta`; con `lecturas`
    (referencias de oficio de guion) solo puede leer esas carpetas, nada más."""
    instalar()
    comando = ["claude", "-p", "--model", modelo, "--system-prompt", system, "--output-format", "json"]
    if lecturas:
        comando += ["--max-turns", "25", "--allowedTools", "Read", "--disallowedTools",
                    "Glob,Grep,Bash,Edit,Write,NotebookEdit,WebSearch,WebFetch,Task,TodoWrite"]
        for d in sorted({str(Path(x).parent) for x in lecturas} | ({str(carpeta)} if imagenes else set())):
            comando += ["--add-dir", d]
    elif imagenes:
        comando += ["--max-turns", "40", "--allowedTools", "Read", "--add-dir", str(carpeta)]
    else:
        comando += ["--max-turns", "3", "--disallowedTools",
                    "Read,Glob,Grep,Bash,Edit,Write,NotebookEdit,WebSearch,WebFetch,Task,TodoWrite"]
    entorno = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    if clave().startswith("sk-ant-oat"):
        entorno["CLAUDE_CODE_OAUTH_TOKEN"] = clave()
    else:
        entorno["ANTHROPIC_API_KEY"] = clave()
    error = ""
    for intento in range(2):
        try:
            proc = subprocess.run(comando, input=texto, capture_output=True, text=True,
                                  cwd=str(carpeta), env=entorno, timeout=espera)
        except subprocess.TimeoutExpired:
            error = "se pasó del tiempo"
            continue
        salida = proc.stdout.strip()
        try:
            datos = json.loads(salida.splitlines()[-1]) if salida else {}
        except (json.JSONDecodeError, IndexError):
            datos = {}
        resultado = datos.get("result", "") or ""
        error = proc.stderr[-1000:] + " " + (resultado if datos.get("is_error") else "")
        if proc.returncode == 0 and not datos.get("is_error") and resultado:
            return resultado
        if re.search(r"usage limit|limit reached|hit your .{0,20}limit|rate.?limit", error, re.I):
            raise LimiteClaude("Se acabó por ahora el límite de uso de tu plan de Claude")
        if re.search(r"invalid|unauthori|expired|401|authentication", error, re.I):
            raise RuntimeError("El token de Claude no es válido o caducó (corre la acción token_claude). "
                               + error[-300:])
        time.sleep(20)
    raise RuntimeError("Claude no respondió: " + error[-500:])


def _reparar(t: str) -> str:
    t = re.sub(r"(?m)//[^\n\"]*$", "", t)                 # comentarios // al final de línea
    t = re.sub(r",\s*([}\]])", r"\1", t)                   # comas sobrantes
    t = re.sub(r"([:\[,]\s*)(-?)\.(\d)", r"\g<1>\g<2>0.\3", t)   # .5 -> 0.5
    t = re.sub(r"(\d)\.(\s*[,}\]])", r"\1.0\2", t)        # 1. -> 1.0
    t = re.sub(r"\bNaN\b|\bInfinity\b", "null", t)
    return t


def extraer_json(texto: str) -> dict:
    """Saca el JSON de la respuesta aunque venga con texto alrededor o con errores chicos."""
    bloque = re.search(r"```(?:json)?\s*(\{.*\})\s*```", texto, re.S)
    candidatos = [bloque.group(1)] if bloque else []
    ini, fin = texto.find("{"), texto.rfind("}")
    if ini != -1 and fin != -1:
        candidatos.append(texto[ini:fin + 1])
    for c in candidatos:
        for intento in (c, _reparar(c)):
            try:
                return json.loads(intento)
            except json.JSONDecodeError:
                pass
    dec = json.JSONDecoder()   # el primer objeto JSON válido que aparezca
    for m in re.finditer(r"\{", texto):
        try:
            obj, _ = dec.raw_decode(_reparar(texto[m.start():]))
            if isinstance(obj, dict) and obj:
                return obj
        except json.JSONDecodeError:
            continue
    raise ValueError("No hay un JSON válido en la respuesta de Claude")
