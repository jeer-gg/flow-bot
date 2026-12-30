"""Controla la web de Google Flow con Playwright usando el perfil de Chromium con tu sesión."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import yaml
from playwright.sync_api import Error as PWError
from playwright.sync_api import Locator, Page, sync_playwright

from . import chrome
from .config import RAIZ

log = logging.getLogger("flowbot.flow")


JS_SRCS = """() => Array.from(document.querySelectorAll('video')).map(v =>
    v.currentSrc || v.src || (v.querySelector('source') || {}).src || '').filter(Boolean)"""

JS_BLOB = """async (src) => {
  const r = await fetch(src); const b = await r.blob();
  return await new Promise(ok => { const f = new FileReader();
    f.onload = () => ok(f.result.split(',')[1]); f.readAsDataURL(b); });
}"""

# Anota todo texto que aparece en la página (avisos que duran 2-3 s y se borran)
JS_VIGIA = """() => {
  window.__fbLog = [];
  if (window.__fbObs) window.__fbObs.disconnect();
  window.__fbObs = new MutationObserver(ms => { for (const m of ms) {
    const nodos = m.type === 'characterData' ? [m.target] : Array.from(m.addedNodes);
    for (const n of nodos) { const t = (n.innerText || n.textContent || '').trim();
      if (t) window.__fbLog.push(t.slice(0, 300)); } } });
  window.__fbObs.observe(document.body, {childList: true, subtree: true, characterData: true});
}"""

JS_INVENTARIO ="""() => {
  const sel = 'button,a,[role],textarea,input,[contenteditable="true"],video';
  return Array.from(document.querySelectorAll(sel)).filter(e => {
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  }).slice(0, 400).map(e => ({
    tag: e.tagName.toLowerCase(), role: e.getAttribute('role'),
    aria: e.getAttribute('aria-label'), placeholder: e.getAttribute('placeholder'),
    texto: (e.innerText || e.value || '').trim().slice(0, 80),
    href: e.getAttribute('href'),
  }));
}"""


SESION_ABIERTA, SESION_CERRADA, SESION_DESCONOCIDA = "abierta", "cerrada", "desconocida"
COOKIES_SESION = {"SID", "__Secure-1PSID", "__Secure-3PSID", "SSID", "HSID"}


def _sin_query(src: str) -> str:
    """Las URL firmadas cambian sus parámetros cada tanto: el clip es el mismo."""
    return src.split("?", 1)[0] if src.startswith("http") else src


class ErrorFlow(Exception):
    pass


class SesionCerrada(ErrorFlow):
    pass


def _con_idioma(url: str) -> str:
    """Pide Flow en español (?hl=es-419) aunque la cuenta de Google esté en inglés. Si Google lo ignora,
    no pasa nada: los selectores entienden los dos idiomas."""
    if "google." not in url or "hl=" in url:
        return url
    return url + ("&" if "?" in url else "?") + "hl=es-419"


class SinCreditos(ErrorFlow):
    pass


class ActividadInusual(ErrorFlow):
    """Google dice que vio actividad inusual: hay que parar TODO (seguir lo empeora)."""


class FalloGeneracion(ErrorFlow):
    pass


class FalloAudio(FalloGeneracion):
    """Flow hizo el video pero no pudo ponerle el audio: se reintenta con un solo personaje con voz."""


class NoDescargado(FalloGeneracion):
    """El clip SÍ se generó (créditos gastados) pero no se pudo bajar: no hay que volver a generarlo."""


def _rx(s: str) -> re.Pattern:
    flags = 0
    if s.startswith("(?i)"):
        s, flags = s[4:], re.I
    return re.compile(s, flags)


def _es_mp4(datos: bytes) -> bool:
    return len(datos) > 10_000 and datos[4:8] == b"ftyp"


class Flow:
    def __init__(self, cfg: dict, carpeta_capturas: str, selectores: str | None = None):
        self.cfg = cfg
        self.capturas = Path(carpeta_capturas)
        self.capturas.mkdir(parents=True, exist_ok=True)
        self.sel = yaml.safe_load(Path(selectores or RAIZ / "selectores.yaml").read_text(encoding="utf-8"))
        self.avisos: list[str] = []
        self.huellas: set[str] = set()  # clips ya descargados en esta sesión (nunca repetir uno)
        self._pw = self.ctx = self.page = self.browser = self.chrome = None

    # ---------- ciclo de vida ----------
    def abrir(self) -> None:
        nav = self.cfg["navegador"]
        perfil = nav["perfil"]
        extra = [f"--window-size={nav['ancho']},{nav['alto']}", "--window-position=0,0",
                 "--renderer-process-limit=2", "about:blank"]
        if nav["sin_ventana"]:
            extra.insert(0, "--headless=new")
        self.chrome = chrome.lanzar(self.cfg, perfil, extra, str(self.capturas / "chrome.log"))
        puerto = chrome.esperar_puerto(perfil, self.chrome)
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{puerto}")
        self.ctx = self.browser.contexts[0]
        self.ctx.set_default_timeout(30_000)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def cerrar(self) -> None:
        def cierre_cdp():
            # se le pide a Chrome que se cierre él mismo (guarda cookies como al cerrarlo a mano)
            if self.browser:
                self.browser.new_browser_cdp_session().send("Browser.close")
        for paso in (cierre_cdp, lambda: self.browser and self.browser.close(),
                     lambda: self._pw and self._pw.stop()):
            try:
                paso()
            except Exception:  # noqa: BLE001
                pass
        chrome.cerrar(getattr(self, "chrome", None))  # ya pidió cerrarse arriba; esto solo espera
        self.chrome = None

    def __enter__(self):
        self.abrir()
        return self

    def __exit__(self, *a):
        self.cerrar()

    # ---------- utilidades ----------
    def captura(self, nombre: str) -> str:
        ruta = self.capturas / f"{time.strftime('%H%M%S')}_{nombre}.png"
        try:
            self.page.screenshot(path=str(ruta))
        except PWError:
            return ""
        return str(ruta)

    def _locator(self, spec: dict) -> Locator:
        p: Page = self.page
        if "role" in spec:
            return p.get_by_role(spec["role"], name=_rx(spec["name"])) if "name" in spec else p.get_by_role(spec["role"])
        if "css" in spec:
            return p.locator(spec["css"])
        if "text" in spec:
            return p.get_by_text(_rx(spec["text"]))
        raise ErrorFlow(f"selector inválido: {spec}")

    def buscar(self, clave: str, espera: float = 15, ultimo: bool = False) -> Locator | None:
        """Primer elemento visible entre los candidatos de `clave`.
        ultimo=True devuelve el último visible (útil para menús que se abren encima,
        que suelen ir al final de la página)."""
        fin = time.time() + espera
        while True:
            for spec in self.sel[clave]:
                loc = self._locator(spec)
                try:
                    total = min(loc.count(), 10)
                    orden = range(total - 1, -1, -1) if ultimo else range(total)
                    for i in orden:
                        el = loc.nth(i)
                        if el.is_visible():
                            return el
                except PWError:
                    continue
            if time.time() >= fin:
                return None
            time.sleep(0.5)

    def elegir_ajuste(self, patron: str, espera: float = 6) -> bool:
        """Como elegir, pero solo opciones de menús/ajustes: nunca una sugerencia del agente como
        'Generar con Omni 1.2 Flash (6s, 360p — 6 créditos)', que manda un mensaje y gasta créditos."""
        return self.elegir(patron, espera, evitar=r"(?i)generar con|generate with|prompt_suggestion|edit(ar)? (a |un )?video|"
                                                  r"cr[eé]ditos\)|credits\)")

    def elegir(self, patron: str, espera: float = 6, evitar: str = "") -> bool:
        """Hace clic en la opción visible cuyo nombre coincide (en menús, pestañas, radios...)."""
        rx = _rx(patron)
        fin = time.time() + espera
        while True:
            rx_evitar = _rx(evitar) if evitar else None

            def sirve(el) -> bool:
                if not el.is_visible():
                    return False
                if rx_evitar is None:
                    return True
                try:   # el texto del elemento y el de su botón contenedor
                    t = el.evaluate("e => (e.closest('button,[role=button]') || e).innerText || ''")
                except PWError:
                    t = ""
                return not rx_evitar.search(t or "")
            for rol in ("option", "menuitemradio", "menuitem", "radio", "tab", "button"):
                loc = self.page.get_by_role(rol, name=rx)
                try:
                    for i in range(min(loc.count(), 10)):
                        el = loc.nth(i)
                        if sirve(el):
                            el.click()
                            return True
                except PWError:
                    continue
            loc = self.page.get_by_text(rx)
            try:
                for i in range(min(loc.count(), 10)):
                    if sirve(loc.nth(i)):
                        loc.nth(i).click()
                        return True
            except PWError:
                pass
            if time.time() >= fin:
                return False
            time.sleep(0.4)

    def _texto_pagina(self) -> str:
        try:
            return self.page.inner_text("body", timeout=5000)
        except PWError:
            return ""

    def _srcs(self) -> list[str]:
        try:
            return self.page.evaluate(JS_SRCS)
        except PWError:
            return []

    # ---------- pasos ----------
    def _cookies_google(self) -> bool:
        """¿Hay cookies de sesión de Google? (no depende del diseño de la página)"""
        try:
            nombres = {c["name"] for c in self.ctx.cookies() if "google" in c.get("domain", "")}
        except PWError:
            return False
        return bool(nombres & COOKIES_SESION)

    def estado_sesion(self) -> str:
        """'abierta', 'cerrada' o 'desconocida' (la página cambió y no la reconozco).
        'desconocida' NO dispara un login: avisa con captura para revisar los selectores."""
        self.page.goto(_con_idioma(self.cfg["flow"]["url"]), wait_until="domcontentloaded", timeout=90_000)
        intentos_portada = 0
        fin = time.time() + 90
        while time.time() < fin:
            if "accounts.google.com" in self.page.url:
                # Google pide elegir cuenta: si la cuenta ya está guardada, basta con tocarla
                if self._elegir_cuenta_guardada():
                    time.sleep(3)
                    continue
                return SESION_CERRADA  # pide correo o contraseña: la sesión de Google se cerró
            if self.buscar("nuevo_proyecto", espera=0) or self.buscar("con_sesion", espera=0):
                self.cerrar_bienvenida()
                return SESION_ABIERTA
            portada = self.buscar("sin_sesion", espera=0)
            if portada:
                # La sesión propia de Flow se borra al cerrar el navegador, pero la de Google no:
                # al tocar "Crear con Google Flow" entra solo si Google todavía nos recuerda.
                if intentos_portada >= 2:
                    return SESION_CERRADA
                intentos_portada += 1
                try:
                    portada.click()
                except PWError:
                    pass
                time.sleep(4)
                continue
            time.sleep(1)
        return SESION_DESCONOCIDA if self._cookies_google() else SESION_CERRADA

    def _elegir_cuenta_guardada(self) -> bool:
        """En la pantalla "Elige una cuenta" toca la cuenta ya iniciada (no escribe contraseñas)."""
        if self.page.locator("input[type=password]:visible, input[type=email]:visible").count():
            return False
        cuenta = self.page.get_by_role("link", name=re.compile(r"@gmail\.com|@googlemail\.com", re.I))
        try:
            if cuenta.count() and cuenta.first.is_visible():
                cuenta.first.click()
                return True
            boton = self.page.get_by_role("button", name=re.compile(r"^(continuar|continue)$", re.I))
            if boton.count() and boton.first.is_visible():
                boton.first.click()
                return True
        except PWError:
            pass
        return False

    def sesion_activa(self) -> bool:
        return self.estado_sesion() == SESION_ABIERTA

    def cerrar_bienvenida(self, maximo: int = 6) -> int:
        """Cierra carteles de bienvenida o novedades (solo botones dentro de ventanas emergentes).
        Deja las casillas de correos/encuestas sin marcar."""
        rx = _rx(self.sel.get("bienvenida", "(?!)"))
        cerrados = 0
        for _ in range(maximo):
            boton = None
            for dialogo in ("[role=dialog]", "[role=alertdialog]", "dialog[open]"):
                loc = self.page.locator(dialogo).get_by_role("button", name=rx)
                try:
                    for i in range(min(loc.count(), 5)):
                        if loc.nth(i).is_visible():
                            boton = loc.nth(i)
                            break
                except PWError:
                    continue
                if boton:
                    break
            if not boton:
                break
            try:
                boton.click()
                cerrados += 1
                time.sleep(1.2)
            except PWError:
                break
        # anuncios de novedades ("Introducing ...") que se pueden cerrar con su X
        rx_anuncio = _rx(self.sel.get("cerrar_anuncio", "(?!)"))
        for _ in range(5):
            loc = self.page.get_by_role("button", name=rx_anuncio)
            try:
                visibles = [loc.nth(i) for i in range(min(loc.count(), 6)) if loc.nth(i).is_visible()]
                if not visibles:
                    break
                visibles[0].click()
                cerrados += 1
                time.sleep(0.6)
            except PWError:
                break
        # recorridos tipo "1/3 Welcome to the new Flow... Next / Skip" (no siempre son ventanas)
        rx_saltar = _rx(self.sel.get("saltar_recorrido", "(?!)"))
        for _ in range(3):
            loc = self.page.get_by_role("button", name=rx_saltar)
            try:
                visibles = [loc.nth(i) for i in range(min(loc.count(), 5)) if loc.nth(i).is_visible()]
                if not visibles:
                    break
                visibles[0].click()
                cerrados += 1
                time.sleep(1)
            except PWError:
                break
        if cerrados:
            log.info("Cerré %d cartel(es) de bienvenida", cerrados)
        return cerrados

    def nuevo_proyecto(self) -> None:
        self.cerrar_bienvenida()
        # Preferimos "Proyecto nuevo" (editor con ajustes de modelo/formato); vive en la pestaña Proyectos
        boton = self.buscar("nuevo_proyecto", espera=6)
        if not boton or re.search(r"\b(crear|create)\b", (boton.inner_text(timeout=2000) or ""), re.I):
            try:
                tab = self.page.get_by_role("tab", name=_rx(self.sel.get("pestana_proyectos", "(?!)")))
                if tab.count() and tab.first.is_visible():
                    tab.first.click()
                    time.sleep(2)
                    otro = self.buscar("nuevo_proyecto", espera=10)
                    if otro:
                        boton = otro
            except PWError:
                pass
        if not boton:
            raise ErrorFlow("No encontré cómo empezar un video nuevo (ni 'Nuevo proyecto' ni 'Crear video')")
        boton.click()
        time.sleep(3)
        self.cerrar_bienvenida()
        if not self.buscar("caja_prompt", espera=60):
            raise ErrorFlow("No apareció la caja del prompt al crear el proyecto")

    def abrir_proyecto(self, url: str) -> bool:
        """Vuelve al proyecto de Flow de esta novela (sus personajes y sus videos siguen ahí)."""
        if not url or "/project/" not in url:
            return False
        try:
            self.page.goto(_con_idioma(url), wait_until="domcontentloaded")
        except PWError as e:
            log.info("No pude abrir el proyecto guardado: %s", str(e)[:120])
            return False
        time.sleep(4)
        self.cerrar_bienvenida()
        if "/project/" not in self.page.url or not self.buscar("caja_prompt", espera=45):
            log.info("El proyecto guardado ya no abre (¿se borró?); hago uno nuevo")
            return False
        log.info("Abrí el proyecto de la novela: %s", self.page.url.split("?")[0])
        return True

    def url_proyecto(self) -> str:
        u = self.page.url.split("?")[0]
        return u if "/project/" in u else ""

    def _paso(self, nombre: str, ok: bool) -> None:
        if ok:
            log.info("ajuste ok: %s", nombre)
            return
        msg = f"No pude poner: {nombre}"
        log.warning(msg)
        self.avisos.append(msg)
        if self.cfg["flow"]["estricto_ajustes"]:
            raise ErrorFlow(msg)

    def _patron_modelo(self) -> str:
        m = self.cfg["flow"]["modelo"]
        return "(?i)" + r"\s*[-–]?\s*".join(re.escape(p) for p in re.split(r"\s*[-–]\s*|\s+", m) if p)

    def resumen_video(self) -> str:
        """Texto del botón 'Configuración predeterminada del video' (p. ej. 'Omni 1.2 Flash, 16:9, 1 resultado')."""
        loc = self.page.get_by_role("button", name=_rx(self.sel["video_predeterminado"]))
        try:
            if loc.count() and loc.first.is_visible():
                return re.sub(r"\s+", " ", loc.first.inner_text(timeout=3000))
        except PWError:
            pass
        return ""

    def ajustes_correctos(self, texto: str) -> bool:
        f = self.cfg["flow"]
        n = int(f["salidas_por_prompt"])
        formato = r"\s*:\s*".join(re.escape(x) for x in f["formato"].split(":"))
        base = bool(re.search(self._patron_modelo(), texto) and re.search(formato, texto)
                    and re.search(rf"(?<!\d){n}\s*(resultados?|results?|outputs?)", texto, re.I))
        if not base:
            return False
        # (25 dic: el panel de Flow solo tiene modelo, formato y cantidad; la resolución y duración de Omni
        # se le piden al agente en el texto y se comprueban en el clip que baja)
        return True

    def _ajustar_agente(self) -> bool:
        """Flow con agente: Configuración de agentes → Configuración predeterminada del video →
        modelo, formato y cantidad; luego se VERIFICA leyendo el resumen. Devuelve False si no es este Flow."""
        f = self.cfg["flow"]
        boton = self.page.get_by_role("button", name=_rx(self.sel["config_agentes"]))
        # el proyecto nuevo tarda en cargar ("Creando..."): esperar al panel del agente
        fin = time.time() + float(self.cfg["flow"].get("espera_panel_agente", 45))
        while True:
            try:
                if boton.count() and boton.first.is_visible():
                    break
                if self.buscar("abrir_ajustes", espera=0):   # Flow clásico: no hay agente, no esperar
                    return False
            except PWError:
                pass
            if time.time() >= fin:
                return False
            time.sleep(1)
        self.modo_agente = True
        boton.first.click()
        time.sleep(1.5)
        if not self.ajustes_correctos(self.resumen_video()):
            video = self.page.get_by_role("button", name=_rx(self.sel["video_predeterminado"]))
            if video.count():
                video.first.click()
                time.sleep(1.5)
                self.captura("ajustes_video")
                self.elegir(self.sel["opcion_formato"][f["formato"]], espera=3)
                self.elegir(self.sel["opcion_salidas"].replace("{n}", str(f["salidas_por_prompt"])), espera=3)
                if not self.elegir_ajuste(self._patron_modelo(), espera=3):
                    menu = self.buscar("abrir_modelos", espera=3, ultimo=True)
                    if menu:
                        menu.click()
                        time.sleep(0.8)
                        self.elegir_ajuste(self._patron_modelo(), espera=3)

                time.sleep(1)
                for _ in range(2):   # volver al resumen
                    if self.resumen_video():
                        break
                    if not self.elegir(self.sel["atras"], espera=2):
                        self.page.keyboard.press("Escape")
                    time.sleep(1)
        resumen = self.resumen_video()
        ok = self.ajustes_correctos(resumen)
        self.resumen_verificado = resumen if ok else ""
        log.info("ajustes de video: %r -> %s", resumen, ok)
        self._paso(f"modelo {f['modelo']}, {f['formato']}, {f['salidas_por_prompt']} resultado "
                   f"(Flow muestra: {resumen or 'nada'})", ok)
        if ok:
            # sin esto el agente pide confirmación y nunca genera solo
            self._paso("confirmar antes de generar: Nunca", self.elegir(self.sel["confirmar_nunca"], espera=3))
        self.elegir(self.sel["atras"], espera=2)
        time.sleep(0.5)
        return True

    def ajustar(self) -> None:
        if self._ajustar_agente():
            return
        f = self.cfg["flow"]
        boton = self.buscar("abrir_ajustes", espera=15)
        self._paso("abrir ajustes", boton is not None)
        if boton is None:
            return
        boton.click()
        time.sleep(1)
        self._paso("modo Video", self.elegir(self.sel["opcion_video"]))
        self._paso(f"formato {f['formato']}", self.elegir(self.sel["opcion_formato"][f["formato"]]))
        self._paso(
            f"{f['salidas_por_prompt']} salida por prompt",
            self.elegir(self.sel["opcion_salidas"].replace("{n}", str(f["salidas_por_prompt"]))),
        )
        # modelo: abrir el desplegable y elegir por nombre (espacios y guiones flexibles)
        patron_modelo = "(?i)" + r"\s*[-–]?\s*".join(re.escape(p) for p in re.split(r"\s*[-–]\s*|\s+", f["modelo"]) if p)
        if not self.elegir(patron_modelo, espera=2):
            menu = self.buscar("abrir_modelos", espera=5, ultimo=True)
            if menu:
                menu.click()
                time.sleep(0.8)
            self._paso(f"modelo {f['modelo']}", self.elegir(patron_modelo))
        else:
            self._paso(f"modelo {f['modelo']}", True)
        self.page.keyboard.press("Escape")
        time.sleep(0.5)

    def _escribir_prompt(self, texto: str) -> None:
        caja = self.buscar("caja_prompt", espera=30)
        if not caja:
            raise ErrorFlow("No encontré la caja del prompt")
        self.quitar_capas()   # un panel o menú abierto tapa la caja (24 dic: el panel de voces)
        caja.click()
        tag = caja.evaluate("e => e.tagName.toLowerCase()")
        if tag in ("textarea", "input"):
            caja.fill(texto)
        else:
            # solo se borra si quedó texto: Ctrl+A también podría borrar las fotos y voces ya adjuntadas
            if (caja.inner_text(timeout=3000) or "").strip():
                self.page.keyboard.press("Control+A")
                self.page.keyboard.press("Delete")
            self.page.keyboard.press("End")
            self.page.keyboard.insert_text(texto)

    def _abrir_panel(self) -> bool:
        """Abre el panel de ingredientes con el + de la caja (reintenta: a veces el primer clic no lo abre)."""
        for _ in range(3):
            if self._panel_ingredientes():
                return True
            b = self.page.get_by_role("button", name=re.compile(r"add ingredients|agregar ingredientes|añadir ingredientes", re.I))
            boton = b.first if b.count() and b.first.is_visible() else self._boton_adjuntar()
            if not boton:
                return False
            try:
                if (boton.inner_text(timeout=1000) or "").strip() != "close":
                    boton.click()
            except PWError:
                pass
            for _ in range(4):
                time.sleep(1)
                if self._panel_ingredientes():
                    return True
        return False

    def _boton_adjuntar(self):
        """El "+" de la caja del agente (adjuntar imágenes al mensaje). No el "Add reference" de la memoria."""
        caja = self.buscar("caja_prompt", espera=10)
        if not caja:
            return None
        ok = caja.evaluate("""(caja) => {
            document.querySelectorAll('[data-fb-adjuntar]').forEach(b => b.removeAttribute('data-fb-adjuntar'));
            const rx = /^(add|close|attach_file|add_photo_alternate|add_circle)$/;
            const rxa = /ingredient|agregar|añadir|adjuntar|subir|add|attach|upload/i;
            const fuera = /referenc|reference|memoria|memory|menú|menu|proyecto|project|generar|generation|enviar|send|colecci|collection|tool|herramienta/i;
            let nodo = caja;
            for (let i = 0; i < 5 && nodo; i++, nodo = nodo.parentElement) {
                for (const b of nodo.querySelectorAll('button')) {
                    if (!b.offsetParent) continue;
                    const t = (b.innerText || '').trim(), aria = b.getAttribute('aria-label') || '';
                    if (fuera.test(t) || fuera.test(aria)) continue;
                    if ((rx.test(t) && rxa.test(aria)) || /ingredient/i.test(aria) || (t === 'add' && !aria)) {
                        b.setAttribute('data-fb-adjuntar', '1');
                        return true;
                    }
                }
            }
            return false;
        }""")
        return self.page.locator("[data-fb-adjuntar]").first if ok else None

    def _dialogo(self, rx: str):
        d = self.page.locator("mat-dialog-container, [role=dialog]").filter(has_text=re.compile(rx, re.I))
        try:
            return d.last if d.count() and d.last.is_visible() else None
        except PWError:
            return None

    def _cerrar_dialogos(self) -> None:
        self._cerrar_panel_seguro()
        self.quitar_capas()
        for _ in range(3):
            d = self._dialogo(".")
            if not d:
                return
            try:
                cerrar = d.get_by_role("button", name=re.compile(r"^(close|cerrar|cancel|cancelar)$", re.I))
                if cerrar.count():
                    cerrar.first.click()
                else:
                    self.page.keyboard.press("Escape")
            except PWError:
                self.page.keyboard.press("Escape")
            time.sleep(0.8)

    def _panel_ingredientes(self):
        """El panel de ingredientes que abre el + (no es un diálogo: pestañas Todos/Imágenes/Voces/Cargas,
        "Buscar activos" y, en algunas pestañas, "Subir contenido multimedia")."""
        try:
            ok = self.page.evaluate("""() => {
                document.querySelectorAll('[data-fb-panel]').forEach(e => e.removeAttribute('data-fb-panel'));
                const vis = el => el && el.offsetParent !== null;
                const ancla = [...document.querySelectorAll('input')].find(i => vis(i) &&
                        /search assets|buscar (activos|recursos|elementos)/i.test((i.getAttribute('aria-label') || '') + ' ' + (i.placeholder || '')))
                    || [...document.querySelectorAll('[role=tablist]')].find(t => vis(t) &&
                        /category|categor/i.test(t.getAttribute('aria-label') || ''))
                    || [...document.querySelectorAll('button, [role=button]')].find(x => vis(x) &&
                        /upload media|subir (contenido|archivo|multimedia|medios)/i.test(x.innerText || ''));
                if (!ancla) return false;
                let n = ancla;
                for (let i = 0; i < 12 && n.parentElement; i++) {
                    n = n.parentElement;
                    if (n.querySelector('[role=tablist]') && n.querySelector('input')) { n.setAttribute('data-fb-panel', '1'); return true; }
                }
                ancla.parentElement.setAttribute('data-fb-panel', '1');
                return true;
            }""")
        except PWError:
            return None
        return self.page.locator("[data-fb-panel]").first if ok else None

    def quitar_capas(self) -> None:
        """Cierra cualquier panel o menú flotante que tape la página (el fondo oscuro de Flow bloquea los clics)."""
        for _ in range(3):
            try:
                fondo = self.page.locator(".cdk-overlay-backdrop-showing")
                if not fondo.count():
                    return
                self.page.keyboard.press("Escape")
                time.sleep(0.6)
                if fondo.count():
                    fondo.last.click(position={"x": 5, "y": 5}, timeout=3000)
                    time.sleep(0.6)
            except PWError:
                pass

    def _cerrar_panel(self) -> None:
        """Cierra el panel de ingredientes (el + se vuelve una X mientras está abierto)."""
        for _ in range(2):
            if not self._panel_ingredientes():
                return
            try:
                caja = self.buscar("caja_prompt", espera=2)
                x = self.page.get_by_role("button", name=re.compile(r"add ingredients|agregar ingredientes|ingredient", re.I))
                if x.count() and (x.first.inner_text(timeout=1000) or "").strip() == "close":
                    x.first.click()
                else:
                    self.page.keyboard.press("Escape")
                    if caja:
                        caja.click()
            except PWError:
                self.page.keyboard.press("Escape")
            time.sleep(1)

    def _captura_silenciosa(self, nombre: str) -> None:
        try:
            self.captura(nombre)
        except Exception:  # noqa: BLE001
            pass

    def _cerrar_panel_seguro(self) -> None:
        try:
            self._cerrar_panel()
        except Exception:  # noqa: BLE001
            pass

    def _huella_caja(self) -> int:
        """Tamaño del HTML de la caja del agente (sube cuando se adjunta algo, aunque sea un ícono de voz)."""
        caja = self.buscar("caja_prompt", espera=2)
        if not caja:
            return 0
        try:
            return caja.evaluate("""(caja) => { let n = caja;
                for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement;
                const c = n.cloneNode(true);
                c.querySelectorAll('[data-fb-panel], [role=dialog], [role=tablist]').forEach(e => e.remove());
                return c.innerHTML.length; }""")
        except PWError:
            return 0

    def _miniaturas_caja(self) -> int:
        caja = self.buscar("caja_prompt", espera=2)
        if not caja:
            return 0
        try:
            return caja.evaluate("""(caja) => { let n = caja;
                for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement;
                return [...n.querySelectorAll('img')].filter(im => !im.closest('[data-fb-panel], [role=dialog],' +
                    ' mat-dialog-container, [role=tablist]')).length; }""")
        except PWError:
            return 0

    def _adjuntar_una(self, ruta: str) -> bool:
        """+ de la caja → "Select reference image" → Upload media → (Rights to use this image: I agree, solo
        si lo permitiste en elenco.aceptar_derechos) → elegir la imagen subida. Si algo no cuadra, cierra
        todo y devuelve False (la escena sigue solo con texto)."""
        import shutil
        import tempfile
        nombre = f"fbref_{int(time.time() * 1000) % 10**8}_{Path(ruta).stem}"[:60]
        copia = Path(tempfile.mkdtemp()) / f"{nombre}{Path(ruta).suffix or '.png'}"
        shutil.copy(ruta, copia)
        antes = self._miniaturas_caja()
        agrego = False
        rx_dlg = r"select reference image|seleccionar (una )?imagen de referencia|imagen de referencia|reference image"
        rx_subir = re.compile(r"upload media|subir (contenido|archivo|multimedia|medios)|^\s*(upload\s*)?(subir|upload)\b", re.I)
        try:
            if not self._abrir_panel() and not self._dialogo(rx_dlg):
                log.info("No pude abrir el panel de ingredientes con el + de la caja")
                self._captura_silenciosa("adjuntar_sin_panel")
                return False
            dlg = self._dialogo(rx_dlg)
            zona = dlg or self._panel_ingredientes() or self.page
            def visibles(loc):
                try:
                    return loc.filter(visible=True)
                except Exception:  # noqa: BLE001  (Playwright viejo sin filter(visible=))
                    return loc
            subir = visibles(zona.get_by_role("button", name=rx_subir))
            if not subir.count():
                subir = visibles(zona.locator("[role=menuitem], button, [role=button]").filter(has_text=rx_subir))
            if not subir.count():
                # 25 dic: tras adjuntar un personaje el panel se abre en la pestaña Personajes, que no tiene
                # "Subir contenido": volver a Todos/All
                tab = self.page.get_by_role("tab", name=re.compile(r"^\W*(dashboard)?\s*(todos|all)\s*$", re.I))
                if tab.count():
                    try:
                        tab.first.click()
                        time.sleep(1.2)
                        zona = self._panel_ingredientes() or self.page
                        subir = visibles(zona.get_by_role("button", name=rx_subir))
                        if not subir.count():
                            subir = visibles(zona.locator("[role=menuitem], button, [role=button]").filter(has_text=rx_subir))
                    except PWError:
                        pass
            if not subir.count():
                log.info("No encontré 'Upload media' después del +")
                self._captura_silenciosa("adjuntar_sin_subir")
                self._cerrar_dialogos()
                return False
            with self.page.expect_file_chooser(timeout=12_000) as fc:
                subir.first.click()
            fc.value.set_files(str(copia))
            time.sleep(2)
            derechos = self._dialogo(r"rights to use|derechos (de uso|para usar)|derechos")
            if derechos:
                if not self.cfg.get("elenco", {}).get("aceptar_derechos"):
                    log.info("Flow pide aceptar 'Rights to use this image' y no está permitido: cancelo")
                    derechos.get_by_role("button", name=re.compile(r"cancel|cancelar", re.I)).first.click()
                    self._cerrar_dialogos()
                    return False
                derechos.get_by_role("button", name=re.compile(r"^(i agree|acepto|aceptar|de acuerdo|estoy de acuerdo)$", re.I)).first.click()
                log.info("Acepté 'Rights to use this image' (fotos propias de adultos ficticios)")
            # esperar a que suba y elegirla si el diálogo sigue abierto
            fin = time.time() + 60
            while time.time() < fin:
                time.sleep(2)
                if self._miniaturas_caja() > antes:
                    self._cerrar_dialogos()
                    return True
                dlg = self._dialogo(rx_dlg) or self._panel_ingredientes()
                if not dlg:
                    break
                busca = dlg.locator("input[aria-label], input[type=search], input[placeholder]")
                if busca.count():
                    try:
                        busca.first.fill(nombre)
                        time.sleep(2)
                    except PWError:
                        pass
                try:   # la imagen subida aparece en la lista con su nombre: se elige y "Add to prompt"
                    fila = dlg.get_by_text(nombre[:20], exact=False)
                    if fila.count():
                        fila.first.click()
                        time.sleep(1.2)
                    agregar = self.page.get_by_role("button", name=re.compile(
                        r"add to prompt|agregar a la (instrucci[oó]n|consigna)|añadir a la (instrucci[oó]n|consigna)|"
                        r"usar en la instrucci[oó]n", re.I))
                    if agregar.count() and agregar.first.is_visible():
                        agregar.first.click()
                        agrego = True
                        time.sleep(2)
                        if self._miniaturas_caja() > antes or not self._panel_ingredientes():
                            self._cerrar_dialogos()
                            return True
                except PWError:
                    pass
            ok = self._miniaturas_caja() > antes or agrego
            if not ok:
                log.info("La imagen no quedó adjunta en la caja")
                self._captura_silenciosa("adjuntar_no_quedo")
            self._cerrar_dialogos()
            return ok
        except PWError as e:
            log.info("No pude adjuntar %s: %s", Path(ruta).name, str(e)[:120])
            self._cerrar_dialogos()
            return False
        finally:
            shutil.rmtree(copia.parent, ignore_errors=True)

    def adjuntar_voz(self, voz: str) -> bool:
        """Panel de ingredientes → pestaña Voices → la voz por su nombre → "Add to prompt"."""
        return self._adjuntar_por_nombre(voz, r"voices|voces", "Voz")

    def adjuntar_personaje(self, nombre: str) -> bool:
        """Panel de ingredientes → pestaña Personajes → el personaje (cara, ropa y voz) → "Agregar a la instrucción"."""
        return self._adjuntar_por_nombre(nombre, r"personajes|characters", "Personaje")

    def _adjuntar_por_nombre(self, voz: str, tab_rx: str, que: str) -> bool:
        rx_tab = re.compile(tab_rx, re.I)
        rx_agregar = re.compile(r"add to prompt|agregar a la (instrucci[oó]n|consigna)|añadir a la (instrucci[oó]n|consigna)", re.I)
        antes = self._huella_caja()
        try:
            self._abrir_panel()
            panel = self._panel_ingredientes()
            if not panel:
                log.info("%s %s: el + no abrió el panel de ingredientes", que, voz)
                self._captura_silenciosa("voz_sin_panel")
                return False
            tab = panel.get_by_role("tab", name=rx_tab)
            if not tab.count():
                tab = panel.locator("[role=tab], mat-list-item").filter(has_text=rx_tab)
            if not tab.count():
                log.info("No vi la pestaña %s", tab_rx)
                self._cerrar_dialogos()
                return False
            tab.first.click()
            time.sleep(1.5)
            busca = panel.locator("input[aria-label], input[type=search], input[placeholder]")
            if busca.count():
                busca.first.fill(voz)
                time.sleep(1.5)
            exacto = re.compile(rf"^\s*{re.escape(voz)}\s*$", re.I)
            fila = panel.get_by_text(exacto)
            for _ in range(6):   # la lista de voces tarda en cargar (y puede estar fuera del contenedor)
                if fila.count():
                    break
                fila = self.page.get_by_text(exacto)
                if fila.count():
                    break
                time.sleep(1)
                fila = panel.get_by_text(exacto)
            if not fila.count():
                self._captura_silenciosa(f"{que.lower()}_no_encontrado")
                log.info("No encontré %s %s en Flow", que.lower(), voz)
                self._cerrar_dialogos()
                return False
            fila.first.click()
            time.sleep(1.2)
            agregar = self.page.get_by_role("button", name=rx_agregar)
            if agregar.count() and agregar.first.is_visible():
                agregar.first.click()
                time.sleep(1.5)
                self._cerrar_dialogos()
                log.info("%s %s agregado a la escena", que, voz)
                return True
            ok = self._huella_caja() > antes + 40   # al tocar la voz, Flow a veces la agrega sin "Add to prompt"
            if ok:
                log.info("%s %s agregado a la escena", que, voz)
            else:
                log.info("%s %s: no apareció 'Add to prompt'", que, voz)
                self._captura_silenciosa(f"{que.lower()}_sin_agregar")
            self._cerrar_dialogos()
            return ok
        except PWError as e:
            log.info("No pude agregar %s %s: %s", que.lower(), voz, str(e)[:120])
            self._cerrar_dialogos()
            return False

    def _botones_visibles(self) -> list[str]:
        """Nombres de los botones en pantalla para el registro (sin nada que parezca un correo)."""
        try:
            return self.page.evaluate("""() => [...document.querySelectorAll('button, [role=button]')]
                .filter(b => b.offsetParent).map(b => (b.getAttribute('aria-label') || b.innerText || '').trim().slice(0, 40))
                .filter(t => t && !t.includes('@') && !/cuenta de google|google account/i.test(t)).slice(0, 25)""")
        except PWError:
            return []

    def _describir_personaje(self, descripcion: str) -> bool:
        """En "Personaje nuevo": escribe la descripción y pide la imagen (Nano Banana). En Flow las imágenes
        no gastan créditos: tienen su propio límite diario."""
        rx = re.compile(r"describe tu personaje|describe your character", re.I)
        caja = self.page.get_by_role("textbox", name=rx)
        if not caja.count():
            caja = self.page.get_by_placeholder(rx)
        fin = time.time() + 15   # el formulario puede tardar en un proyecto recién creado
        while not caja.count() and time.time() < fin:
            time.sleep(1)
            caja = self.page.get_by_role("textbox", name=rx)
        if not caja.count():
            log.info("No vi la caja 'Describe tu personaje'; botones a la vista: %s", self._botones_visibles())
            self._captura_silenciosa("personaje_sin_caja")
            return False
        caja.first.click()
        self.page.keyboard.insert_text(descripcion)
        time.sleep(1.5)
        self._captura_silenciosa("personaje_descrito")
        boton = caja.first.evaluate_handle("""c => { let n = c;
            for (let i = 0; i < 8 && n; i++, n = n.parentElement) {
              const b = [...n.querySelectorAll('button')].find(b => !b.disabled && b.offsetParent &&
                /arrow_forward|arrow_upward|iniciar generaci|start generation|^\\s*(generar|generate)\\s*$/i.test(
                  (b.getAttribute('aria-label') || '') + ' ' + b.innerText));
              if (b) return b; }
            return null; }""").as_element()
        if boton:
            boton.click()
        else:
            self.page.keyboard.press("Enter")
        log.info("Pedí a Flow la imagen del personaje (%s)", "botón" if boton else "Enter")
        return True

    _JS_IMAGENES = """() => { const r = [];
        for (const e of document.querySelectorAll('img, canvas, video, [style*="background-image"]')) {
          const c = e.getBoundingClientRect(); if (c.width < 60 || c.height < 60 || !e.offsetParent) continue;
          const bg = (getComputedStyle(e).backgroundImage.match(/url\\("?([^"]+)"?\\)/) || [])[1] || '';
          const src = e.currentSrc || e.src || bg || '';
          if (e.tagName === 'IMG' && !(e.complete && e.naturalWidth > 100)) continue;
          r.push({t: e.tagName, src, x: Math.max(0, c.x), y: Math.max(0, c.y), w: c.width, h: c.height}); }
        return r.sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 40); }"""

    def _imagenes_grandes(self) -> list[dict]:
        try:
            return self.page.evaluate(self._JS_IMAGENES)
        except PWError:
            return []

    def _guardar_imagen_personaje(self, destino: str, antes: set | None = None, espera: float = 90) -> bool:
        """Espera la imagen de la ficha del personaje (la más grande que no estaba antes) y la guarda: es su
        foto fija para las escenas."""
        fin, vistas = time.time() + espera, []
        while True:
            vistas = self._imagenes_grandes()
            nuevas = [i for i in vistas if i["w"] * i["h"] > 40_000 and i["src"] not in (antes or set())]
            if nuevas or time.time() > fin:
                break
            time.sleep(2)
        if not nuevas:
            log.info("No vi la imagen del personaje; en la página: %s",
                     [f"{i['t']} {i['w']:.0f}x{i['h']:.0f}" for i in vistas[:6]] or "ninguna")
            return False
        time.sleep(1.5)
        return self._copiar_imagen(nuevas[0], destino)

    def _copiar_imagen(self, i: dict, destino: str) -> bool:
        cruda = Path(destino).with_suffix(".tmp")
        try:
            datos = b""
            if i["src"].startswith("http"):
                try:
                    r = self.page.context.request.get(i["src"], timeout=60_000)
                    datos = r.body() if r.ok and "image" in r.headers.get("content-type", "") else b""
                except PWError:
                    pass
            if len(datos) <= 5000:
                datos = self.page.screenshot(clip={"x": i["x"], "y": i["y"], "width": i["w"], "height": i["h"]})
            cruda.write_bytes(datos)
            # retrato (nunca una tira alta: elenco.foto la descartaría)
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-i", str(cruda), "-frames:v", "1", "-vf",
                            r"crop=iw:min(ih\,iw*1.5):0:0", destino], check=True, timeout=60)
            log.info("Imagen del personaje guardada (%s %dx%d)", i["t"], i["w"], i["h"])
            return Path(destino).stat().st_size > 5000
        except (PWError, OSError, subprocess.SubprocessError) as e:
            log.info("No pude guardar la imagen del personaje: %s", str(e)[:150])
            return False
        finally:
            cruda.unlink(missing_ok=True)

    _JS_TARJETA = """e => { let n = e;
        for (let i = 0; i < 8 && n && n !== document.body; i++, n = n.parentElement) {
          for (const m of [n, ...n.querySelectorAll('*')]) {
            const c = m.getBoundingClientRect(); if (c.width < 70 || c.height < 70) continue;
            const bg = (getComputedStyle(m).backgroundImage.match(/url\\("?([^"]+)"?\\)/) || [])[1] || '';
            if (m.tagName === 'IMG' ? m.complete && m.naturalWidth > 100 : bg)
              return {t: m.tagName, src: m.currentSrc || m.src || bg, x: c.x, y: c.y, w: c.width, h: c.height}; } }
        return null; }"""

    def _foto_de_tarjeta(self, tarjeta, destino: str) -> bool:
        """El personaje está en Flow pero el bot no tiene su foto: la copia de su miniatura en la sección
        Personajes, sin abrir nada."""
        fin = time.time() + 40
        while time.time() < fin:
            for k in range(min(tarjeta.count(), 4)):
                try:
                    i = tarjeta.nth(k).evaluate(self._JS_TARJETA)
                except PWError:
                    i = None
                if i:
                    return self._copiar_imagen(i, destino)
            time.sleep(2)
        log.info("La miniatura del personaje no tiene imagen todavía")
        self._captura_silenciosa("personaje_sin_miniatura")
        return False

    def crear_personaje(self, nombre: str, foto: str, voz: str = "", info: str = "",
                        descripcion: str = "", guardar_en: str = "") -> bool:
        """Sección Personajes → Personaje nuevo → Subir la foto → nombre → voz → información → Listo.
        Subir una foto no gasta créditos (25 dic, probado con la cuenta en 0). Queda en este proyecto.
        Sin foto y con descripcion, Flow genera la imagen (tampoco gasta créditos) y se copia a guardar_en."""
        if nombre in getattr(self, "personajes_creados", set()):
            return True
        rx = lambda t: re.compile(t, re.I)   # noqa: E731
        try:
            self._cerrar_dialogos()
            sec = self.page.get_by_role("button", name=rx(r"^\W*(accessibility_new)?\s*(personajes|characters)$"))
            if not sec.count() and self.url_proyecto():   # el menú se escondió: se vuelve a abrir el proyecto
                self._captura_silenciosa("personajes_sin_seccion")
                self.abrir_proyecto(self.url_proyecto())
                fin_sec = time.time() + 20
                while not sec.count() and time.time() < fin_sec:
                    time.sleep(1)
            if not sec.count():
                log.info("No vi la sección Personajes")
                return False
            sec.first.click()
            time.sleep(2)
            # proyecto que ya se usó otro día: si el personaje ya está, no se crea otro igual
            ya = self.page.locator("flow-grid-tile-container, [role=group]").filter(
                has_text=re.compile(rf"^\W*(accessibility_new)?\s*{re.escape(nombre)}\s*$", re.I))
            if not ya.count():
                ya = self.page.get_by_text(re.compile(rf"^\s*{re.escape(nombre)}\s*$"))
            if ya.count():
                self.personajes_creados = getattr(self, "personajes_creados", set()) | {nombre}
                log.info("El personaje %s ya estaba en el proyecto", nombre)
                if guardar_en:
                    self._foto_de_tarjeta(ya, guardar_en)
                self._volver_a_todo()
                return True
            nuevo = self.page.get_by_role("button", name=rx(r"personaje nuevo|new character|create character"))
            if not nuevo.count():
                log.info("No vi 'Personaje nuevo'")
                self._captura_silenciosa("personaje_sin_boton")
                self._volver_a_todo()
                return False
            nuevo.first.click()
            time.sleep(2.5)
            antes = {i["src"] for i in self._imagenes_grandes()}   # los ejemplos que trae el formulario
            if not foto and not self._describir_personaje(descripcion):
                self._salir_personaje()
                return False
            copia = Path(tempfile.mkdtemp()) / f"pj_{re.sub(r'\W+', '_', nombre.lower())}{Path(foto).suffix or '.png'}"
            if foto:
                shutil.copyfile(foto, copia)
                subir = self.page.get_by_role("button", name=rx(r"^\W*(upload)?\s*(subir|upload)$"))
                with self.page.expect_file_chooser(timeout=12_000) as fc:
                    subir.first.click()
                fc.value.set_files(str(copia))
                time.sleep(3)
            derechos = self._dialogo(r"rights to use|derechos (de uso|para usar)|derechos") if foto else None
            if derechos:
                if not self.cfg.get("elenco", {}).get("aceptar_derechos"):
                    derechos.get_by_role("button", name=rx(r"cancel|cancelar")).first.click()
                    self._salir_personaje()
                    return False
                derechos.get_by_role("button", name=rx(r"^(i agree|acepto|aceptar|de acuerdo|estoy de acuerdo)$")).first.click()
            # la ficha del personaje aparece con "Selecciona una voz" cuando la foto terminó de subir
            ficha = self.page.get_by_role("button", name=rx(r"selecciona(r)? una voz|select a voice"))
            rx_famoso = rx(r"prominent people|personas (conocidas|famosas|destacadas)|figuras p[uú]blicas")
            fin = time.time() + (60 if foto else self.cfg.get("elenco", {}).get("espera_imagen", 150))
            while time.time() < fin and not (ficha.count() and ficha.first.is_visible()):
                if self.page.get_by_text(rx_famoso).count():
                    # 26 dic: "Flow doesn't support uploading or referencing photos of prominent people":
                    # esa cara (aunque sea inventada) no se puede usar como referencia en esta cuenta
                    log.info("Flow no acepta la foto de %s (la toma por persona famosa)", nombre)
                    self.fotos_bloqueadas = getattr(self, "fotos_bloqueadas", set()) | {nombre}
                    self._salir_personaje()
                    return False
                time.sleep(1.5)
            if not ficha.count():
                log.info("La foto de %s no terminó de %s", nombre, "subir" if foto else "generarse en Flow")
                self._captura_silenciosa("personaje_sin_ficha")
                self._salir_personaje()
                return False
            if not foto:
                time.sleep(3)
                self._captura_silenciosa("personaje_generado")
                lista_img = self._guardar_imagen_personaje(guardar_en, antes) if guardar_en else True
                self._captura_silenciosa("personaje_con_imagen")
                if not lista_img:
                    log.info("La imagen de %s no quedó guardada en el bot (en Flow sí)", nombre)
            campos = self.page.locator("input[type=text], input:not([type])")
            for k in range(campos.count()):
                c = campos.nth(k)
                etiqueta = (c.get_attribute("aria-label") or "") + (c.get_attribute("placeholder") or "")
                if c.is_visible() and re.search(r"(?i)nombre|name", etiqueta):   # nunca el título del proyecto
                    c.fill(nombre)
                    c.press("Enter")
                    time.sleep(1)
                    break
            if voz:
                ficha.first.click()
                time.sleep(2)
                self._captura_silenciosa("personaje_voces")   # para revisar en el reporte cómo es la lista real
                fila = self.page.get_by_text(re.compile(rf"^\s*{re.escape(voz)}\s*$", re.I))
                if fila.count():
                    fila.first.click()
                    time.sleep(1.2)
                    self.voz_en_personaje = getattr(self, "voz_en_personaje", set()) | {nombre}
                    for t in (r"agregar al personaje|add to character", r"^(listo|done|seleccionar|select)$"):
                        b = self.page.get_by_role("button", name=rx(t))
                        if b.count() and b.first.is_visible():
                            b.first.click()
                            time.sleep(1.5)
                            break
                else:
                    log.info("No encontré la voz %s para %s", voz, nombre)
                    self.page.keyboard.press("Escape")
            if info:
                caja = self.page.get_by_role("textbox", name=rx(r"c[oó]mo act[uú]a|how .* acts|informaci[oó]n|info"))
                if not caja.count():
                    caja = self.page.locator("textarea")
                if caja.count():
                    caja.first.fill(info[:900])
            listo = self.page.get_by_role("button", name=rx(r"^\s*(listo|done)\s*$"))
            listo.first.click()
            time.sleep(3)
            hecho = self.page.get_by_text(re.compile(rf"\b{re.escape(nombre)}\b")).count() > 0
            if hecho:
                self.personajes_creados = getattr(self, "personajes_creados", set()) | {nombre}
                log.info("Personaje %s creado en Flow (foto%s)", nombre, f" + voz {voz}" if voz else "")
            self._volver_a_todo()
            return hecho
        except PWError as e:
            log.info("No pude crear el personaje %s: %s", nombre, str(e)[:150])
            self._captura_silenciosa("personaje_error")
            self._salir_personaje()
            return False

    def _salir_personaje(self) -> None:
        for t in (r"^(atr[aá]s|back)$", r"^\s*(listo|done)\s*$"):
            try:
                b = self.page.get_by_role("button", name=re.compile(t, re.I))
                if b.count() and b.first.is_visible():
                    b.first.click()
                    time.sleep(1.5)
                    break
            except PWError:
                pass
        self._volver_a_todo()

    def _volver_a_todo(self) -> None:
        """De la sección Personajes a 'Todos los elementos' (ahí aparecen las miniaturas de los videos: si la
        cuadrícula se queda filtrada en Personajes, el bot no vería el video nuevo y esperaría en vano)."""
        try:
            b = self.page.get_by_role("button", name=re.compile(
                r"todos los elementos|all media|all items|^\W*(dashboard)?\s*(todos|all)\s*$", re.I))
            if not b.count():   # por el ícono, dentro del grupo de filtros (sirve en cualquier idioma)
                grupo = self.page.get_by_role("group", name=re.compile(r"filtro|filter", re.I))
                b = grupo.locator("button").filter(has_text=re.compile(r"^\s*dashboard\s*$"))
            if b.count() and b.first.is_visible():
                b.first.click(timeout=5000)
                time.sleep(1.5)
        except PWError:
            pass

    def adjuntar(self, refs: list[dict]) -> list[dict]:
        """Adjunta las imágenes de referencia al mensaje del agente. Devuelve las que entraron."""
        puestas = []
        # primero las imágenes; las voces solo si entró alguna imagen (24 dic: Flow no acepta audio sin una
        # referencia visual y el agente se quedaba preguntando en vez de generar)
        refs = [r for r in refs if not r.get("voz")] + [r for r in refs if r.get("voz")]
        refs = [r for r in refs if not r.get("voz")] + [r for r in refs if r.get("voz")][:1]   # Veo Lite: 1 audio
        # personajes de Flow primero (cara + ropa + voz juntos); si no se pueden crear, va su foto suelta
        personajes = [r for r in refs if r.get("personaje")]
        refs = [r for r in refs if not r.get("personaje")]
        for r in personajes:
            if (self.crear_personaje(r["personaje"], r["ruta"], r.get("voz_pj", ""), r.get("info", ""))
                    and self.adjuntar_personaje(r["personaje"])):
                puestas.append(r)
            elif r["ruta"] and r["personaje"] not in getattr(self, "fotos_bloqueadas", set()):
                refs.insert(0, {"ruta": r["ruta"], "es": r["es_foto"]})
        con_voz = getattr(self, "voz_en_personaje", set())
        refs = [r for r in refs if not (r.get("voz") and r.get("quien") in con_voz
                                        and any(p.get("personaje") == r["quien"] for p in puestas))]   # ya va en el personaje
        for r in refs:
            if r.get("voz"):
                if any(not p.get("voz") for p in puestas) and self.adjuntar_voz(r["voz"]):
                    puestas.append(r)
                continue
            if self._adjuntar_una(r["ruta"]):
                puestas.append(r)
                time.sleep(4)   # que termine de subir antes de la siguiente
        if refs:
            log.info("Referencias adjuntadas: %d de %d", len(puestas), len(refs))
        return puestas

    def generar(self, prompt: str, destino: str, refs: list[dict] | None = None) -> str:
        """Genera un clip y lo guarda en `destino`. Devuelve la ruta.
        refs: imágenes de referencia (caras del elenco, último cuadro) que se adjuntan al agente."""
        self._volver_a_todo()   # la cuadrícula sin filtro: si no, el video nuevo no se ve
        antes = {_sin_query(x) for x in self._srcs()}
        rx_cred, rx_fallo = _rx(self.sel["texto_sin_creditos"]), _rx(self.sel["texto_fallo"])
        rx_raro = _rx(self.sel.get("texto_actividad_inusual", "(?i)unusual activity|actividad inusual"))

        self.ultimas_puestas = []
        if refs and getattr(self, "modo_agente", False):
            from .elenco import nota_prompt
            puestas = self.adjuntar(refs)
            self.ultimas_puestas = puestas
            if puestas:
                prompt = nota_prompt(puestas) + " " + prompt
        texto = prompt
        if getattr(self, "modo_agente", False) and self.cfg["flow"].get("prefijo_agente"):
            texto = self.cfg["flow"]["prefijo_agente"].strip() + "\n\n" + prompt
            calidad = self._pedido_calidad()
            if calidad:
                texto = calidad + " " + texto
        self._escribir_prompt(texto)
        sel_tile = self.sel.get("tile_video", "flow-grid-tile-container")
        try:  # marca las miniaturas que ya había: la nueva será la que no tenga marca
            self.page.evaluate("s => document.querySelectorAll(s).forEach(t => t.dataset.fbViejo = '1')", sel_tile)
        except PWError:
            pass
        self.page.evaluate(JS_VIGIA)  # desde aquí anota cada aviso nuevo
        time.sleep(1.5)   # que Flow registre el texto antes de enviar (si no, el clic no hace nada)
        agente = getattr(self, "modo_agente", False)
        if agente:
            self._enviar_agente(texto, sel_tile)
        else:
            boton = self.buscar("boton_generar", espera=10)
            if boton and boton.is_enabled():
                boton.click()
            else:
                self.page.keyboard.press("Enter")

        fin = time.time() + self.cfg["flow"]["espera_maxima_segundos"]
        inicio_espera, respondido, reintentado, errores_vistos = time.time(), False, False, 0
        umbral = min(45, max(4, self.cfg["flow"]["espera_maxima_segundos"] * 0.2))   # cuándo mirar si preguntó
        ultima_mirada = 0.0
        while time.time() < fin:
            time.sleep(1)
            if agente and self._clip_de_miniatura(sel_tile, antes, destino):
                return destino
            if agente and time.time() - inicio_espera > umbral and time.time() - ultima_mirada > min(15, umbral):
                ultima_mirada = time.time()
                pregunta = self._pregunta_del_agente(texto, sel_tile)
                cola = self._respuesta_del_agente(texto, sel_tile)
                if cola and rx_cred.search(cola):
                    # 25 dic: "Necesitas 10 créditos… solo te quedan 6" y ofrece Omni 360p: nunca aceptar otro modelo
                    raise SinCreditos("Flow dice que no quedan créditos suficientes: " + cola[:200])
                n_err = len(re.findall(r"(?i)se produjo un error|something went wrong|an error occurred|"
                                       r"ocurri[oó] un error", cola or ""))
                if n_err > errores_vistos:
                    errores_vistos = n_err
                    # 26 dic: "Se produjo un error. Vuelve a intentarlo" (cuentas 2 y 3). Contestarle "genera con
                    # el prompt anterior" no sirve (el agente pierde el prompt): se usa su botón Reintentar una vez;
                    # si vuelve a fallar, se trata como bloqueo y la escena se reintenta sin referencias.
                    if not reintentado and self._clic_reintentar():
                        reintentado = True
                        log.info("El agente de Flow dio error: toqué Reintentar")
                        inicio_espera = time.time()
                        fin = max(fin, time.time() + self.cfg["flow"]["espera_maxima_segundos"])
                        continue
                    raise FalloGeneracion("El agente de Flow dio error con esta escena (bloqueo probable por las "
                                          "referencias); la reintento sin fotos")
                if pregunta and not respondido:
                    # 24 dic: el agente preguntó qué hacer con las voces y el bot esperó 10 min por cuenta
                    log.info("El agente preguntó algo en vez de generar: %s", pregunta[:200])
                    respondido = True
                    f_ = self.cfg["flow"]
                    calidad = f" en {f_['resolucion']}" if f_.get("resolucion") else ""
                    respuesta = (f"Sí: genera ahora 1 solo video con el prompt anterior, solo con {f_['modelo']}{calidad} "
                                 "(no cambies de modelo ni de calidad). Si alguna referencia adjunta no es "
                                 "compatible, ignórala. No hagas más preguntas.")
                    self._escribir_prompt(respuesta)
                    time.sleep(1.5)
                    self._enviar_agente(respuesta, sel_tile)
                    texto = respuesta
                    inicio_espera = time.time()
                    fin = max(fin, time.time() + self.cfg["flow"]["espera_maxima_segundos"])
                elif pregunta and respondido and time.time() - inicio_espera > umbral:
                    raise ErrorFlow("El agente de Flow sigue preguntando en vez de generar: " + pregunta[:250])
            if agente and self._miniatura_con(sel_tile, rx_raro):
                raise ActividadInusual("Google avisa de actividad inusual en esta cuenta")
            if agente and self._miniatura_bloqueada(sel_tile):
                if not self._sigue_bloqueada(sel_tile):   # era un video: devolverlo a "nuevo" y bajarlo
                    log.info("Falsa alarma de bloqueo: la miniatura terminó siendo video")
                    try:
                        self.page.evaluate("s => document.querySelectorAll(s + '[data-fb-bloq]').forEach(t => "
                                           "{ delete t.dataset.fbViejo; delete t.dataset.fbBloq; })", sel_tile)
                    except PWError:
                        pass
                    continue
                aviso = getattr(self, "ultimo_bloqueo", "")
                if re.search(r"(?i)generar el audio|generate (the )?audio|audio generation", aviso):
                    # 27 dic: "No se pudo generar el audio" no es un bloqueo de la escena (cuenta 1, escena 7)
                    raise FalloAudio("Flow no pudo generar el audio de la escena; la reintento solo con el "
                                     "personaje que habla. Flow dice: " + aviso[:200])
                raise FalloGeneracion("Google bloqueó la escena por sus filtros de seguridad; la reintento "
                                      "más suave. Flow dice: " + aviso[:200])
            nuevos = [x for x in self._srcs() if _sin_query(x) not in antes]
            for src in nuevos:
                time.sleep(2)  # que termine de asentarse el elemento
                if self.descargar(src, destino):
                    return destino
                antes.add(_sin_query(src))  # era un clip viejo con otra URL: seguir esperando
            try:
                entradas = self.page.evaluate("() => window.__fbLog || []")
            except PWError:
                entradas = []
            # Flow repite el prompt en la tarjeta del clip: lo quitamos para que una palabra
            # del guion (p. ej. "failed") no se confunda con un aviso de error
            aparecido = "\n".join(e.replace(prompt, "") for e in entradas if prompt[:60] not in e)
            if rx_raro.search(aparecido):
                raise ActividadInusual("Google avisa de actividad inusual en esta cuenta")
            if rx_cred.search(aparecido):
                raise SinCreditos("Flow dice que no quedan créditos")
            if rx_fallo.search(aparecido):
                raise FalloGeneracion("Flow marcó la generación como fallida")
        if agente:
            # con el agente, reintentar a ciegas puede gastar créditos en videos que no vemos: parar siempre
            try:
                nuevas = self.page.locator(f"{sel_tile}:not([data-fb-viejo])").count()
            except PWError:
                nuevas = -1
            detalle = ("Flow tiene una miniatura nueva que no terminó o no pude abrir" if nuevas > 0 else
                       "el agente no creó ningún video (quizás respondió con una pregunta o rechazó la escena)")
            raise ErrorFlow(f"Mandé la escena al agente pero en {self.cfg['flow']['espera_maxima_segundos'] // 60} "
                            f"min no conseguí el video: {detalle}. Me detengo para no gastar créditos; "
                            "te mando lo que se ve en Flow.")
        raise FalloGeneracion("Se acabó el tiempo de espera del clip")

    def _miniatura_con(self, sel_tile: str, rx) -> bool:
        try:
            return any(rx.search(t) for t in self.page.locator(f"{sel_tile}:not([data-fb-viejo])").all_inner_texts())
        except PWError:
            return False

    def _sigue_bloqueada(self, sel_tile: str) -> bool:
        """Confirma el bloqueo 8 s después: si en ese tiempo la miniatura se volvió video, no era bloqueo."""
        time.sleep(8)
        try:
            return not self.page.evaluate("""s => [...document.querySelectorAll(s + '[data-fb-bloq]')].some(t =>
                t.querySelector('video') || /play_circle|play_arrow/.test(t.innerText || ''))""", sel_tile)
        except PWError:
            return True

    def _miniatura_bloqueada(self, sel_tile: str) -> bool:
        """La miniatura nueva dice 'No se pudo completar la acción / This result was blocked…'.
        25 dic: en las cuentas en inglés se marcaron como "bloqueados" videos que sí se hicieron (y gastaron
        créditos). Solo cuenta si la miniatura NO tiene video ni ícono de reproducir."""
        rx = _rx(self.sel.get("tile_bloqueado", "no se pudo completar|was blocked"))
        try:
            textos = self.page.evaluate("""s => [...document.querySelectorAll(s)].map((t, i) => [i,
                (!t.dataset.fbViejo && !t.querySelector('video')
                 && !/play_circle|play_arrow|\\d{1,3}\\s?%|generating|generando|in progress|en curso/i.test(t.innerText || ''))
                ? (t.innerText || '') : ''])""", sel_tile)
        except PWError:
            return False
        for i, t in textos:
            if t and rx.search(t):
                self.ultimo_bloqueo = " ".join(t.split())[:300]
                log.info("Miniatura marcada como bloqueada: %s", self.ultimo_bloqueo)
                try:  # que no se cuente de nuevo; la bloqueada queda marcada para confirmarla
                    self.page.evaluate("""([s, i]) => document.querySelectorAll(s).forEach((t, j) => {
                        t.dataset.fbViejo = '1'; if (j === i) t.dataset.fbBloq = '1'; else delete t.dataset.fbBloq; })""",
                        [sel_tile, i])
                except PWError:
                    pass
                return True
        return False

    def _clip_de_miniatura(self, sel_tile: str, antes: set, destino: str) -> bool:
        """Flow con agente: el video nuevo aparece como miniatura. Cuando está lista (ícono de play),
        se intenta: pasar el mouse, abrirla, y por último Más opciones → Descargar."""
        nuevas = self.page.locator(f"{sel_tile}:not([data-fb-viejo])")
        try:
            if not nuevas.count():
                return False
            tile = nuevas.first
            texto = tile.inner_text(timeout=2000) or ""
            # ojo: el ícono de play sale también mientras genera ("play_circle 18%"): listo = sin porcentaje
            if self.sel.get("tile_listo", "play_circle") not in texto or re.search(r"(?m)^\s*\d{1,3}\s*%\s*$", texto):
                return False
        except PWError:
            return False
        intentos = int(tile.get_attribute("data-fb-intentos") or 0) if tile else 0
        time.sleep(2)
        url_antes = self.page.url

        def probar_srcs() -> bool:
            for src in [x for x in self._srcs() if _sin_query(x) not in antes
                        and not re.search(r"(?i)^data:image|\.(png|jpe?g|webp|gif)(\?|$)", x)]:
                try:
                    if self.descargar(src, destino):
                        return True
                except FalloGeneracion as e:
                    log.warning("miniatura: %s", e)
                antes.add(_sin_query(src))
            return False

        ok = False
        try:
            tile.hover()
            time.sleep(2)
            ok = probar_srcs()
            if not ok:
                tile.click()
                time.sleep(4)
                if self._generando_en_visor():
                    log.info("El video todavía se está generando; sigo esperando")
                    self._volver(url_antes)
                    return False
                ok = probar_srcs()
                if not ok:   # visor del video: botón "Descargar contenido multimedia"
                    datos = self._descargar_con_boton()
                    ok = self._guardar_si_nuevo(datos, destino)
            if not ok:
                self._volver(url_antes)
                ok = self._descargar_por_menu(tile, destino)
        except PWError as e:
            log.warning("No pude abrir la miniatura: %s", e)
        finally:
            self._volver(url_antes)
        if not ok and intentos < 2:
            # a veces la miniatura dice lista un momento antes de que el archivo exista: reintentar luego
            try:
                tile.evaluate(f"t => t.dataset.fbIntentos = '{intentos + 1}'")
            except PWError:
                pass
            time.sleep(15)
            return False
        if not ok:
            raise ErrorFlow("El video se generó (lo veo en el proyecto) pero no pude bajarlo. "
                            "Te mando lo que se ve en Flow.")
        try:
            tile.evaluate("t => t.dataset.fbViejo = '1'")
        except PWError:
            pass
        return True

    def _generando_en_visor(self) -> bool:
        try:
            return bool(self.page.get_by_text(_rx(self.sel.get(
                "generando_visor", "(?i)mientras se genera|while generating|generando"))).count())
        except PWError:
            return False

    def _guardar_si_nuevo(self, datos: bytes, destino: str) -> bool:
        if not _es_mp4(datos):
            return False
        huella = hashlib.sha256(datos).hexdigest()
        if huella in self.huellas:
            return False
        self.huellas.add(huella)
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        Path(destino).write_bytes(datos)
        return True

    def _descargar_por_menu(self, tile, destino: str) -> bool:
        try:
            tile.hover()
            mas = tile.get_by_role("button", name=_rx(self.sel["tile_mas_opciones"]))
            if not mas.count():
                return False
            mas.first.click()
            time.sleep(1)
            with self.page.expect_download(timeout=120_000) as d:
                if not self.elegir(self.sel["descargar"][0]["name"], espera=5):
                    raise PWError("sin opción Descargar")
                time.sleep(1)
                self.elegir(self.sel["calidad_descarga"], espera=3)
            datos = Path(d.value.path()).read_bytes()
        except PWError as e:
            log.warning("Descarga por menú falló: %s", e)
            self.page.keyboard.press("Escape")
            return False
        if not _es_mp4(datos):
            return False
        huella = hashlib.sha256(datos).hexdigest()
        if huella in self.huellas:
            return False
        self.huellas.add(huella)
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        Path(destino).write_bytes(datos)
        return True

    def _volver(self, url_antes: str) -> None:
        """Cierra el visor/editor del video para que la caja del agente quede a mano."""
        try:
            self.page.keyboard.press("Escape")
            time.sleep(1)
            if self.page.url != url_antes:
                self.page.go_back()
                time.sleep(3)
            if self.page.url != url_antes:
                self.page.goto(url_antes)
                time.sleep(4)
        except PWError as e:
            log.warning("No pude volver al proyecto: %s", e)

    def _clic_reintentar(self) -> bool:
        """El botón Reintentar del último error del agente (si está a la vista)."""
        try:
            b = self.page.get_by_role("button", name=re.compile(r"^\s*(reintentar|retry|try again)\s*$", re.I))
            if b.count() and b.last.is_visible():
                b.last.click(timeout=5000)
                return True
        except PWError:
            pass
        return False

    def _pedido_calidad(self) -> str:
        """Omni: la resolución y la duración no están en los ajustes; se le piden al agente."""
        f = self.cfg["flow"]
        partes = [p for p in (f.get("resolucion") or "",
                              f"{int(f['duracion_segundos'])} segundos" if f.get("duracion_segundos") else "") if p]
        if not partes:
            return ""
        return (f"Usa {f['modelo']} en {', '.join(partes)} (nunca 360p ni otra duración). "
                "Si no alcanzan los créditos para eso, no generes nada y dímelo.")

    def _respuesta_del_agente(self, texto: str, sel_tile: str) -> str:
        """Lo que el agente escribió después de nuestro mensaje (vacío si ya hay miniatura nueva)."""
        muestra = texto.strip()[-60:].strip()
        try:
            r = self.page.evaluate("""([m, s]) => {
                if ([...document.querySelectorAll(s)].some(t => !t.dataset.fbViejo)) return '';
                const partes = document.body.innerText.split(m);
                return partes.length > 1 ? partes[partes.length - 1].slice(0, 1200) : '';
            }""", [muestra, sel_tile])
        except PWError:
            return ""
        return " ".join((r or "").split())

    def _pregunta_del_agente(self, texto: str, sel_tile: str) -> str:
        """Si el agente respondió con una pregunta (y no hay miniatura nueva), devuelve su respuesta."""
        muestra = texto.strip()[-60:].strip()
        try:
            r = self.page.evaluate("""([m, s]) => {
                if ([...document.querySelectorAll(s)].some(t => !t.dataset.fbViejo)) return '';
                const partes = document.body.innerText.split(m);
                return partes.length > 1 ? partes[partes.length - 1].slice(0, 1200) : '';
            }""", [muestra, sel_tile])
        except PWError:
            return ""
        r = " ".join((r or "").split())
        if "?" in r and re.search(r"prefieres|quieres|deseas|continuar|confirma|would you|do you want|prefer|"
                                  r"should i|shall i|let me know|indícame|dime", r, re.I):
            return r
        return ""

    def _ya_enviado(self, texto: str, sel_tile: str) -> bool:
        """¿El agente ya lo recibió? (el texto aparece como mensaje en el chat o ya hay una miniatura nueva)."""
        muestra = texto.strip()[-60:].strip()
        try:
            return bool(self.page.evaluate("""([m, s]) => {
                if ([...document.querySelectorAll(s)].some(t => !t.dataset.fbViejo)) return true;
                const cajas = [...document.querySelectorAll('textarea, [contenteditable=true], [role=textbox]')];
                const enCaja = cajas.reduce((n, c) => n + ((c.value || c.innerText || '').includes(m) ? 1 : 0), 0);
                const total = (document.body.innerText.split(m).length - 1);
                return total > enCaja;
            }""", [muestra, sel_tile]))
        except PWError:
            return False

    def _boton_enviar_agente(self):
        """La flecha de enviar de la caja del agente (la más cercana a la caja)."""
        caja = self.buscar("caja_prompt", espera=3)
        if not caja:
            return None
        ok = caja.evaluate("""(caja) => {
            document.querySelectorAll('[data-fb-enviar]').forEach(b => b.removeAttribute('data-fb-enviar'));
            let nodo = caja;
            for (let i = 0; i < 6 && nodo; i++, nodo = nodo.parentElement) {
                for (const b of nodo.querySelectorAll('button')) {
                    const t = (b.innerText || '').trim(), a = b.getAttribute('aria-label') || '';
                    if (/^(arrow_forward|arrow_upward|send)$/.test(t) || /enviar|send|generar|generation|generate/i.test(a)) {
                        b.setAttribute('data-fb-enviar', '1');
                        return true;
                    }
                }
            }
            return false;
        }""")
        return self.page.locator("[data-fb-enviar]").first if ok else None

    def _enviar_agente(self, texto: str, sel_tile: str) -> None:
        """Manda el mensaje al agente y comprueba que llegó. Prueba 3 formas (la flecha de la caja, Enter,
        el botón general) pero nunca repite si ya se mandó: así no se paga un clip dos veces."""
        formas = [("flecha de la caja", lambda: self._boton_enviar_agente()),
                  ("Enter", None),
                  ("botón generar", lambda: self.buscar("boton_generar", espera=3))]
        for k, (nombre, buscar) in enumerate(formas):
            if k and self._ya_enviado(texto, sel_tile):
                return
            try:
                if buscar is None:
                    caja = self.buscar("caja_prompt", espera=3)
                    if caja:
                        caja.click()
                        self.page.keyboard.press("End")
                    self.page.keyboard.press("Enter")
                else:
                    b = buscar()
                    if not b or not b.is_enabled():
                        continue
                    b.click()
            except PWError:
                continue
            log.info("Escena enviada al agente (%s)", nombre)
            if self._comprobar_envio(texto, segundos=20 if k < len(formas) - 1 else 90, avisar=False) \
                    or self._ya_enviado(texto, sel_tile):
                return
        raise ErrorFlow("Escribí la escena pero el agente de Flow no la recibió (el texto sigue en la caja)")

    def _comprobar_envio(self, texto: str, segundos: int = 10, avisar: bool = True) -> bool:
        """Con "Borrar la instrucción al enviar" la caja queda vacía al mandar. Si el texto sigue ahí,
        no se mandó: mejor avisar ya que esperar 10 minutos por nada."""
        muestra = texto.strip()[:40]
        for _ in range(segundos):
            time.sleep(1)
            caja = self.buscar("caja_prompt", espera=0)
            try:
                actual = (caja.inner_text(timeout=1000) if caja and caja.evaluate(
                    "e => !['textarea','input'].includes(e.tagName.toLowerCase())") else
                    caja.input_value(timeout=1000) if caja else "")
            except PWError:
                return True
            if muestra not in (actual or ""):
                return True
        if not avisar:
            return False
        raise ErrorFlow("Escribí la escena pero el agente de Flow no la recibió (el texto sigue en la caja)")

    def descargar(self, src: str, destino: str) -> bool:
        """Baja el clip. False si resulta ser uno que ya se bajó antes (no es el nuevo)."""
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        datos = b""
        # 26 dic: con la red del Android lenta la descarga se cortaba a los 120 s y el bot volvía a generar
        # la escena (24 créditos más). Ahora espera más y lo intenta varias veces antes de rendirse.
        for n, espera in enumerate((150_000, 240_000, 300_000)):
            try:
                if src.startswith("blob:") or src.startswith("data:"):
                    datos = base64.b64decode(self.page.evaluate(JS_BLOB, src))
                else:
                    r = self.ctx.request.get(src, timeout=espera)
                    if r.ok:
                        datos = r.body()
            except PWError as e:
                log.warning("Descarga directa falló (intento %d): %s", n + 1, str(e)[:150])
            if _es_mp4(datos) or src.startswith("data:"):
                break
            time.sleep(20)
        if not _es_mp4(datos):
            datos = self._descargar_con_boton()
        if not _es_mp4(datos):
            self.sin_bajar = list(dict.fromkeys([*getattr(self, "sin_bajar", []), src]))
            raise NoDescargado("El clip se generó pero no pude descargarlo")
        huella = hashlib.sha256(datos).hexdigest()
        if huella in self.huellas:
            log.warning("Ese video ya lo había bajado: no es el clip nuevo")
            return False
        self.huellas.add(huella)
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        Path(destino).write_bytes(datos)
        return True

    def _descargar_con_boton(self) -> bytes:
        try:
            self.page.locator("video").last.hover()
            boton = self.buscar("descargar", espera=5)
            if not boton:
                return b""
            with self.page.expect_download(timeout=120_000) as d:
                boton.click()
                time.sleep(1)
                self.elegir(self.sel["calidad_descarga"], espera=3)
            return Path(d.value.path()).read_bytes()
        except PWError as e:
            log.warning("Descarga con botón falló: %s", e)
            return b""

    def inventario(self, ruta: str) -> str:
        datos = {"url": self.page.url, "elementos": self.page.evaluate(JS_INVENTARIO)}
        Path(ruta).write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
        return ruta
