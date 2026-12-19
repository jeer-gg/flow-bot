"""Control por Telegram y login remoto (lo que se usa en Oracle desde el iPhone)."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from flowbot import main
from flowbot.control import Control, LoginRemoto, bot_ocupado, resumen_hoy, url_del_tunel
from tests.conftest import CHROME


def _ctrl(cfg, sim, scripts=None):
    return Control(cfg, sim.url, scripts)


def _msg(uid, chat, texto):
    return {"update_id": uid, "message": {"chat": {"id": chat}, "text": texto}}


def _textos(sim):
    return [d.get("text", "") for m, d, _ in sim.telegram if m == "sendMessage"]


def test_url_del_tunel():
    log = "INF |  https://ojo-casa-perro-luna.trycloudflare.com                 |\nINF Registered"
    assert url_del_tunel(log) == "https://ojo-casa-perro-luna.trycloudflare.com"
    assert url_del_tunel("nada todavía") is None


def test_solo_obedece_a_tu_chat(cfg, sim):
    sim.updates = [_msg(10, 999, "/correr"), _msg(11, 777, "/estado@MiBot"), _msg(12, 777, "hola")]
    c = _ctrl(cfg, sim)
    assert c.leer_comandos(espera=0) == ["/estado"]
    # el offset avanza: no vuelve a leer lo mismo
    assert c.leer_comandos(espera=0) == []


def test_estado_y_ayuda(cfg, sim):
    c = _ctrl(cfg, sim)
    c.manejar("/estado")
    c.manejar("/ayuda")
    c.manejar("/inventado")
    t = _textos(sim)
    assert "todavía no ha corrido" in t[0]
    assert "/login" in t[1] and "/correr" in t[1]
    assert t[2].startswith("No conozco")


def test_resumen_hoy(cfg):
    d = Path(cfg["carpetas"]["salida"]) / "2026-12-30"
    d.mkdir(parents=True)
    (d / "estado.json").write_text(json.dumps({
        "episodio": {"titulo": "La herencia del chupete", "escenas": [{}] * 5},
        "clips": {"0": "a", "1": "b", "3": "c"}, "fallidas": [2], "enviado": True}))
    r = resumen_hoy(cfg, "2026-12-30")
    assert "La herencia del chupete" in r and "3 de 5" in r and "Fallaron: 3" in r and "Enviado" in r


def test_correr_por_telegram_en_segundo_plano(cfg, sim, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "correr.sh").write_text("sleep 1; echo 'boom'; exit 1\n")
    c = _ctrl(cfg, sim, scripts)
    c.manejar("/correr")
    c.manejar("/correr")  # mientras corre, no arranca otro
    c.trabajo.join(10)
    t = _textos(sim)
    assert t[0].startswith("Arrancando")
    assert "otra cosa" in t[1]
    assert "terminó con error (1)" in t[2] and "boom" in t[2]


def test_no_corre_si_ya_hay_corrida(cfg, sim):
    import fcntl
    ruta = Path(cfg["carpetas"]["salida"]) / ".candado"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert bot_ocupado(cfg)
        _ctrl(cfg, sim).manejar("/correr")
    assert not bot_ocupado(cfg)
    assert _textos(sim) == ["Ya está corriendo."]


NECESARIOS = ("Xvnc", "websockify", "vncpasswd")


@pytest.mark.skipif(not all(shutil.which(x) for x in NECESARIOS) or not Path("/usr/share/novnc/vnc.html").exists(),
                    reason="faltan Xvnc/noVNC")
def test_login_remoto_completo(cfg, sim, tmp_path, monkeypatch):
    """Abre el navegador remoto, entra por noVNC como lo haría Safari en el iPhone,
    comprueba la contraseña, que bloquea la corrida diaria, y que se cierra todo."""
    # cloudflared falso: en las pruebas no hay salida a Cloudflare
    falso = tmp_path / "bin"
    falso.mkdir()
    (falso / "cloudflared").write_text(
        "#!/bin/bash\necho 'INF |  https://prueba-uno-dos.trycloudflare.com  |'\nexec sleep 600\n")
    (falso / "cloudflared").chmod(0o755)
    monkeypatch.setenv("PATH", f"{falso}:{os.environ['PATH']}")
    cfg["navegador"]["ejecutable"] = CHROME

    login = LoginRemoto(cfg)
    url = login.iniciar()
    try:
        assert url == f"https://prueba-uno-dos.trycloudflare.com/vnc.html?autoconnect=1&resize=scale&password={login.clave}"
        assert not set(login.clave) & set("Il1O0o")
        assert len(login.clave) == 8 and login.activo
        # mientras tanto, la corrida diaria no puede tocar el perfil
        with pytest.raises(SystemExit) as e:
            main.principal(["correr", "--config", cfg["_ruta"], "--fecha", "2026-12-31"])
        assert e.value.code == main.SALIDA_OCUPADO

        from playwright.sync_api import sync_playwright
        time.sleep(4)  # que Chromium termine de abrir dentro de la pantalla remota
        with sync_playwright() as pw:
            b = pw.chromium.launch(executable_path=CHROME or None, args=["--no-sandbox"])
            p = b.new_page(viewport={"width": 390, "height": 844})  # tamaño de iPhone
            p.goto("http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale&password=MALA1234")
            p.wait_for_timeout(3000)
            assert "onnected" not in (p.inner_text("#noVNC_status") or "") or "isconnected" in p.inner_text("body")
            p.goto(f"http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale&password={login.clave}")
            p.wait_for_selector("#noVNC_container canvas", timeout=15000)
            p.wait_for_timeout(3000)
            p.screenshot(path=str(tmp_path / "iphone.png"))
            # la pantalla remota no está vacía: Chromium dibujó la página
            pixeles = p.evaluate("""() => { const c = document.querySelector('#noVNC_container canvas');
                const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                const s = new Set(); for (let i = 0; i < d.length; i += 4000) s.add(d[i]+','+d[i+1]+','+d[i+2]);
                return {w: c.width, h: c.height, colores: s.size}; }""")
            b.close()
        assert pixeles["w"] == 600 and pixeles["h"] == 1040
        assert pixeles["colores"] > 3
        shutil.copy(tmp_path / "iphone.png", "/tmp/flowbot_iphone.png")
    finally:
        login.detener()
    assert not login.activo
    assert subprocess.run(["pgrep", "-f", "Xvnc :2"]).returncode != 0
    assert not bot_ocupado(cfg)
