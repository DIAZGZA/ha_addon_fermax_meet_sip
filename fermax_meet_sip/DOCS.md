# Fermax MEET SIP — documentación

Pasarela para recibir en **Home Assistant** las llamadas de videoporteros
**Fermax MEET** (los que usan la app **MeetMe**). Las llamadas MEET son **SIP** y
todo el sistema se registra en la **nube de Fermax** (`sip.fermax.com`).

> **Fase 1 (v0.1 — sonda de registro).** Este add-on se registra como un cliente
> SIP más y **detecta las llamadas entrantes** (quién llama, si traen audio/vídeo),
> las muestra en su panel y dispara un **evento en Home Assistant**. Todavía **no
> reproduce el audio ni el vídeo** (eso llega en v0.2/v0.3). Sirve para **confirmar
> que un cliente SIP estándar puede registrarse y recibir las llamadas** con tus
> credenciales, antes de construir el puente de media.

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

## Configuración

En instalaciones modernas tu cuenta es **tu email de Fermax + la contraseña que
creaste** al registrarte (el administrador vincula la vivienda a tu correo y Fermax
te envía el email de alta). En ese caso:
- `sip_user` = **tu email** de Fermax.
- `sip_pass` = **la contraseña** que creaste para la app.

Si en cambio te dieron un **usuario SIP numérico** (p. ej. `0065478`), usa ese en
`sip_user` con su contraseña.

```yaml
accounts:
  - name: "Comunidad"
    server: "sip.fermax.com"
    port: 4443
    transport: "tls"
    sip_user: "tu-email@dominio.com"   # o el usuario SIP numérico
    sip_pass: "******"                 # la contraseña de tu cuenta Fermax
  - name: "Parcela"
    server: "sip.fermax.com"
    port: 4443
    transport: "tls"
    sip_user: "tu-email@dominio.com"
    sip_pass: "******"
answer_mode: "observe"  # observe = no interfiere (responde 480) · ring = responde 180
register_expires: 300
verify_tls: false       # el cert de Fermax puede no validar; déjalo en false salvo que sepas lo contrario
log_level: "debug"      # debug para ver el detalle del registro en la primera prueba
```

> Si el registro falla con el email, es señal de que la app hace **login en la nube
> primero** (no un REGISTER SIP directo). Entonces el camino es **capturar el tráfico
> de la app** para replicar ese login; ponte en contacto y te guío.

- `auth_user` (opcional): usuario para la autenticación digest si difiere del
  `sip_user`.
- **`answer_mode: observe`** (recomendado al principio): el add-on **no contesta**
  la llamada, solo la registra y avisa, para **no cortar** la llamada real a tu
  móvil o monitor.
- **`ring`**: responde `180 Ringing` (sin media aún).

## Panel

Abre el add-on (icono **Fermax MEET** en el menú lateral). Verás:
- **Cuentas**: estado de registro (`REGISTRADO` / `FALLO` / `CONECTANDO`).
- **Llamadas recibidas**: cada timbrazo con hora, origen y si trae audio/vídeo.
- **Log** en vivo.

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

Datos del evento: `account`, `from`, `has_audio`, `has_video`.

## Hoja de ruta

- **v0.1** — Registro SIP (UDP/TLS) + detección de llamadas + evento HA. *(actual)*
- **v0.2** — Audio bidireccional y **abrir puerta por DTMF**.
- **v0.3** — **Vídeo H.264** en el panel (go2rtc → WebRTC) e histórico de llamadas.
- Camino alternativo si el acceso es por email: **login en la nube de Fermax** para
  obtener la identidad SIP.

## Seguridad

Las credenciales SIP se guardan en la configuración del add-on y **no** salen del
sistema. No las publiques en el repositorio ni en capturas.
