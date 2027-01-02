<p align="center"><img src="https://raw.githubusercontent.com/DIAZGZA/ha_addon_fermax_meet_sip/main/fermax_meet_sip/logo.png" alt="Fermax MEET SIP" width="520"></p>

# Fermax MEET SIP — documentación

Pasarela para recibir en **Home Assistant** las llamadas de videoporteros
**Fermax MEET** (los que usan la app **MeetMe**). Las llamadas MEET son **SIP** y
todo el sistema se registra en la **nube de Fermax** (`sip.fermax.com`).

> **Estado (v0.6).** El add-on se registra como un cliente SIP, **recibe y realiza
> llamadas con vídeo y audio**, deja **hablar** hacia la placa, **abre la puerta** y
> dispara un **evento en Home Assistant** por cada llamada. También expone una **API
> LAN** (puerto 8098) para integrarlo en **paneles** (Waveshare ESP32-S3, NSPanel).
> Ver más abajo *Integración en paneles*.

## ⚠️ Antes de nada: ¿qué credenciales uso?

En MEET hay **dos capas** de credenciales y esto decide si este método funciona:

1. **Las de la instalación** (las "de la placa", tipo `Usuario: 0065478`): son las
   que usa **la placa** para registrarse en Fermax.
2. **Las del desvío a la app** (lo que recibe la llamada): en instalaciones
   modernas, la **app MeetMe inicia sesión con tu email** y una contraseña que se
   genera cuando el administrador te **invita**; la **nube de Fermax** le entrega
   entonces la identidad SIP.

Para **recibir** la llamada, este add-on debe registrarse como el **destino del
desvío** (la cuenta de la app), no como la placa.

- **Si** tu cuenta de desvío tiene un **usuario + contraseña SIP fijos** (p. ej. en
  la **parcela sin monitor** con **licencia de desvío ref. 1496**, donde el panel
  llama a `sip:USUARIO@sip.fermax.com`): pon ese `USUARIO`/contraseña en una cuenta
  de abajo. **Debería registrarse.**
- **Si** tu acceso es solo **email + contraseña de invitación** (típico de
  residente de comunidad): probablemente **no haya una contraseña SIP fija** que
  copiar, y haga falta una fase que **replique el login en la nube** para obtener la
  identidad SIP. Este add-on preparará ese camino en una versión posterior.

> Si no estás seguro de en qué caso estás, la forma de salir de dudas es **capturar
> el tráfico de la app MeetMe** (por el router ASUS o un proxy) y ver cómo se
> registra. Pregunta y te guío.

## Configuración — Modo nube (recomendado)

La app oficial inicia sesión en la **nube de Fermax** (`meetmestream.fermax.io`) con
tu **email + contraseña** y de ahí obtiene las **credenciales SIP** de cada vivienda.
El add-on hace lo mismo: **solo tienes que poner tu email y tu contraseña**.

```yaml
fermax_email: "tu-email@dominio.com"     # el de tu cuenta Fermax MeetMe
fermax_password: "tu-contraseña"         # la que creaste al darte de alta
answer_mode: "observe"  # observe = no interfiere (responde 480) · ring = responde 180
verify_tls: false
status_region: "europa"  # zona de Fermax a mostrar: europa | asia | america | todas
log_level: "debug"
# accounts: []   # (opcional) solo si quieres meter credenciales SIP a mano
```

Al arrancar, el add-on:
1. Inicia sesión en la nube de Fermax.
2. Lee tus viviendas/licencias y sus credenciales SIP.
3. Registra cada una en `sip.fermax.com` y muestra el estado en el panel.

En el panel verás un bloque **"Nube (discovery)"** con la estructura de la respuesta
**sin contraseñas ni tokens**: si algo no cuadra, cópialo (es seguro) y se ajusta el
mapeo de campos.

### Alternativa: credenciales SIP a mano

Si ya tienes el **usuario y contraseña SIP** de una licencia (p. ej. numérico tipo
`0065478`), puedes saltarte la nube y ponerlos directamente en `accounts`:

