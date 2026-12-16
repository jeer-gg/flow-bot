# flow-bot

Bot que hace **una babynovela al día** con los **50 créditos gratis** de Google Flow,
desde un Android secundario, y te la manda a **Telegram**.

## Cómo funciona

```
 cron (Termux, hora fija)
   └─ Debian (proot) ─ flowbot correr
        1. Gemini (API gratis) escribe el episodio: N escenas con diálogo
        2. Chromium + Playwright abre Flow con tu sesión guardada
           - proyecto nuevo, modo Video, 9:16, 1 salida, Veo 3.1 Lite
           - genera cada escena y descarga el clip
        3. ffmpeg une los clips en vertical 720x1280 con subtítulos
        4. Telegram: te llega el video con título y descripción
```

- **Escenas por día** = créditos ÷ costo: 50 ÷ 10 (Lite) = 5 escenas ≈ 40 s.
- **Si se apaga el teléfono a mitad**, al volver a correr retoma donde iba: no repite clips ni gasta de más.
- **Si se cierra la sesión de Google**, no gasta nada y te avisa por Telegram con captura.
- **Si Flow falla una escena**, la reintenta una vez; si sigue fallando, la salta y te dice cuál faltó.
- **Si se acaban los créditos**, monta con lo que haya.
- **Los personajes** (Yefer, Yuli, Maikol) se describen siempre igual en cada prompt, desde `config.yaml`.

## Instalación en el Alcatel (una sola vez)

1. Instala desde **F-Droid** (no Play Store): **Termux**, **Termux:Boot** y **AVNC**.
   Abre Termux:Boot una vez para que quede activo.
2. Ajustes de Android → Apps → Termux → Batería → **Sin restricciones**.
   Haz lo mismo con Termux:Boot. En Wi-Fi, deja "mantener Wi-Fi durante suspensión" activado si existe.
3. En Termux pega (la hora es opcional, aquí 10:17 a. m.):
   ```
   curl -fsSL https://raw.githubusercontent.com/jeer-gg/flow-bot/main/scripts/instalar.sh | bash -s -- 10 17
   ```
4. Pon tus claves:
   ```
   proot-distro login debian -- nano /root/flow-bot/.env
   ```
   - `TELEGRAM_BOT_TOKEN`: crea un bot con @BotFather.
   - `TELEGRAM_CHAT_ID`: escríbele al bot y abre `https://api.telegram.org/bot<TOKEN>/getUpdates`.
   - `GEMINI_API_KEY`: gratis en aistudio.google.com → Get API key.
5. Revisa todo: `~/flowbot-probar.sh` (te llega un mensaje de prueba a Telegram).
6. Inicia sesión: `~/flowbot-login.sh`, abre AVNC → `localhost:5901`, entra con la
   **cuenta secundaria** de Google y vuelve a Termux a presionar Enter.
7. Calibra: `~/flowbot-explorar.sh`. Te llegan capturas y listas de botones de Flow.
   Pásaselas a Claude para ajustar `selectores.yaml` si Google cambió algo. No gasta créditos.

## Comandos (en Termux)

| Atajo | Qué hace |
|---|---|
| `~/flowbot-correr.sh` | Corre el episodio de hoy ya (lo mismo que hace cron) |
| `~/flowbot-probar.sh` | Revisa claves, Chromium, ffmpeg, Telegram y Gemini |
| `~/flowbot-login.sh` | Volver a iniciar sesión en Google |
| `~/flowbot-sesion.sh` | ¿Sigue abierta la sesión? (manda captura) |
| `~/flowbot-explorar.sh` | Reporte de la página de Flow para calibrar |

El registro queda en `~/flowbot.log`. Los episodios, en `/root/.flowbot/episodios/AAAA-MM-DD/`
dentro de Debian (`proot-distro login debian`).

## Configuración

Todo está en `config.yaml` (se crea copiando `config.example.yaml`): modelo, créditos,
personajes, estilo visual, música de fondo, etc.

## Pruebas

```
pip install -r requirements.txt pytest
python -m pytest tests -q
```

Las pruebas usan un **Flow simulado** (sesión, ajustes, créditos, fallos, avisos que desaparecen,
descargas http y blob), una **Gemini simulada** y un **Telegram simulado**, con Chromium real.
El simulador imita cómo se comporta Flow, no su diseño exacto: los nombres reales de los botones
se confirman con `explorar` en el teléfono.

## Riesgos que conviene saber

- Automatizar la web de Flow va contra los términos de Google: usa una **cuenta secundaria**.
- Google cambia el diseño de Flow de vez en cuando; cuando pase, el bot te avisa y se ajusta `selectores.yaml`.
- Veo no siempre mantiene idéntica la cara de cada bebé entre escenas.
