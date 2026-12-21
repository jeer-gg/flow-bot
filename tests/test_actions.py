"""Piezas de GitHub Actions: estado cifrado, verificación de salida por la casa, login con /listo."""
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from flowbot import estado
from tests.conftest import CHROME, RAIZ, iniciar_sesion

SCRIPTS = RAIZ / "scripts" / "actions"


# ---------- qué se guarda ----------
def _arbol(raiz: Path):
    perfil = raiz / "perfil-chromium" / "Default"
    for rel in ["Cookies", "Local Storage/leveldb/000003.log", "Cache/Cache_Data/f_000001",
                "Code Cache/js/abc", "GPUCache/data_0", "Service Worker/CacheStorage/x/y"]:
        (perfil / rel).parent.mkdir(parents=True, exist_ok=True)
        (perfil / rel).write_bytes(b"x" * 1000)
    (raiz / "perfil-chromium" / "SingletonLock").write_text("lock")
    ep = raiz / "episodios"
    ep.mkdir(parents=True)
    (ep / "historial.json").write_text("[]")
    for dia, enviado in [("2027-01-01", True), ("2027-01-02", True), ("2027-01-03", True),
                         ("2027-01-04", True), ("2027-01-05", False)]:
        (ep / dia / "clips").mkdir(parents=True)
        (ep / dia / "estado.json").write_text(json.dumps({"enviado": enviado}))
        (ep / dia / "clips" / "escena_01.mp4").write_bytes(b"v" * 5000)
        (ep / dia / "capturas").mkdir()
        (ep / dia / "capturas" / "a.png").write_bytes(b"p")


def test_selecciona_lo_justo(tmp_path):
    _arbol(tmp_path)
    sel = set(estado.seleccionar(tmp_path))
    assert "perfil-chromium/Default/Cookies" in sel
    assert "perfil-chromium/Default/Local Storage/leveldb/000003.log" in sel
    assert not any("Cache" in s and "Local Storage" not in s for s in sel)   # sin cachés
    assert not any("Singleton" in s for s in sel)
    assert "episodios/historial.json" in sel
    assert "episodios/2027-01-05/clips/escena_01.mp4" in sel    # episodio a medias: con clips
    assert "episodios/2027-01-04/clips/escena_01.mp4" not in sel  # ya enviado: sin clips
    assert "episodios/2027-01-04/estado.json" in sel
    assert "episodios/2027-01-01/estado.json" not in sel         # viejo: fuera
    assert not any("capturas" in s for s in sel)


def test_si_pesa_mucho_suelta_clips_nunca_la_sesion(tmp_path, monkeypatch):
    _arbol(tmp_path)
    monkeypatch.setattr(estado, "LIMITE", 3000)
    sel = estado.seleccionar(tmp_path)
    assert "perfil-chromium/Default/Cookies" in sel
    assert not any(s.endswith(".mp4") for s in sel)


# ---------- guardar y restaurar cifrado ----------
def _sh(accion, home, remoto, clave):
    env = dict(os.environ, FLOWBOT_HOME=str(home), ESTADO_REMOTO=str(remoto), ESTADO_CLAVE=clave)
    return subprocess.run(["bash", str(SCRIPTS / "estado.sh"), accion], env=env, capture_output=True, text=True)


def test_estado_ida_y_vuelta(tmp_path):
    remoto = tmp_path / "remoto.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
    casa1, casa2 = tmp_path / "corrida1", tmp_path / "corrida2"
    clave = "una-clave-larga-de-prueba-123456"

    r = _sh("bajar", casa1, remoto, clave)          # primera vez: nada guardado
    assert r.returncode == 0 and "primera" in r.stdout
    _arbol(casa1)
    r = _sh("subir", casa1, remoto, clave)
    assert r.returncode == 0, r.stderr
    # lo que queda en GitHub está cifrado: no se ve nada adentro
    blob = subprocess.run(["git", "-C", str(remoto), "show", "estado:estado.enc.parte-000"], capture_output=True).stdout
    assert blob.startswith(b"Salted__") and b"Cookies" not in blob and b"historial" not in blob

    r = _sh("bajar", casa2, remoto, clave)           # la corrida siguiente, en otra máquina
    assert r.returncode == 0, r.stderr
    assert (casa2 / "perfil-chromium/Default/Cookies").read_bytes() == b"x" * 1000
    assert (casa2 / "episodios/2027-01-05/clips/escena_01.mp4").exists()
    assert not (casa2 / "perfil-chromium/Default/Cache").exists()

    # subir de nuevo no hace crecer el historial de la rama
    assert _sh("subir", casa2, remoto, clave).returncode == 0
    n = subprocess.run(["git", "-C", str(remoto), "rev-list", "--count", "estado"], capture_output=True, text=True)
    assert n.stdout.strip() == "1"


