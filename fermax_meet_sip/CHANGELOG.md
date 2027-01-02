# Cambios

## 0.11.9 — Ver la placa: auto-atender la llamada de vuelta (con vídeo)
- Al llamar a una placa para verla, MEET hace que la placa **te DEVUELVA la llamada** con audio+vídeo (esa llamada de vuelta es la que trae el vídeo). Ahora el add-on **auto-atiende** esa entrante de la placa cuando es respuesta a nuestra llamada (sin que el usuario tenga que validar), igual que la app MeetMe.
- Arreglado **"Atender no hacía nada"**: cuando había una llamada saliente a la placa en curso, atender devolvía "ya hay una llamada en curso". Ahora, al atender (o auto-atender) la llamada de vuelta, se **cuelga la saliente** y se conserva la entrante (la del vídeo).

## 0.11.8 — Vídeo: STUN para que el relay lo envíe (causa raíz encontrada)
- Capturando la app **MeetMe** real se vio que el relay de Fermax **solo empieza a enviar el vídeo** cuando recibe un **STUN Binding Request** desde el puerto de vídeo del cliente (un STUN "pelado" de 20 bytes, sin credenciales ICE). El audio ya nos llegaba porque enviamos RTP de audio (symmetric RTP), pero el vídeo, al ser de solo recepción, no tenía RTP nuestro que "latchara" el NAT → el relay no sabía a dónde mandarlo. Ahora el add-on envía ese **STUN** desde su socket de vídeo al puerto de vídeo del relay (seguido al principio y luego cada ~0,5 s), igual que hace el iPhone, para abrir el NAT y que el relay envíe el vídeo.

## 0.11.7 — Panel: versión del add-on en la cabecera
- La cabecera del panel muestra ahora la **versión** del add-on (p. ej. `v0.11.7`), para saber de un vistazo qué versión está corriendo.

## 0.11.6 — Panel: apartados separados de Audio y Vídeo (RTP recibido)
- Dos tarjetas nuevas en el panel, **"Audio (RTP recibido)"** y **"Vídeo (RTP recibido)"**, que muestran en vivo cuántos paquetes RTP llegan de la placa en cada flujo y su estado (recibiendo / esperando / SIN vídeo / sin llamada). Facilitan ver de un vistazo si el vídeo está llegando.

## 0.11.5 — Vídeo: keepalive con payload (fuerza el latching en Asterisk)
- El keepalive de vídeo llevaba **solo cabecera RTP** (sin payload); Asterisk descartaba esos paquetes y **no aprendía nuestra IP de vídeo** (symmetric RTP), por eso seguía `rx vídeo=0` aunque el audio sí llegaba. Ahora el keepalive de vídeo lleva **payload mínimo** y va a ritmo constante (cada 100 ms), para que Asterisk latche el vídeo y nos lo envíe.

## 0.11.4 — Vídeo: oferta SDP en sendrecv (arregla "rx vídeo=0")
- El vídeo se ofrece ahora como **`a=sendrecv`** (antes `recvonly`). Con `recvonly`, el relay de Fermax (Asterisk) enviaba el vídeo a la IP anunciada (la privada del contenedor) y se perdía (`media: rx vídeo=0`, aunque el audio sí llegaba). Con `sendrecv` + el keepalive de vídeo, Asterisk hace **symmetric RTP** también con el vídeo (aprende la IP pública real) y lo envía al add-on. Aplica a llamadas entrantes y salientes.

## 0.11.3 — Botón "Borrar log" + diagnóstico de media (vídeo)
- **Botón "Borrar log"** en la tarjeta Log del panel (vacía el registro al instante).
- Diagnóstico de media: el motor registra cada ~5 s cuántos paquetes RTP llegan de la placa (`media: rx audio=… vídeo=…`), para distinguir si el vídeo no llega (NAT/latching) o sí llega pero no se reproduce.
- Keepalive de vídeo mejorado: paquetes más seguidos los primeros ~3 s y con secuencia/timestamp propios del vídeo, para que el relay (Asterisk, symmetric RTP) empiece a enviar el vídeo antes.

