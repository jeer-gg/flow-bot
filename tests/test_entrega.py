"""Los episodios de las 4 novelas llegan juntos a Telegram, con el nombre de la novela y sus actores."""
import json
import time

from flowbot import main


class TG:
    def __init__(self):
        self.videos, self.avisos = [], []

    def video(self, ruta, texto):
        self.videos.append((ruta, texto))

    def avisar(self, texto, *a):
        self.avisos.append(texto)


def _listo(base, k, hace=0):
    d = base / f"c{k}" / "2026-12-26"
    d.mkdir(parents=True)
    (d / "final.mp4").write_bytes(b"x")
    (d / "estado.json").write_text(json.dumps({
        "episodio": {"titulo": f"Cap {k}"}, "video_final": "final.mp4", "texto_final": "texto",
        "rotulo": f"Novela «N{k}» (cuenta {k})", "actores": ["A", "B"], "pendiente_entrega": time.time() - hace}))


def test_espera_a_las_4_y_luego_manda_juntos(tmp_path, monkeypatch):
    tg = TG()
    monkeypatch.setattr(main, "_telegram", lambda cfg: tg)
    cfg = {"carpetas": {"salida": str(tmp_path)}, "novelas": {"espera_maxima_dias": 2}}
    for k in (1, 2, 3):
        _listo(tmp_path, k)
    main._entregar_juntos(cfg, [1, 2, 3, 4])
    assert tg.videos == []
    _listo(tmp_path, 4)
    main._entregar_juntos(cfg, [1, 2, 3, 4])
    assert len(tg.videos) == 4
    assert "Novela «N4» (cuenta 4)" in tg.videos[3][1] and "Actores: A, B" in tg.videos[3][1]
    main._entregar_juntos(cfg, [1, 2, 3, 4])
    assert len(tg.videos) == 4   # no se repiten


def test_si_una_se_atrasa_manda_las_que_estan(tmp_path, monkeypatch):
    tg = TG()
    monkeypatch.setattr(main, "_telegram", lambda cfg: tg)
    cfg = {"carpetas": {"salida": str(tmp_path)}, "novelas": {"espera_maxima_dias": 2}}
    _listo(tmp_path, 1, hace=3 * 86400)
    _listo(tmp_path, 2)
    main._entregar_juntos(cfg, [1, 2, 3, 4])
    assert len(tg.videos) == 2
