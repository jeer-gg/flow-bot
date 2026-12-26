"""Qué se guarda entre corridas de GitHub Actions (cada corrida empieza en una máquina vacía).

Se guarda: la sesión de Google (perfil de Chrome sin cachés), el historial de la serie,
y los clips del episodio de hoy si todavía no se envió (para retomar sin gastar créditos).
Todo se cifra con ESTADO_CLAVE antes de subirlo (ver scripts/actions/estado.sh).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# carpetas del perfil que Chrome regenera solo y que pesan mucho
CACHES = {
    "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache", "GraphiteDawnCache",
    "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "CacheStorage", "ScriptCache",
    "component_crx_cache", "extensions_crx_cache", "Crashpad", "Safe Browsing",
    "OptimizationGuidePredictionModels", "optimization_guide_model_store", "screen_ai",
    "WasmTtsEngine", "BrowserMetrics", "Subresource Filter", "hyphen-data",
}
SUELTOS = ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile", "DevToolsActivePort")
LIMITE = 450 * 1024 * 1024  # se sube en pedazos de 45 MB; esto solo evita que el estado crezca sin control
DIAS_RESUMEN = 3
DIAS_CLIPS = 2  # igual que main.DIAS_PARA_RETOMAR (hoy + 2 días atrás)


def _perfil(raiz: Path) -> list[Path]:
    """Perfiles de Chrome de todas las cuentas (perfil-chromium, perfil-chromium-2, ...)."""
    out = []
    for perfil in sorted(raiz.glob("perfil-chromium*")):
        if not perfil.is_dir():
            continue
        for p in perfil.rglob("*"):
            rel = p.relative_to(perfil)
            if any(parte in CACHES for parte in rel.parts) or p.name in SUELTOS or p.is_symlink():
                continue
            if p.is_file():
                out.append(p)
    return out


def _novela(ep: Path, global_: bool) -> list[Path]:
    """Lo que hay que guardar de una carpeta de novela (la de antes, o c1, c2… si cada cuenta hace la suya)."""
    out = [p for p in (ep / "historial.json", ep / "proyecto_flow.txt") if p.exists()]
    if global_:
        out += [p for p in (ep / ".telegram_offset", ep / "tendencias.json", ep / "notas.json") if p.exists()]
    # pausas por "actividad inusual" de Google y marcas de "sin créditos" (valen para la próxima corrida)
    out += sorted(ep.glob(".pausa_google-*")) + sorted(ep.glob(".sin_creditos*"))
    if (ep / "aprendizaje.json").exists():
        out.append(ep / "aprendizaje.json")   # lecciones del director (la fórmula que va mejorando)
    out += sorted(ep.glob("elenco/*/*.png")) + sorted(ep.glob("biblia/*.json"))   # caras y plan de la novela
    dias = sorted((d for d in ep.iterdir() if d.is_dir() and d.name[:4].isdigit()), reverse=True)
    en_novela = not global_
    for n, dia in enumerate(dias):
        est = dia / "estado.json"
        if not est.exists():
            continue
        try:
            enviado = json.loads(est.read_text(encoding="utf-8")).get("enviado")
        except ValueError:
            enviado = True
        if n >= DIAS_RESUMEN and (enviado or not en_novela):
            continue
        out.append(est)
        # episodio a medias: sus clips (ya pagados) para retomarlo; en las novelas por cuenta un episodio
        # tarda varios días, así que se guardan mientras no se termine
        if not enviado and (n <= DIAS_CLIPS or en_novela):
            out += sorted((dia / "clips").glob("*.mp4"))
    return out


def _episodios(raiz: Path) -> list[Path]:
    ep = raiz / "episodios"
    if not ep.exists():
        return []
    out = _novela(ep, True)
    for sub in sorted(ep.glob("c[0-9]*")):
        if sub.is_dir():
            out += _novela(sub, False)
    return out


def seleccionar(raiz: str | Path) -> list[str]:
    raiz = Path(raiz)
    perfil, episodios = _perfil(raiz), _episodios(raiz)
    total = sum(p.stat().st_size for p in perfil + episodios)
    if total > LIMITE:
        # primero se sacrifican los clips (se vuelven a generar), nunca la sesión
        episodios = [p for p in episodios if p.suffix != ".mp4"]
    return [str(p.relative_to(raiz)) for p in perfil + episodios]


if __name__ == "__main__":
    print("\n".join(seleccionar(sys.argv[1])))