## 0.11.2 — Llamada saliente: Record-Route (arregla bucle 200 OK / BYE 404 / sin vídeo)
- En las llamadas **salientes** (p. ej. llamar a la placa para ver su cámara) a través del nuevo servidor MeetMe, el add-on ahora **captura el `Record-Route`** de las respuestas y añade las cabeceras **`Route`** al **ACK** y al **BYE**. Sin esto, el SBC de Fermax no recibía el ACK → retransmitía el `200 OK` en bucle (se reinterpretaba como "CONTESTADA" una y otra vez), el `BYE` daba `404 Not here` y **no se abría el camino de media → no había vídeo**.
- El `200 OK` se **re-ACKea** en cada retransmisión, pero ya **no se reprocesa** (evita "CONTESTADA" repetido y arranques de media duplicados).

## 0.11.1 — Actividad MQTT en el panel (solo sonda)
- El `mqtt_bridge` registra ahora su actividad (conexión/desconexión, comandos recibidos de los botones y su resultado) y se muestra una tarjeta **"Actividad MQTT"** en el panel — visible **solo** cuando está activa la **sonda de registro** (variante privada). Útil para verificar que los botones del NSPanel (vía MQTT) llegan al add-on.

## 0.11.0 — Integración MQTT (descubrimiento automático)
- Nueva opción **`mqtt_discovery`** (activada por defecto): si tienes el broker **Mosquitto** y la integración **MQTT** en Home Assistant, el add-on crea **solo** (MQTT Discovery) un dispositivo **"Fermax MEET"** con:
  - **binary_sensor `Timbre`** — ON mientras suena una llamada entrante (disparador ideal para encender un panel/NSPanel, luces o TTS, más robusto que el evento `fermax_meet_call`).
  - **binary_sensor `Conectado`** — ON si hay alguna cuenta SIP **REGISTRADA**.
  - **sensor `Estado`** — sonando / en llamada / registrado / sin registrar.
  - **sensor `Último llamante`** y **sensor `Última apertura`**.
  - **botones** `Atender`, `Rechazar`, `Colgar`, `Abrir principal`, `Abrir cancela` — usables desde cualquier dashboard, automatización o panel (p. ej. el NSPanel original por MQTT).
- Usa el **servicio MQTT del Supervisor** (no hay que configurar broker a mano). Disponibilidad por LWT (online/offline). Si no hay broker/integración MQTT, el add-on sigue igual que antes (la opción simplemente no hace nada).

## 0.10.5 — El corte de llamada propio ya no se registra como "rechazada"
- Cuando **cuelgas tú** (CANCEL/BYE), la placa responde `487 Request Terminated`. Antes el add-on lo registraba como `[WARN] llamada rechazada`, que inducía a error. Ahora, si el corte fue **local**, se registra como `[INFO] llamada colgada (local)`. Un rechazo real de la placa (p. ej. `486`/`603`) sigue saliendo como `[WARN] llamada rechazada`.

## 0.10.4 — Botón Abrir puerta en las placas
- En la lista de **Contactos**, las **placas** vuelven a tener un botón **🚪 Abrir** junto a **CALL**, para abrir la puerta/cancela **directamente, sin tener que llamar** (envía `unlock_main`). Los usuarios/conserje siguen solo con CALL.

## 0.10.3 — Panel con estilo tipo tarjeta (Contactos + pantalla de llamada)
- **Contactos** rediseñados como lista limpia: **icono + nombre + botón CALL** (placa 🔔, conserje 🛎️, usuario 📞). Pensado para paneles/NSPanel.
- **Pantalla de llamada** rediseñada: el **vídeo ocupa toda la pantalla**, con cabecera (título + **cronómetro** mm:ss) y una **barra inferior de controles**: Oír, Hablar (se pone en rojo al hablar), **🚪 Abrir** y **📞 Colgar**.
- El **abrir puerta** se hace desde la pantalla de llamada (como en la app): la lista de contactos queda solo con CALL.

## 0.10.2 — Modo kiosko del panel (`?kiosk=1`)
- Nuevo **modo kiosko** para embeber el panel en un dashboard (NSPanel/tablet): abre el panel con **`?kiosk=1`** (p. ej. `https://…/?kiosk=1`) y se oculta todo salvo lo imprescindible.
- En kiosko se muestra solo: indicador **🟢 En línea / 🔴 Sin conexión**, la tarjeta **Contactos** (con botones **Llamar** y **Abrir puerta**) y, cuando hay llamada, el **overlay de vídeo** con Atender/Oír/Hablar/Abrir/Colgar (igual que siempre, aparece solo).
- Se ocultan en kiosko: cabecera, «Llamar por número», «Estado de Fermax MEET», «Registro de llamadas» y las tarjetas de diagnóstico (Cuentas/Nube/Log), incluso con la sonda activada.

