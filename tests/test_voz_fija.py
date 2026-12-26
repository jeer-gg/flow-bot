"""La escena que salió sin la voz fija de quien habla se rehace cuando su personaje ya tiene foto."""
import os
import time
from pathlib import Path
from types import SimpleNamespace

from flowbot import main


def _cfg():
    return {"elenco": {"personajes_flow": True}, "guion": {"voces_flow": {"Don Chema": "Iapetus"}}}


def _ep():
    return {"escenas": [{"dialogo": "Rodri, ochenta mil", "habla": "Don Chema", "personajes": ["Don Chema"]},
                        {"dialogo": "Yo no inventé la deuda", "habla": "Don Chema", "personajes": ["Don Chema"]},
                        {"dialogo": "", "personajes": ["Don Chema"]}]}


def test_llevo_voz():
    esc = _ep()["escenas"][0]
    assert not main._llevo_voz(SimpleNamespace(ultimas_puestas=[]), esc)
    assert main._llevo_voz(SimpleNamespace(ultimas_puestas=[{"personaje": "Don Chema", "voz_pj": "Iapetus"}]), esc)
    assert main._llevo_voz(SimpleNamespace(ultimas_puestas=[{"voz": "Iapetus", "quien": "Don Chema"}]), esc)
    assert main._llevo_voz(SimpleNamespace(ultimas_puestas=[]), _ep()["escenas"][2])   # sin diálogo


def test_estado_viejo_detecta_clip_anterior_a_la_foto(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    for n in (1, 2):
        (clips / f"escena_0{n}.mp4").write_bytes(b"x")
    viejo = time.time() - 600
    os.utime(clips / "escena_01.mp4", (viejo, viejo))   # escena 1: antes de que existiera la foto
    foto = tmp_path / "don-chema.png"
    foto.write_bytes(b"x")
    os.utime(foto, (viejo + 60, viejo + 60))
    estado = {"clips": {"0": "clips/escena_01.mp4", "1": "clips/escena_02.mp4"}}
    assert main._voz_a_rehacer(_cfg(), estado, _ep(), {"Don Chema": str(foto)}, tmp_path) == [0]
    estado["rehechas_voz"] = 3   # tope: no se gastan más créditos en esto
    assert main._voz_a_rehacer(_cfg(), estado, _ep(), {"Don Chema": str(foto)}, tmp_path) == []


def test_sin_foto_no_rehace(tmp_path):
    estado = {"clips": {"0": "clips/escena_01.mp4"}, "sin_voz": [0]}
    assert main._voz_a_rehacer(_cfg(), estado, _ep(), {}, tmp_path) == []
    assert main._voz_a_rehacer(_cfg(), estado, _ep(), {"Don Chema": "x.png"}, tmp_path) == [0]
