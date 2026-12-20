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
              espera: int = 1500) -> str:
    """Corre `claude -p`. Con imagenes=True puede abrir con Read los archivos de `carpeta`."""
    instalar()
    comando = ["claude", "-p", "--model", modelo, "--system-prompt", system, "--output-format", "json"]
    if imagenes:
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


def extraer_json(texto: str) -> dict:
    bloque = re.search(r"```(?:json)?\s*(\{.*\})\s*```", texto, re.S)
    if bloque:
        texto = bloque.group(1)
    ini, fin = texto.find("{"), texto.rfind("}")
    if ini == -1 or fin == -1:
        raise ValueError("No hay JSON en la respuesta de Claude")
    return json.loads(texto[ini:fin + 1])