## 0.10.1 — Arreglo visibilidad de la sonda
- Corrige que las tarjetas de diagnóstico (Cuentas/Nube/Log) no se mostraban aunque `sonda_registro` estuviera activada: se ponía `display=''` y volvía a la regla CSS que las oculta; ahora se fuerza `display:block`.

## 0.10.0 — Registro de llamadas y estado de Fermax
- Nuevo **registro de llamadas** en el panel: entrantes (sonando/atendida/rechazada/perdida), salientes (llamando/contestada/sin respuesta/finalizada) y **aperturas de puerta**, con hora.
- Nueva tarjeta **Estado de Fermax MEET**: lee la página oficial de estado (status-es-meetme.fermax.io) y muestra el estado de cada servicio.
- Nueva opción **`status_region`** (europa/asia/america/todas): el panel muestra siempre *Servicios Globales* + la zona elegida, sin recargar.
- La API LAN (8098) incluye `fermax_ok`/`fermax_text` para los paneles ESP32/NSPanel.

## 0.9.2 — Etiqueta «conserje»
- El tipo `CONCIERGE` se muestra como **conserje** (como en la app MeetMe), no «conserjería».

## 0.9.1 — Tipos de contacto en español
- Los contactos muestran el tipo en español: `CONCIERGE` → **conserjería**, `HOME` → **usuario** (antes salía el valor en crudo de la nube).

## 0.9.0 — Guía NSPanel
- Nueva guía `examples/nspanel-fermax.md` para integrar Fermax en **NSPanel Pro** (vídeo completo abriendo el panel) y **NSPanel original** (texto + botones): rest_command, helpers de botones y automatización del evento fermax_meet_call.

## 0.8.0 — Teclado para llamar por número
- Nuevo **teclado numérico** en el panel: marca el número (licencia) de un usuario o placa y pulsa **Llamar** para llamar directamente, sin tenerlo en los contactos.
- La acción `/call` acepta ahora `license` directa (además de `contact_id`).

## 0.7.0 — Panel más limpio
- El panel muestra por defecto solo el videoportero (Contactos, Llamadas y la pantalla de llamada). Las tarjetas de diagnóstico quedan ocultas para una interfaz más clara.

## 0.6.4 — Panel Waveshare completo y flasheable
- El ejemplo `examples/esphome-waveshare7-fermax.yaml` pasa a ser una **configuración autónoma y flasheable**: incluye el hardware de la Waveshare ESP32-S3-Touch-LCD-7 (display mipi_rgb 800×480, touch GT911, expansor CH422G) + el panel Fermax (reposo con reloj y botón de llamar; pantalla de llamada con foto del visitante y botones Atender/Abrir/Abrir 2ª/Colgar). Despierta la pantalla al sonar.

## 0.6.3 — Ejemplo ESPHome (panel Waveshare)
- Ejemplo completo de panel para **Waveshare ESP32-S3-Touch-LCD-7** en `examples/esphome-waveshare7-fermax.yaml` (imagen del visitante, sondeo de estado y botones Atender/Abrir/Colgar por la API 8098).

## 0.6.2 — Logo más grande
- Logo en alta resolución (1000×360) para que se vea bien en el panel de información del add-on.

## 0.6.1 — Documentación
- Logo del add-on en la documentación (DOCS.md).

