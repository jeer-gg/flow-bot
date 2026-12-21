# flow-bot

Bot que hace **una telenovela corta al día** (actores adultos con IA, dramas de novela con gancho y suspenso) con los **50 créditos gratis** de Google Flow,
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
- **Si se acaban los créditos** a mitad del episodio, no lo manda sin final: guarda los clips y
  al día siguiente termina las escenas que faltan y lo manda completo (ese día no empieza otro).
  Si dos días seguidos no alcanza, manda lo que haya para no quedarse trabado.
- **Si el episodio de ayer quedó a medias**, hoy lo termina primero (esos clips ya costaron créditos).
- **Si Flow rechaza una escena**, el reintento va con un prompt más suave (sin golpes, llantos, etc.).
- **Si Google cambia los nombres de los modelos de Gemini**, el bot busca solo los que haya disponibles.
- **Los personajes** (Yefer, Yuli, Maikol) se describen siempre igual en cada prompt, desde `config.yaml`.

## La fórmula de los guiones

Cada parte sigue la estructura de las novelas virales (5 escenas con los créditos gratis):

| Escena | Rol | Qué pasa |
|---|---|---|
| 1 | Gancho | Empieza en el momento más fuerte, sin presentar a nadie, con una incógnita |
| 2 | Pista | Responde a medias y abre otra pregunta |
| 3 | Escalada | Alguien miente o esconde algo |
| 4 | Giro | Revelación que cambia todo |
| 5 | Cliffhanger | Van a decir la verdad... y se corta |

- **Historias por partes** (3 por defecto): cada parte retoma el suspenso de ayer y deja uno nuevo;
  la última resuelve el misterio y al día siguiente arranca otra historia.
- **Temas de telenovela** (infidelidad, ¿quién es el papá?, gemelo malvado, herencia...) que se rotan.
- **En pantalla:** la incógnita en grande arriba en la primera escena y "CONTINUARÁ... PARTE 2" al final.
- **Al publicar:** "Título | Parte 1", una pregunta para que comenten su teoría y "Parte 2 mañana."
- Si Gemini escribe un cliffhanger que revela la respuesta, el bot le corta la última palabra.
- Todo se ajusta en la sección `guion` de `config.yaml`.

## Instalación recomendada: GitHub Actions + el Android como salida (Tailscale)

El bot corre gratis en GitHub Actions (16 GB de RAM). El Android solo presta su conexión de casa
con la app Tailscale, así Google ve tu IP de siempre y no la de un servidor.
El Android tiene que estar con WiFi y Tailscale encendido **solo a la hora de la corrida**
(y cuando inicies sesión). Si no lo está, el bot avisa y no gasta créditos.

### 1. Tailscale (gratis)
1. Crea la cuenta en **login.tailscale.com** (puedes entrar con Google o GitHub).
2. En el **Android**: instala **Tailscale** (Play Store), entra con esa cuenta y en
   **Exit Node → Run as exit node**. Ajustes de Android → Apps → Tailscale → Batería → **Sin restricciones**.
   Déjalo conectado al cargador y en el WiFi de tu casa.
3. En **login.tailscale.com → Machines**, en el Android: **⋯ → Edit route settings → Use as exit node → Save**,
   y **⋯ → Disable key expiry**. Copia su IP (empieza con `100.`): es tu `TS_EXIT_NODE`.
4. **Access controls**: agrega la etiqueta para GitHub dentro del JSON y guarda:
   ```
   "tagOwners": { "tag:ci": ["autogroup:admin"] },
   ```
5. **Settings → OAuth clients** (o "Trust credentials") → crea uno con permiso de escritura en
   **Auth Keys** y la etiqueta **tag:ci**. Copia el **Client ID** y el **Client secret**.

### 2. Secretos en GitHub
En el repositorio: **Settings → Secrets and variables → Actions → New repository secret**:

| Nombre | Valor |
|---|---|
| `TELEGRAM_BOT_TOKEN` | el token de BotFather |
| `TELEGRAM_CHAT_ID` | tu Id de @userinfobot |
| `GEMINI_API_KEY` | la clave de aistudio.google.com; puedes poner varias separadas por coma (ej.: la gratis y luego la de pago), igual que en explicativos-bot |
| `GEMINI_API_KEY_PAGO` | (opcional) otra clave de Gemini; se prueba después de las de `GEMINI_API_KEY` |
| `TS_OAUTH_CLIENT_ID` | Client ID de Tailscale |
| `TS_OAUTH_SECRET` | Client secret de Tailscale |
| `TS_EXIT_NODE` | la IP `100.x.x.x` del Android |
| `ESTADO_CLAVE` | una frase larga que inventes (20+ letras). Cifra tu sesión guardada. No la pierdas: si cambia, hay que volver a iniciar sesión |