```yaml
accounts:
  - name: "Parcela"
    server: "sip.fermax.com"
    port: 4443
    transport: "tls"
    sip_user: "0065478"
    sip_pass: "******"
    domain: "sip.fermax.com"   # opcional
```

> Nota: tu **email** NO es la credencial SIP (da 401). Por eso el modo nube hace el
> login primero.

- `auth_user` (opcional): usuario para la autenticación digest si difiere del
  `sip_user`.
- **`answer_mode: observe`** (recomendado al principio): el add-on **no contesta**
  la llamada, solo la registra y avisa, para **no cortar** la llamada real a tu
  móvil o monitor.
- **`ring`**: responde `180 Ringing` (sin media aún).

## Panel

Abre el add-on (icono **Fermax MEET** en el menú lateral). Verás:
- **Contactos**: placas y usuarios de tu vivienda (Llamar / Abrir puerta).
- **Llamar por número**: teclea una licencia y llama directamente.
- **Estado de Fermax MEET**: estado de los servidores de Fermax (servicio de
  desvío de llamadas, autenticación, apertura de puerta…). Muestra siempre
  *Servicios Globales* + la zona elegida en `status_region`. Se actualiza solo
  cada 5 minutos leyendo la página oficial `status-es-meetme.fermax.io`.
- **Registro de llamadas**: historial de entrantes (sonando / atendida /
  rechazada / perdida), salientes (llamando / contestada / sin respuesta /
  finalizada) y **aperturas de puerta**, con la hora.
- **Log** en vivo.

## MQTT (entidades automáticas)

Con la opción **`mqtt_discovery`** activada (por defecto) y si tienes el broker
**Mosquitto** + la integración **MQTT** en Home Assistant, el add-on crea solo
(sin configurar nada) un dispositivo **"Fermax MEET"** con:

- **Timbre** (`binary_sensor`): ON mientras suena una llamada entrante. Es el
  mejor disparador para encender un panel/NSPanel, luces o un aviso por voz.
- **Conectado** (`binary_sensor`): ON si hay una cuenta SIP registrada.
- **Estado**, **Último llamante**, **Última apertura** (`sensor`).
- **Atender**, **Rechazar**, **Colgar**, **Abrir principal**, **Abrir cancela**
  (`button`): usables desde cualquier dashboard, automatización o panel (p. ej.
  el NSPanel original, que va por MQTT).

Los botones **Abrir** actúan sobre la placa de la llamada entrante si la hay; si
no, sobre la primera placa de tus contactos. Usa el **servicio MQTT del
Supervisor** (no hay que poner broker a mano). Si no tienes MQTT, la opción no
hace nada y el add-on funciona igual que antes.

## Evento en Home Assistant

En cada llamada entrante se dispara el evento **`fermax_meet_call`**:

```yaml
# Ejemplo de automatización
automation:
  - alias: "Aviso timbre Fermax"
    trigger:
      - platform: event
        event_type: fermax_meet_call
    action:
      - service: notify.movil
        data:
          title: "🔔 Llaman al portero"
          message: "Casa: {{ trigger.event.data.account }}"
```

Datos del evento: `account`, `from`, `caller`, `kind`, `has_audio`, `has_video`.

## Qué puede hacer (v0.6)

- **Registro SIP** (UDP/TLS) en la nube de Fermax y **login por email** para obtener
  automáticamente tus contactos (placas de calle y usuarios).
- **Llamar** a una placa o a un usuario desde el panel.
- **Ver el vídeo y oír** a la placa durante la llamada (H.264 + audio, vía ffmpeg→HLS).
- **Hablar** (micro del navegador → placa) con el botón **🎙️ Hablar**.
- **Atender / Rechazar** una llamada entrante; al atender se abre la cámara.
- **Abrir la puerta** (relé principal `unlock_main` y secundario `unlock_sec`) por
  **SIP MESSAGE**, el mecanismo oficial de la app MeetMe.
- **Colgar**.

> El botón **🎙️ Hablar** necesita permiso de micrófono, y los navegadores sólo lo
> permiten si el panel se abre por **HTTPS** (o `localhost`). Si usas Home Assistant
> por HTTP y IP local, ver/oír funciona, pero *hablar* puede quedar bloqueado por el
> navegador.

