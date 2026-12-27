# Fermax MEET en NSPanel

Hay **dos** aparatos muy distintos que se llaman "NSPanel":

| Aparato | Pantalla | Qué puede mostrar de Fermax |
|---|---|---|
| **NSPanel Pro** | Android 8", navegador real | **Todo**: vídeo + audio + botones (abre el panel del add-on) |
| **NSPanel** (original) | ESP32 + Nextion 3.5" | **Texto + botones** (no hay vídeo ni cámara en vivo) |

En los dos casos se usa la **API LAN** del add-on (puerto **8098**). Pon un
`api_token` en la configuración del add-on y úsalo en los ejemplos.

---

## 1) NSPanel Pro (Android) — lo más completo

Es un Android: abre en su navegador/webview el **panel del add-on** (ingress) y
tendrás **vídeo, audio y todos los botones**, igual que en el móvil.

- Si usas el navegador/kiosko del NSPanel Pro, apúntalo a tu Home Assistant y entra
  al panel **Fermax MEET** (barra lateral).
- Para que **salte solo** al llamar, usa la automatización de más abajo para
  encender la pantalla / traer la app al frente.

---

## 2) Acciones de Fermax como `rest_command` (sirve para cualquier NSPanel)

Añade esto a tu `configuration.yaml` (cambia la IP de tu HA; el token en secretos):

```yaml
rest_command:
  fermax_answer:
    url: "http://192.168.1.50:8098/api/answer?token=!secret fermax_token"
    method: GET
  fermax_reject:
    url: "http://192.168.1.50:8098/api/reject?token=!secret fermax_token"
    method: GET
  fermax_open:
    url: "http://192.168.1.50:8098/api/open?relay=MAIN&token=!secret fermax_token"
    method: GET
  fermax_hangup:
    url: "http://192.168.1.50:8098/api/hangup?token=!secret fermax_token"
    method: GET
  fermax_call:
    url: "http://192.168.1.50:8098/api/call?license={{ license }}&token=!secret fermax_token"
    method: GET
```

> Nota: en `secrets.yaml` pon `fermax_token: TU_API_TOKEN`. Si tu versión de HA no
> admite `!secret` dentro de la URL, escribe el token directamente en la URL.

Ahora puedes llamar a `rest_command.fermax_open`, `fermax_answer`, etc. desde
botones, automatizaciones o scripts. Para llamar a un usuario por su ID:

```yaml
# ejemplo: llamar a la conserjería (pon el ID real de tu conserje)
- service: rest_command.fermax_call
  data:
    license: "0012345"
```

### Botones del salpicadero (helpers)

Crea `input_button` para tenerlos a mano en cualquier tarjeta o panel:

```yaml
# configuration.yaml
input_button:
  fermax_abrir:
  fermax_atender:
  fermax_colgar:
```

```yaml
# automations.yaml — enlaza cada botón con su acción
- alias: Fermax abrir
  trigger: [{platform: state, entity_id: input_button.fermax_abrir}]
  action: [{service: rest_command.fermax_open}]
- alias: Fermax atender
  trigger: [{platform: state, entity_id: input_button.fermax_atender}]
  action: [{service: rest_command.fermax_answer}]
- alias: Fermax colgar
  trigger: [{platform: state, entity_id: input_button.fermax_colgar}]
  action: [{service: rest_command.fermax_hangup}]
```

---

## 3) Aviso automático al llamar (evento `fermax_meet_call`)

El add-on dispara `fermax_meet_call` en cada llamada entrante. Úsalo para avisar y,
en el NSPanel Pro, traer la pantalla al frente:

```yaml
- alias: "Fermax: llamada entrante"
  trigger:
    - platform: event
      event_type: fermax_meet_call
  action:
    - service: notify.movil
      data:
        title: "🔔 Portero"
        message: "Llama {{ trigger.event.data.caller }}"
    # NSPanel Pro: enciende/trae al frente (según tu firmware/kiosko)
    # - service: ...
```

---

## 4) NSPanel original (ESP32 + Nextion)

La pantalla Nextion **no muestra vídeo ni cámara**. La integración práctica es
**texto + botones**:

- **nspanel-lovelace-ui (joBr99):** usa una página de *botones*/entidades que
  ejecute los `input_button` de arriba (Atender / Abrir / Colgar), o que navegue a
  una vista con esos botones. Muestra quién llama con un `template sensor` sobre el
  evento.
- **ESPHome en el NSPanel:** añade botones en tu UI de Nextion que hagan
  `homeassistant.action` sobre `rest_command.fermax_*` o pulsen los `input_button`.

> Si prefieres ver al visitante, el NSPanel original no sirve: usa el **NSPanel
> Pro** o el panel **Waveshare** (ver `esphome-waveshare7-fermax.yaml`).

### Sensor de quién llama (para mostrar el nombre)

```yaml
template:
  - trigger:
      - platform: event
        event_type: fermax_meet_call
    sensor:
      - name: "Fermax última llamada"
        state: "{{ trigger.event.data.caller }}"
        attributes:
          kind: "{{ trigger.event.data.kind }}"
          has_video: "{{ trigger.event.data.has_video }}"
```