### 3. Usarlo
En **Actions → flow-bot → Run workflow** eliges la acción:
- **login**: te llega a Telegram un enlace y una contraseña. Ábrelo (Safari o el Chrome del Android),
  inicia sesión en Flow con la cuenta del Android y manda **/listo** al bot.
- **explorar**: capturas y botones de Flow para calibrar (no gasta créditos).
- **correr**: hace el episodio de hoy.
- **sesion**: revisa si la sesión sigue abierta.

**Si la sesión de Google se cierra**, el mismo "correr" te manda a Telegram el enlace para iniciar
sesión; inicias, mandas /listo y sigue con el episodio de ese día. Si no respondes en 35 minutos,
lo vuelve a intentar en la corrida de la tarde.

**Datos del Android:** solo se usa mientras el bot está dentro de Flow (unos 30–60 MB por día).
El guion, el montaje y el envío a Telegram salen directo desde GitHub.

**Para que el Android no falle:** en Ajustes → Red → VPN → Tailscale activa **VPN siempre activa**
(así Tailscale vuelve solo si el teléfono se reinicia), y déjalo en el cargador.

Todos los días a las **4:47 a. m.** corre solo (de madrugada), con una corrida de respaldo a las **6:47 a. m.**
(si el episodio ya salió, la de la tarde no hace nada ni usa el Android). Las horas se cambian en
`.github/workflows/flowbot.yml`, en hora UTC (= hora dominicana + 4).

**Privacidad:** el repositorio es público. La sesión se guarda cifrada en la rama `estado`,
la IP de tu casa se oculta en los registros y el enlace del navegador remoto solo va por Telegram.

**Nota:** GitHub pausa los workflows programados de repos sin actividad en 60 días; si pasa,
se reactiva en Actions (o agrégalo al vigilante).

## Alternativa: Oracle Cloud

1. **Telegram:** crea un bot con @BotFather y guarda el token. Escríbele cualquier cosa al bot,
   abre `https://api.telegram.org/bot<TOKEN>/getUpdates` y copia el número de `"chat":{"id":...}`.
2. **Gemini:** saca una clave gratis en aistudio.google.com → Get API key.
3. **Oracle:** crea la cuenta en cloud.oracle.com (plan Always Free). Luego:
   Compute → Instances → **Create instance**
   - Image: **Canonical Ubuntu 24.04**
   - Shape: **Ampere VM.Standard.A1.Flex**, 2 OCPU y 12 GB de RAM (entra en lo gratis)
   - Networking: deja lo que viene (IP pública incluida)
   - SSH keys: "Save private key" (no la vas a usar, pero guárdala)
   - **Show advanced options → Management → Initialization script → Paste cloud-init script:**
     pega `scripts/oracle/instalar-oracle.sh` con tus 3 claves puestas arriba.
4. Dale a **Create** y espera unos 15 minutos. Te llega a Telegram "flow-bot instalado en Oracle".
5. En Telegram manda **/login**: te llega un enlace y una contraseña. Ábrelo en Safari, entra con la
   **cuenta secundaria** de Google y manda **/listo**.
6. Manda **/explorar** (no gasta créditos) y pásale a Claude lo que llegue si algo no encaja.
7. Manda **/correr** para la primera prueba. Después corre solo todos los días.

Comandos de Telegram: `/estado` `/correr` `/login` `/listo` `/explorar` `/ayuda`.
El bot solo obedece a tu chat. El navegador remoto se cierra solo a los 35 minutos y el enlace deja de existir.

**Para que Oracle no apague el servidor:** Oracle puede recuperar servidores gratis que pasan días
casi sin uso. Si pasa, o para evitarlo desde el principio, sube la cuenta a "Pay As You Go":
sigue sin cobrar mientras no te pases de lo gratis.

**Actualizaciones:** antes de cada corrida el servidor baja los cambios del repositorio, así que
los ajustes que se hagan en GitHub llegan solos.

## Instalación en el Alcatel (alternativa)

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
- Veo no siempre mantiene idéntica la cara de cada personaje entre escenas.