def test_estado_grande_va_en_pedazos_y_el_viejo_se_sigue_leyendo(tmp_path):
    """Con muchas cuentas el estado pasa de 100 MB (límite de GitHub): se guarda en pedazos de 45 MB.
    Y un estado guardado a la antigua (un solo estado.enc) se sigue pudiendo bajar."""
    remoto = tmp_path / "remoto.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
    casa1, casa2, casa3 = tmp_path / "c1", tmp_path / "c2", tmp_path / "c3"
    clave = "una-clave-larga-de-prueba-123456"
    assert _sh("bajar", casa1, remoto, clave).returncode == 0
    _arbol(casa1)
    grande = casa1 / "perfil-chromium-7" / "Default" / "IndexedDB.bin"
    grande.parent.mkdir(parents=True)
    grande.write_bytes(os.urandom(60 * 1024 * 1024))          # no se comprime: 60 MB reales
    r = _sh("subir", casa1, remoto, clave)
    assert r.returncode == 0, r.stderr
    partes = subprocess.run(["git", "-C", str(remoto), "ls-tree", "--name-only", "estado"],
                            capture_output=True, text=True).stdout.split()
    assert "estado.enc.parte-000" in partes and "estado.enc.parte-001" in partes
    assert _sh("bajar", casa2, remoto, clave).returncode == 0
    assert (casa2 / "perfil-chromium-7/Default/IndexedDB.bin").read_bytes() == grande.read_bytes()

    # formato viejo: un solo estado.enc en la rama
    viejo = tmp_path / "viejo"
    subprocess.run(["git", "init", "-q", "-b", "estado", str(viejo)], check=True)
    cat = subprocess.run(["git", "-C", str(remoto), "show", "estado:estado.enc.parte-000"], capture_output=True).stdout
    cat += subprocess.run(["git", "-C", str(remoto), "show", "estado:estado.enc.parte-001"], capture_output=True).stdout
    (viejo / "estado.enc").write_bytes(cat)
    subprocess.run(["git", "-C", str(viejo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(viejo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v"], check=True)
    subprocess.run(["git", "-C", str(viejo), "push", "-q", "-f", str(remoto), "estado"], check=True)
    assert _sh("bajar", casa3, remoto, clave).returncode == 0
    assert (casa3 / "perfil-chromium-7/Default/IndexedDB.bin").read_bytes() == grande.read_bytes()


def test_clave_equivocada_no_borra_la_sesion(tmp_path):
    remoto = tmp_path / "remoto.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
    casa = tmp_path / "c1"
    _sh("bajar", casa, remoto, "clave-buena-larguisima-000000")
    _arbol(casa)
    _sh("subir", casa, remoto, "clave-buena-larguisima-000000")
    antes = subprocess.run(["git", "-C", str(remoto), "rev-parse", "estado"], capture_output=True, text=True).stdout

    otra = tmp_path / "c2"
    r = _sh("bajar", otra, remoto, "clave-MALA-larguisima-0000000")
    assert r.returncode == 1 and "no coincide" in r.stdout
    r = _sh("subir", otra, remoto, "clave-MALA-larguisima-0000000")
    assert r.returncode == 1 and "No subo" in r.stdout
    despues = subprocess.run(["git", "-C", str(remoto), "rev-parse", "estado"], capture_output=True, text=True).stdout
    assert antes == despues   # la sesión buena sigue intacta


# ---------- salida por la casa ----------
def _verificar(tmp_path, ip_github, ts, ips_curl, descarga_ok=True):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    cola = tmp_path / "ips"
    cola.write_text("\n".join(ips_curl) + "\n")
    (bin_ / "curl").write_text(f"""#!/bin/bash
if [[ "$*" == *speed.cloudflare* ]]; then {'exit 0' if descarga_ok else 'exit 28'}; fi
ip=$(head -1 {cola}); sed -i 1d {cola}
[ -z "$ip" ] || [ "$ip" = FALLA ] && exit 7
echo "$ip"
""")
    (bin_ / "sudo").write_text("#!/bin/bash\necho \"sudo $*\" >> " + str(tmp_path / "sudo.log") + "\n")
    (bin_ / "sleep").write_text("#!/bin/bash\n")
    (bin_ / "python").write_text("#!/bin/bash\necho \"$*\" >> " + str(tmp_path / "avisos.log") + "\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    salida = tmp_path / "out"
    salida.write_text("")
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", GITHUB_OUTPUT=str(salida), ACCION="correr")
    r = subprocess.run(["bash", str(SCRIPTS / "verificar_salida.sh"), ip_github, ts], env=env,
                       capture_output=True, text=True)
    avisos = (tmp_path / "avisos.log").read_text() if (tmp_path / "avisos.log").exists() else ""
    return r, salida.read_text(), avisos


def test_salida_ok(tmp_path):
    r, out, avisos = _verificar(tmp_path, "20.1.1.1", "success", ["190.80.1.2"])
    assert "ok=true" in out and avisos == ""
    assert "::add-mask::190.80.1.2" in r.stdout   # la IP de la casa no queda en los registros


@pytest.mark.parametrize("ip_github,ts,ips,descarga,motivo", [
    ("20.1.1.1", "failure", [], True, "Tailscale"),
    ("20.1.1.1", "success", ["FALLA", "FALLA", "FALLA"], True, "no da salida"),
    ("20.1.1.1", "success", ["20.1.1.1"], True, "no está saliendo por el Android"),
    ("20.1.1.1", "success", ["190.80.1.2"], False, "muy lento"),
])
def test_salida_falla_avisa_y_no_gasta(tmp_path, ip_github, ts, ips, descarga, motivo):
    r, out, avisos = _verificar(tmp_path, ip_github, ts, ips, descarga)
    assert r.returncode == 0 and "ok=false" in out
    assert motivo in avisos and "No gasté créditos" in avisos
    assert "--exit-node=" in (tmp_path / "sudo.log").read_text()   # quitó la salida antes de avisar


def test_revisar_secretos(tmp_path):
    base = {k: "x" for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GEMINI_API_KEY",
                             "TS_OAUTH_CLIENT_ID", "TS_OAUTH_SECRET", "TS_EXIT_NODE")}
    ok = subprocess.run(["bash", str(SCRIPTS / "revisar_secretos.sh")],
                        env=dict(os.environ, **base, ESTADO_CLAVE="z" * 32), capture_output=True, text=True)
    assert ok.returncode == 0
    corta = subprocess.run(["bash", str(SCRIPTS / "revisar_secretos.sh")],
                           env=dict(os.environ, **base, ESTADO_CLAVE="corta"), capture_output=True, text=True)
    assert corta.returncode == 1 and "muy corta" in corta.stdout
    env = dict(os.environ, **base)
    env.pop("TS_EXIT_NODE")
    env.pop("ESTADO_CLAVE", None)
    falta = subprocess.run(["bash", str(SCRIPTS / "revisar_secretos.sh")], env=env, capture_output=True, text=True)
    assert falta.returncode == 1 and "ESTADO_CLAVE TS_EXIT_NODE" in falta.stdout
    assert "x" not in falta.stdout.replace("::error::", "").replace("Faltan", "").split(":")[-1].replace(
        "ESTADO_CLAVE TS_EXIT_NODE", "").strip()  # nunca imprime valores


# ---------- login remoto con /listo ----------
NECESARIOS = ("Xvnc", "websockify", "vncpasswd")
hay_vnc = all(shutil.which(x) for x in NECESARIOS) and Path("/usr/share/novnc/vnc.html").exists()


@pytest.fixture
def entorno_login(cfg, sim, tmp_path, monkeypatch):
    falso = tmp_path / "bin"
    falso.mkdir()
    (falso / "cloudflared").write_text("#!/bin/bash\necho 'INF https://login-prueba.trycloudflare.com'\nexec sleep 600\n")
    (falso / "cloudflared").chmod(0o755)
    monkeypatch.setenv("PATH", f"{falso}:{os.environ['PATH']}")
    monkeypatch.setenv("FLOWBOT_SIN_XVFB", "1")
    monkeypatch.setenv("FLOWBOT_CONFIG", cfg["_ruta"])
    cfg["navegador"]["ejecutable"] = CHROME
    return cfg


def _upd(sim, uid, texto, chat=777):
    sim.updates.append({"update_id": uid, "message": {"chat": {"id": chat}, "text": texto}})


@pytest.mark.skipif(not hay_vnc, reason="faltan Xvnc/noVNC")
def test_login_con_listo(entorno_login, sim):
    from flowbot import acciones
    cfg = entorno_login
    iniciar_sesion(cfg)          # simula que ya inició sesión dentro del navegador remoto
    _upd(sim, 1, "/listo")       # un /listo VIEJO: no debe cerrar el login nuevo

    def escribir_despues():
        time.sleep(6)
        _upd(sim, 2, "/estado")
        _upd(sim, 3, "/listo", chat=999)   # otro chat: se ignora
        time.sleep(3)
        _upd(sim, 4, "/listo")
    threading.Thread(target=escribir_despues, daemon=True).start()
    t0 = time.time()
    assert acciones.login(cfg, minutos=2, pausa=1) == 0
    assert time.time() - t0 >= 8      # no terminó con el /listo viejo
    textos = [d.get("text", "") for m, d, _ in sim.telegram if m == "sendMessage"]
    assert "login-prueba.trycloudflare.com/vnc.html" in textos[0]
    assert any("estoy esperando" in t for t in textos)
    assert "Sesión lista" in textos[-1]
    assert subprocess.run(["pgrep", "-f", "Xvnc :2"]).returncode != 0


@pytest.mark.skipif(not hay_vnc, reason="faltan Xvnc/noVNC")
def test_login_cancelar_y_tiempo(entorno_login, sim):
    from flowbot import acciones
    cfg = entorno_login
    threading.Timer(4, lambda: _upd(sim, 10, "/cancelar")).start()
    assert acciones.login(cfg, minutos=1, pausa=1) == 2
    assert "Cancelado" in [d.get("text", "") for m, d, _ in sim.telegram if m == "sendMessage"][-1]
    assert acciones.login(cfg, minutos=0.1, pausa=1) == 2   # nadie responde: se cierra solo
    assert "por tiempo" in [d.get("text", "") for m, d, _ in sim.telegram if m == "sendMessage"][-1]
    assert subprocess.run(["pgrep", "-f", "Xvnc :2"]).returncode != 0