## Integración en paneles (Waveshare ESP32-S3 7″, NSPanel)

Además del panel web (ingress), el add-on abre una **API en la LAN** por el puerto
**8098** para paneles externos. Protégela poniendo un **`api_token`** en la
configuración (recomendado, porque incluye la apertura de puerta). Con token, añade
`?token=TUTOKEN` a cada URL (o la cabecera `X-Token`).

Endpoints (`http://IP_DE_HA:8098/...`):

| Ruta | Qué hace |
|------|----------|
| `GET /api/state` | Estado: si suena, quién llama, si hay llamada en curso, y estado de los servidores Fermax (`fermax_ok`/`fermax_text`) |
| `GET /api/snapshot.jpg` | **Instantánea** del vídeo actual (JPEG, ~2 fps) |
| `GET /api/answer` | Atiende la llamada entrante |
| `GET /api/reject` | Rechaza la llamada entrante |
| `GET /api/open?relay=MAIN` | Abre la puerta (`MAIN` o `SECONDARY`) |
| `GET /api/call?license=XXXX` | Llama a una placa/usuario por su licencia |
| `GET /api/hangup` | Cuelga |

### NSPanel **Pro** (Android)
Es el más fácil: en su navegador/webview abre la URL del panel del add-on (ingress) y
tendrás **vídeo y audio completos**, igual que en el móvil.

> Guía completa de NSPanel (Pro y original), con `rest_command`, botones y la
> automatización del evento, en
> [`examples/nspanel-fermax.md`](examples/nspanel-fermax.md).

### Waveshare **ESP32-S3-Touch-LCD-7** (ESPHome)
El ESP32 **no decodifica H.264 en vivo**, pero sí muestra la **instantánea** y los
botones. Hay una **configuración completa y flasheable** en
[`examples/esphome-waveshare7-fermax.yaml`](examples/esphome-waveshare7-fermax.yaml):
incluye el hardware de la placa (display `mipi_rgb` 800×480, touch GT911, expansor
CH422G) y el panel Fermax (foto del visitante, sondeo de estado y botones
Atender/Abrir/Colgar). Rellena la IP de tu HA y el `api_token`, pon `wifi_ssid`/
`wifi_password` en los secretos de ESPHome y flashea. Resumen de las piezas clave
(ESPHome, con LVGL/`online_image`):

```yaml
# Imagen del visitante (se refresca sola)
online_image:
  - url: "http://IP_DE_HA:8098/api/snapshot.jpg?token=TUTOKEN"
    id: visitor_cam
    format: JPEG
    update_interval: 1s
    resize: 480x360

# Acciones (botones de la pantalla)
http_request:
  useragent: esphome/nspanel
  verify_ssl: false

script:
  - id: fermax_open
    then:
      - http_request.get: "http://IP_DE_HA:8098/api/open?relay=MAIN&token=TUTOKEN"
  - id: fermax_answer
    then:
      - http_request.get: "http://IP_DE_HA:8098/api/answer?token=TUTOKEN"
  - id: fermax_hangup
    then:
      - http_request.get: "http://IP_DE_HA:8098/api/hangup?token=TUTOKEN"
```

Asocia cada botón de LVGL a `script.execute: fermax_open` / `fermax_answer` /
`fermax_hangup`. Para que salte sólo al llamar, sondea `GET /api/state` o usa una
automatización de HA sobre el evento `fermax_meet_call` que encienda la pantalla.

### NSPanel original (Nextion)
Sin imagen: muéstralo como **texto + botones** ("Llamada de …", Atender/Abrir/Colgar)
usando los mismos endpoints desde tus automatizaciones (p. ej. con `nspanel-lovelace-ui`
o `rest_command`).

### Cámara en Home Assistant
Para ver la instantánea como una cámara más de HA:

```yaml
camera:
  - platform: generic
    name: Portero Fermax
    still_image_url: "http://IP_DE_HA:8098/api/snapshot.jpg?token=TUTOKEN"
```

## Seguridad

Las credenciales SIP se guardan en la configuración del add-on y **no** salen del
sistema. No las publiques en el repositorio ni en capturas.