## 0.6.0 — Hablar, atender con vídeo e integración en paneles
- **Audio bidireccional ("Hablar")**: botón 🎙️ que captura el micrófono del navegador, lo convierte a G.711 (µ-law 8 kHz) y lo envía a la placa por RTP (WebSocket `/talk` → motor de media). *(Requiere abrir el panel por HTTPS para el permiso de micro.)*
- **Atender llamadas entrantes con vídeo**: el aviso "Atender/Rechazar" ahora **contesta de verdad** (200 OK + SDP, UAS) y abre la **cámara y el audio** de quien llama.
- **Integración en paneles externos**: nueva **API LAN** en el puerto **8098** con `/api/state`, `/api/snapshot.jpg` (instantánea JPEG del vídeo, ~2 fps), `/api/answer`, `/api/reject`, `/api/open`, `/api/call`, `/api/hangup`. Opción **`api_token`** para protegerla.
  - **NSPanel Pro**: abre el panel del add-on → vídeo/audio completos.
  - **Waveshare ESP32-S3-Touch-LCD-7** (ESPHome): instantánea + botones (ejemplo en DOCS).
  - **NSPanel original**: texto + botones por los endpoints.
  - Cámara en HA con `camera: generic` apuntando a `/api/snapshot.jpg`.
- **Botón "Abrir puerta"** en la pantalla de llamada solo para placas; "Abrir secundaria" (`unlock_sec`).
- **Icono y logo** propios del add-on.

## 0.5.0 — Vídeo y audio (pantalla de llamada)
- **Motor de media**: al llamar a una placa, el add-on recibe el **vídeo H.264 + audio** que manda la placa (RTP sin cifrar vía el relay de Fermax) y lo reproduce en el panel como **HLS** (ffmpeg). NAT resuelto con keepalive RTP (symmetric RTP de Asterisk).
- **Pantalla de llamada** con **vídeo en directo**, botón **Oír** (desmutear audio), **Abrir puerta** (principal) y enlace a **secundaria** (`unlock_sec`), y **Colgar**.
- Oferta SDP simplificada a PCMU + H.264 en **RTP/AVP** (sin SRTP, como responde la placa).
- Se incluye `ffmpeg` en la imagen y `hls.js` para reproducir en Chrome (en Safari/iOS va nativo).
- *Pendiente v0.5.1:* **hablar** (audio nuestro → placa) y mostrar el vídeo también al **atender** una llamada entrante; opción de baja latencia por WebRTC.

## 0.4.4 — Abrir puerta (mensaje SIP)
- **ABRIR PUERTA resuelto** según la documentación oficial de Fermax: en la app MeetMe la apertura es por **mensaje SIP** (no DTMF ni REST): `unlock_main` (relé principal) / `unlock_sec` (secundario). *(En la placa: Security Settings → Output Settings → Output1/2 → Trigger by SMS; por defecto desde firmware 5.8.)*
- El botón **Abrir puerta** envía ahora un **SIP MESSAGE** con ese texto a la placa (con autenticación proxy). **No necesita llamada previa.**
- El teclado DTMF (RFC2833) se mantiene en la pantalla de llamada como extra, pero la apertura oficial es el mensaje.
- Puertos confirmados por la KB: UDP 5060 / TCP 5223 / TLS 4443 (usamos TLS 4443).

## 0.4.3
- **DTMF por RTP (RFC2833/telephone-event)**: el SDP de la placa negocia `telephone-event` y el SIP INFO daba `404 Not here`. Ahora el dígito se envía como RFC2833 por el flujo RTP de audio al relay (Asterisk), que es como la placa lo espera. El teclado del panel ya abre por este camino.
- Descubierto: el media es **RTP/AVP sin cifrar** (no SRTP), audio PCMU/PCMA + vídeo H.264 desde un relay Asterisk (IP pública). Base lista para el visor de vídeo (v0.4.4).

## 0.4.2
- **Llamada confirmada funcionando**: INVITE → 407 auth → 100 Trying → **183 Session Progress** (early media). La placa establece la llamada y manda su media.
- El **183** se trata ahora como llamada activa (estado "media"): aparece el **teclado DTMF** para abrir, y colgar envía CANCEL. Se permite DTMF también en early media.
- Se **registra el SDP completo de la placa** (con la clave de cifrado oculta) al recibirlo — base para montar el visor de vídeo.

## 0.4.1
- **Log detallado de la llamada**: ahora se registra TODA respuesta SIP de la llamada saliente (100/180/183/200/4xx) con su CSeq, para diagnosticar por qué una placa no contesta. El `487` observado era respuesta a nuestro propio CANCEL (el INVITE sí llegaba).

