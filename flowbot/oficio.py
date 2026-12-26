"""Oficio de guion de terceros (skills MIT en skills/): qué referencias lee cada paso del guion."""
from __future__ import annotations

from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent / "skills"
_DW = RAIZ / "drama-writer" / "references"
_SW = RAIZ / "screenwriting"

# 26 dic (Jeremi pidió sumar drama-writer y screenwriting-skills): cada paso lee solo lo suyo
ESCRITOR = [_DW / "short-form-drama.md", _DW / "hooks-and-cliffhangers.md", _DW / "natural-dialogue.md",
            _DW / "low-motion-tension.md", _SW / "sw-scene-craft" / "SKILL.md"]
REVISOR = [_DW / "editorial-review.md", _DW / "hooks-and-cliffhangers.md", _DW / "natural-dialogue.md",
           _DW / "ai-video-production.md", _SW / "sw-dialogue" / "SKILL.md"]
BIBLIA = [_DW / "plot-structure.md", _DW / "character-development.md", _DW / "episode-continuity.md",
          _SW / "sw-series-engine-bible" / "SKILL.md", _SW / "sw-character-conflict" / "SKILL.md",
          _SW / "sw-premise-theme" / "SKILL.md"]


def archivos(paso: str) -> list[Path]:
    lista = {"escritor": ESCRITOR, "revisor": REVISOR, "biblia": BIBLIA}.get(paso, [])
    return [p for p in lista if p.exists()]


def aviso(paso: str) -> str:
    """Texto para el pedido: qué leer antes de escribir. Vacío si no están los archivos."""
    rutas = archivos(paso)
    if not rutas:
        return ""
    return ("OFICIO DE GUION: antes de responder, lee con la herramienta Read estos archivos de técnica de "
            "guionistas profesionales y aplica lo que sirva (son guías de oficio; el formato JSON, el idioma, "
            "las reglas de seguridad y las instrucciones de este pedido mandan sobre ellas, y no escribas "
            "archivos ni hagas preguntas):\n" + "\n".join(f"- {p}" for p in rutas) + "\n\n")
