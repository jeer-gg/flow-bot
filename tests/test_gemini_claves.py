"""Sistema de varias claves de Gemini (como explicativos-bot): rotación, bloqueos guardados y diagnóstico."""
import json
from types import SimpleNamespace

from flowbot import gemini_claves as gk


def _r(codigo, texto="", headers=None):
    return SimpleNamespace(status_code=codigo, text=texto, headers=headers or {},
                           json=lambda: json.loads(texto) if texto.startswith("{") else {})


def _claves(monkeypatch, *cs):
    for n in list(__import__("os").environ):
        if n.startswith("GEMINI"):
            monkeypatch.delenv(n)
    monkeypatch.setenv("GEMINI_API_KEY", ",".join(cs))


def test_motivos():
    assert gk.motivo(_r(400, "API key not valid. Please pass a valid API key.")).startswith("credencial inválida o vencida")
    assert "plan gratis" in gk.motivo(_r(429, "Quota exceeded ... limit: 0, model: gemini-3-pro-image"))
    assert gk.motivo(_r(429, "GenerateRequestsPerDayPerProjectPerModel")) == "cuota diaria (HTTP 429)"
    assert gk.motivo(_r(429, "per minute")) == "cuota por minuto (HTTP 429)"
    assert gk.motivo(_r(401)) == "autenticación rechazada (HTTP 401)"


def test_clave_invalida_queda_fuera_para_todo(monkeypatch):
    _claves(monkeypatch, "mala1234", "buena5678")
    gk.registrar("mala1234", "texto:gemini-x", _r(401))
    libres, estados = gk.disponibles("imagen:otro")
    assert libres == ["buena5678"]
    assert "Clave 1 de 2 (termina en 1234)" in estados[0] and "sustitúyela" in estados[0]


def test_cuota_diaria_espera_hasta_la_medianoche_del_pacifico(monkeypatch):
    _claves(monkeypatch, "aaaa1111")
    gk.registrar("aaaa1111", "imagen:m", _r(429, "limit: 0"))
    b = gk.bloqueo("aaaa1111", "imagen:m")
    assert b and b["hasta"] - __import__("time").time() > 60
    assert gk.bloqueo("aaaa1111", "texto:m") is None   # para el guion sigue sirviendo


def test_por_minuto_crece_y_se_limpia_al_funcionar(monkeypatch):
    _claves(monkeypatch, "bbbb2222")
    gk.registrar("bbbb2222", "texto:m", _r(429, "per minute"))
    assert gk.bloqueo("bbbb2222", "texto:m")["fallos"] == 1
    gk.registrar("bbbb2222", "texto:m", _r(200))
    assert gk.bloqueo("bbbb2222", "texto:m") is None


def test_peticion_mala_no_bloquea_la_clave(monkeypatch):
    _claves(monkeypatch, "cccc3333")
    gk.registrar("cccc3333", "texto:m", _r(400, "Invalid JSON payload"))
    assert gk.bloqueo("cccc3333", "texto:m") is None


def test_bloqueos_se_guardan_sin_la_clave(monkeypatch, tmp_path):
    _claves(monkeypatch, "secreta9999")
    gk.registrar("secreta9999", "texto:m", _r(401))
    assert "secreta9999" not in (tmp_path / "gemini_cuotas.json").read_text()