## 0.4.0 — Motor de llamada (fase A)
- **Llamar**: el botón de cada contacto inicia una **llamada SIP saliente** a la placa/usuario (INVITE con SDP de audio G.711 + vídeo H.264 sobre SRTP; autenticación digest con tu HA1).
- **Pantalla de llamada** en el panel: estado (Llamando / Sonando / En llamada), **teclado DTMF** y **Colgar**.
- **Abrir puerta**: confirmado por la app — es DTMF dentro de la llamada (`UnlockHomeRequest.type = DTMF`, `relay = MAIN/SECONDARY`). Al pulsar Abrir/Llamar se inicia la llamada; cuando la placa contesta, usa el teclado DTMF para abrir. (Falta descubrir el dígito exacto de tu placa; para eso está el teclado.)
- **Captura del SDP de la placa**: cuando contesta, se registra en el log su SDP (códecs, IP de media, si usa SRTP). Es la base para mostrar el vídeo.
- *Pendiente v0.4.1:* mostrar el **vídeo H.264** de la placa en el panel (puente a WebRTC/go2rtc) y **audio bidireccional**. Por ahora la llamada es de señalización (suena, contesta, DTMF); aún no se ve/oye el media.

## 0.3.3
- **Abrir puerta**: confirmado que NO es un REST bajo `/home` (chocaba con `/home/{id}`) ni una pantalla Flutter (`/open-door`, `/call` son rutas de pantalla). El abrir-puerta cuelga del **API de call**; ahora se prueban rutas acotadas bajo `/meetme-home/api/v1/call/` (open-door, opendoor, door, unlock) en una sola pulsación.
- Panel: la fila de cada contacto muestra solo **Llamar** y **Abrir puerta** (placas). Mute/Vídeo/Colgar pasan a la pantalla de llamada (v0.4).

## 0.3.2
- **Abrir puerta**: el `400 "Failed to convert 'homeId'"` revela que PUT/PATCH caían en la ruta genérica `/home/{homeId}`. El verbo correcto es **GET** con parámetros. Ahora se prueba **GET primero** y se ignoran los 400 de colisión de ruta.

## 0.3.1
- **Abrir puerta**: la ruta `/meetme-home/api/v1/home/open-door` existe pero no acepta POST (405). Ahora se prueba el método correcto: **PUT → GET → PATCH** (para en el primero que no dé 404/405). Así descubrimos/usamos el verbo real sin abrir dos veces.

## 0.3.0
- **Panel de Contactos**: lista tus placas y usuarios obtenidos de la nube.
  - Placas de calle: botones **Llamar · Abrir puerta · Vídeo · Colgar**.
  - Usuarios / conserjería: botones **Llamar · Colgar**.
- **Abrir puerta por REST** (`/open-door`): funciona ya, no hace falta estar en llamada. Puedes abrir desde el panel.
- **Aviso de llamada entrante**: al recibir una llamada, el panel muestra automáticamente una pantalla **"Atender llamada de (placa/usuario)"** con **Atender / Rechazar**, identificando quién llama por tu lista de contactos.
- El evento `fermax_meet_call` ahora incluye `caller` y `kind` (placa/usuario) para poder **auto-abrir el panel** en una pantalla con una automatización de Home Assistant.
- *Nota de alcance:* **Llamar / Vídeo / Atender con audio y vídeo** llegan en la **v0.4** (motor de media: recibir el SRTP/H.264 de la placa y republicarlo por WebRTC).

## 0.2.9
- **Registro SIP funcionando** (REGISTRADO/200) con las credenciales obtenidas de la nube.
- Privacidad: el volcado *discovery* oculta también `ha1` y `session_state` (son credenciales/identificadores de sesión).

## 0.2.8
- **Credenciales SIP reales mapeadas.** La casa trae `sipLicense` (usuario = nº de licencia), `realm`, `ha1` (digest precalculado) y `password`. Antes se cogía el objeto `user` como usuario → registro fallido. Ahora usa `sipLicense` y **autentica con `ha1`** (sin necesitar la clave en claro) o con la contraseña. Debería salir **REGISTRADO** en `sip.fermax.com:4443` (TLS).

## 0.2.7
- El servidor pedía el parámetro en **minúscula**: listado de casas = `GET /meetme-home/api/v1/home/user?userid=<uuid>`; casa concreta = `/home?uuid=<uuid casa>`. Corregido. Ahora saca las casas y busca las credenciales SIP por el `uuid` de cada casa.

