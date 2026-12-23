"""Cliente mínimo de la API de bots de Telegram."""
from __future__ import annotations

import logging
import os
import time

import requests

log = logging.getLogger("flowbot.telegram")
LIMITE_BYTES = 49 * 1024 * 1024  # la API de bots acepta hasta 50 MB


class Telegram:
    def __init__(self, token: str, chat_id: str, base: str = "https://api.telegram.org"):
        self.token = token
        self.chat_id = chat_id
        self.base = base.rstrip("/")

    @property
    def activo(self) -> bool:
        return bool(self.token and self.chat_id)

    def _llamar(self, metodo: str, datos: dict, archivos: dict | None = None, intentos: int = 3):
        url = f"{self.base}/bot{self.token}/{metodo}"
        ultimo = None
        for i in range(intentos):
            try:
                abiertos = {k: (os.path.basename(p), open(p, "rb")) for k, p in (archivos or {}).items()}
                try:
                    r = requests.post(url, data=datos, files=abiertos or None, timeout=180)
                finally:
                    for _, fh in abiertos.values():
                        fh.close()
                j = r.json()
                if j.get("ok"):
                    return j["result"]
                ultimo = j.get("description", r.text)
                if r.status_code == 429:
                    time.sleep(int(j.get("parameters", {}).get("retry_after", 5)))
                    continue
                if 400 <= r.status_code < 500:
                    break  # error nuestro (token, chat): no sirve reintentar
            except (requests.RequestException, ValueError) as e:
                ultimo = str(e)
            time.sleep(2 * (i + 1))
        raise RuntimeError(f"Telegram {metodo} falló: {ultimo}")

    def notas(self) -> list[tuple[int, str]]:
        """Mensajes tuyos que empiezan con "nota" (ej.: "nota: Fernanda está muy exagerada").
        No confirma el offset: así no se come el "listo" del login remoto."""
        if not self.activo:
            return []
        try:
            r = requests.get(f"{self.base}/bot{self.token}/getUpdates", params={"timeout": 0}, timeout=30).json()
        except (requests.RequestException, ValueError):
            return []
        out = []
        for u in r.get("result") or []:
            m = u.get("message") or {}
            texto = (m.get("text") or "").strip()
            if str((m.get("chat") or {}).get("id")) == str(self.chat_id) and texto.lower().startswith("nota"):
                out.append((u["update_id"], texto.split(":", 1)[-1].strip() if ":" in texto[:6] else texto[4:].strip()))
        return out

    def mensaje(self, texto: str) -> None:
        if not self.activo:
            log.warning("Telegram no configurado; mensaje: %s", texto)
            return
        self._llamar("sendMessage", {"chat_id": self.chat_id, "text": texto[:4000]})

    def foto(self, ruta: str, texto: str = "") -> None:
        if not self.activo or not os.path.exists(ruta):
            return
        self._llamar("sendPhoto", {"chat_id": self.chat_id, "caption": texto[:1000]}, {"photo": ruta})

    def documento(self, ruta: str, texto: str = "") -> None:
        if not self.activo or not os.path.exists(ruta):
            return
        self._llamar("sendDocument", {"chat_id": self.chat_id, "caption": texto[:1000]}, {"document": ruta})

    def video(self, ruta: str, texto: str = "") -> None:
        if not self.activo:
            return
        if os.path.getsize(ruta) > LIMITE_BYTES:
            raise RuntimeError(f"{ruta} pesa más de 49 MB; Telegram no lo acepta")
        self._llamar(
            "sendVideo",
            {"chat_id": self.chat_id, "caption": texto[:1000], "supports_streaming": "true"},
            {"video": ruta},
        )

    def avisar(self, texto: str, captura: str | None = None) -> None:
        """Nunca lanza: los avisos no deben tumbar el bot."""
        try:
            if captura and os.path.exists(captura):
                self.foto(captura, texto)
            else:
                self.mensaje(texto)
        except Exception as e:  # noqa: BLE001
            log.error("No pude avisar por Telegram: %s", e)