## 0.2.6
- Botón **Copiar** en cada apartado del panel (Cuentas, Llamadas, Nube discovery, Log) para enviar el contenido más fácil.

## 0.2.5
- Captura el **mensaje del error** (`detail`) de las respuestas 4xx en `attempts`/`cred_attempts`, para leer qué parámetro pide realmente el endpoint `/home` (daba 400 sin pista).

## 0.2.4
- Descubrimiento en pasos: `/user` (200) → saca tu `uuid` → pide el listado de casas con `userId`/paginación (`/home/user?userId=…`, `/home?userId=…`, `?page&size`) → por cada casa busca las **credenciales SIP** (`/home/{id}/credentials`, `/home/{id}`, `/meetme-license/.../credentials`…). Vuelca en *discovery* `attempts`, `cred_attempts` y `samples_redacted` para fijar la ruta buena.

## 0.2.3
- Confirmado que **`Bearer` es el auth correcto** (el 404 "No static resource" indica token aceptado pero ruta incorrecta). El add-on ahora **prueba los endpoints candidatos con Bearer** (`/home`, `/home/user`, `/contacts`, `/user`, `/device`…) y **vuelca en discovery** cuáles devuelven 200 y su contenido (sin secretos), para localizar dónde vienen las credenciales SIP.

## 0.2.2
- **Arreglo clave:** el `accessToken` del login viene **anidado** (p. ej. `token.accessToken`); antes se cogía el objeto entero y se enviaba `Bearer <dict>` → de ahí el **401** en `/homes/` (y un crash al loguear). Ahora se busca el token recursivamente. Esto debería desbloquear la obtención de credenciales SIP.

## 0.2.1
- Diagnóstico del 401 en `/homes/`: prueba **varias formas de autenticación** (Bearer, token crudo, tokenType, x-access-token, cabecera token) y **vuelca la respuesta del login sin secretos** en el bloque *discovery* (puede incluir ya las casas/credenciales). Muestra el tipo de token y los intentos con su código HTTP.

## 0.2.0
- **Modo nube (login con email + contraseña).** El add-on reproduce lo que hace la
  app oficial: inicia sesión en `meetmestream.fermax.io`
  (`/meetme-user/api/v1/user/login`), obtiene tus **viviendas/licencias**
  (`/meetme-home/api/v1/homes/`) y de ahí **las credenciales SIP reales** de cada una,
  y las registra en `sip.fermax.com` automáticamente. **Ya no hay que meter
  usuario/clave SIP a mano** (el email por sí solo daba 401 porque no es la
  credencial SIP).
- Nuevas opciones `fermax_email`, `fermax_password`, `api_base`.
- El panel muestra un bloque **"Nube (discovery)"** con la estructura de la respuesta
  **sin secretos**, para afinar el mapeo de campos si hiciera falta.
- (La app abre la puerta por **REST con el `homeId`**, no por DTMF; se añadirá al
  tener el registro confirmado.)
- Descubierto con la app MeetMe 2.3.4 (motor **Linphone**).

## 0.1.1
- Soporta **usuario tipo email** (cuenta de la nube de Fermax): el `sip_user` se
  escapa correctamente en la URI SIP (p. ej. `foo@dom.com` → `foo%40dom.com`), para
  poder probar el registro con las credenciales de la app (email + contraseña).
- Ejemplo de ambas cuentas por **TLS 4443** por defecto.

## 0.1.0
- Primera versión: **sonda de registro SIP**.
- Se registra como cliente SIP en `sip.fermax.com` por **UDP (5060)** o **TLS (4443)**,
  con autenticación **digest** (soporta `qop=auth`).
- **Detecta las llamadas entrantes** (INVITE): registra origen y si traen audio/vídeo,
  las muestra en el **panel (ingress)** y dispara el evento **`fermax_meet_call`** en
  Home Assistant.
- **`answer_mode: observe`** por defecto: no interfiere con la llamada real (responde
  `480`). Opción `ring` (responde `180`).
- Re-registro periódico y reconexión con backoff.
- Todavía **sin media** (audio/vídeo): llega en v0.2/v0.3.
