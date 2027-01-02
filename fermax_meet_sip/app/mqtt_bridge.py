#!/usr/bin/env python3
"""Puente MQTT con descubrimiento (HA MQTT Discovery) para Fermax MEET SIP.

Opcional: se activa con la opción `mqtt_discovery`. Usa el **servicio MQTT que
provee el Supervisor** (no hay que configurar broker a mano): pide host/usuario/
clave a `http://supervisor/services/mqtt`.

Crea en Home Assistant, sin configurar nada, estas entidades (dispositivo
"Fermax MEET"):
  - binary_sensor  Timbre        (ON mientras suena una llamada entrante)
  - binary_sensor  Conectado     (ON si hay alguna cuenta SIP REGISTRADA)
  - sensor         Estado        (sonando / en llamada / registrado / sin registrar)
  - sensor         Último llamante
  - sensor         Última apertura
  - button         Atender / Rechazar / Colgar / Abrir principal / Abrir cancela

El bridge es agnóstico del resto del add-on: recibe del programa principal un
`state_fn()` (devuelve el dict de estados) y un dict de `handlers` (corrutinas
para cada acción), y programa las corrutinas en el loop con
`run_coroutine_threadsafe` (paho corre en su propio hilo).
"""
import asyncio
import json
import os
import time
import urllib.request

try:
    import paho.mqtt.client as mqtt
except Exception:  # pragma: no cover
    mqtt = None

SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")

DISC_PREFIX = "homeassistant"      # prefijo estándar de MQTT Discovery
BASE = "fermax_meet"               # base de topics de estado/comandos
NODE = "fermax_meet"               # node_id en los topics de config
AVAIL_T = f"{BASE}/availability"

DEVICE = {
    "identifiers": ["fermax_meet_sip"],
    "name": "Fermax MEET",
    "manufacturer": "Fermax",
    "model": "MEET SIP (add-on)",
}


def available():
    """¿Se puede usar MQTT? (librería presente y servicio del Supervisor)."""
    return mqtt is not None and bool(SUPERVISOR_TOKEN)


def _service_mqtt():
    """Pide al Supervisor las credenciales del broker MQTT configurado en HA."""
    req = urllib.request.Request(
        "http://supervisor/services/mqtt",
        headers={"Authorization": "Bearer " + SUPERVISOR_TOKEN})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r).get("data", {})


class MqttBridge:
    def __init__(self, loop, log, handlers, state_fn):
        self.loop = loop
        self.log = log
        self.handlers = handlers or {}        # name -> callable() -> coroutine
        self.state_fn = state_fn
        self.cli = None
        self._last = {}                        # topic -> último valor publicado
        self.connected = False
        self.events = []                       # actividad MQTT (más reciente primero)

    def _ev(self, msg):
        self.events.insert(0, f"{time.strftime('%H:%M:%S')} {msg}")
        del self.events[50:]

    def status(self):
        return {"connected": self.connected, "events": list(self.events)}

    # ---- arranque -----------------------------------------------------------
    def start(self):
        if not available():
            self.log("warn", "MQTT: librería paho o token del Supervisor no disponibles")
            return False
        try:
            svc = _service_mqtt()
        except Exception as e:
            self.log("warn", f"MQTT: el Supervisor no dio el servicio mqtt ({e}); "
                             f"¿tienes el broker (Mosquitto) instalado y la integración MQTT?")
            return False
        host = svc.get("host") or "core-mosquitto"
        port = int(svc.get("port") or 1883)
        user = svc.get("username") or ""
        pwd = svc.get("password") or ""
        use_ssl = bool(svc.get("ssl"))
        try:
            try:
                cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1,
                                  client_id="fermax_meet_sip")
            except (AttributeError, TypeError):
                cli = mqtt.Client(client_id="fermax_meet_sip")
            if user:
                cli.username_pw_set(user, pwd)
            if use_ssl:
                cli.tls_set()
            cli.will_set(AVAIL_T, "offline", retain=True)
            cli.on_connect = self._on_connect
            cli.on_disconnect = self._on_disconnect
            cli.on_message = self._on_message
            cli.connect_async(host, port, keepalive=60)
            cli.loop_start()
            self.cli = cli
            self.log("info", f"MQTT: conectando a {host}:{port} (discovery activado)")
            return True
        except Exception as e:
            self.log("warn", f"MQTT: no se pudo conectar ({e})")
            return False

    def stop(self):
        if self.cli:
            try:
                self.cli.publish(AVAIL_T, "offline", retain=True)
                self.cli.loop_stop()
                self.cli.disconnect()
            except Exception:
                pass

    # ---- callbacks de paho (corren en el hilo de red de paho) ---------------
    def _on_connect(self, cli, userdata, flags, rc):
        try:
            self.connected = True
            cli.publish(AVAIL_T, "online", retain=True)
            self._publish_discovery(cli)
            for c in ("answer", "reject", "hangup", "open_main", "open_sec"):
                cli.subscribe(f"{BASE}/cmd/{c}")
            self._last = {}                    # fuerza republicar estados
            self.publish_state()
            self._ev("conectado; entidades publicadas")
            self.log("info", "MQTT: conectado; entidades publicadas")
        except Exception as e:
            self.log("warn", f"MQTT on_connect: {e}")

    def _on_disconnect(self, cli, userdata, rc):
        self.connected = False
        self._ev(f"desconectado (rc={rc})")
        self.log("warn", f"MQTT: desconectado (rc={rc})")

    def _on_message(self, cli, userdata, msg):
        name = msg.topic.rsplit("/", 1)[-1]
        fn = self.handlers.get(name)
        if not fn:
            return
        self._ev(f"comando recibido: {name}")
        self.log("info", f"MQTT: comando '{name}'")
        try:
            asyncio.run_coroutine_threadsafe(self._run(name, fn), self.loop)
        except Exception as e:
            self.log("warn", f"MQTT cmd {name}: {e}")

    async def _run(self, name, fn):
        try:
            res = await fn()
            ok = res[0] if isinstance(res, (tuple, list)) else res
            msg = res[1] if isinstance(res, (tuple, list)) and len(res) > 1 else ""
            self._ev(f"{name} -> {'ok' if ok else 'fallo'}" + (f" ({msg})" if msg else ""))
            self.log("info", f"MQTT: '{name}' -> {'ok' if ok else 'fallo'}")
        except Exception as e:
            self._ev(f"{name} -> error: {e}")
            self.log("warn", f"MQTT acción {name}: {e}")
        # refleja el nuevo estado cuanto antes
        try:
            self.publish_state()
        except Exception:
            pass

    # ---- descubrimiento y estado -------------------------------------------
    def _cfg(self, cli, component, obj, payload):
        payload.update({
            "availability_topic": AVAIL_T,
            "device": DEVICE,
            "unique_id": f"fermax_meet_{obj}",
        })
        topic = f"{DISC_PREFIX}/{component}/{NODE}/{obj}/config"
        cli.publish(topic, json.dumps(payload), retain=True)

    def _publish_discovery(self, cli):
        self._cfg(cli, "binary_sensor", "timbre", {
            "name": "Timbre", "state_topic": f"{BASE}/timbre",
            "payload_on": "ON", "payload_off": "OFF",
            "device_class": "sound", "icon": "mdi:bell-ring"})
        self._cfg(cli, "binary_sensor", "conectado", {
            "name": "Conectado", "state_topic": f"{BASE}/conectado",
            "payload_on": "ON", "payload_off": "OFF",
            "device_class": "connectivity"})
        self._cfg(cli, "sensor", "estado", {
            "name": "Estado", "state_topic": f"{BASE}/estado",
            "icon": "mdi:doorbell-video"})
        self._cfg(cli, "sensor", "llamante", {
            "name": "Último llamante", "state_topic": f"{BASE}/llamante",
            "icon": "mdi:account-voice"})
        self._cfg(cli, "sensor", "apertura", {
            "name": "Última apertura", "state_topic": f"{BASE}/apertura",
            "icon": "mdi:door-open"})
        btns = [
            ("answer", "Atender", "mdi:phone-check"),
            ("reject", "Rechazar", "mdi:phone-hangup"),
            ("hangup", "Colgar", "mdi:phone-off"),
            ("open_main", "Abrir principal", "mdi:door-open"),
            ("open_sec", "Abrir cancela", "mdi:gate-open"),
        ]
        for obj, name, icon in btns:
            self._cfg(cli, "button", obj, {
                "name": name, "command_topic": f"{BASE}/cmd/{obj}",
                "icon": icon})

    def _pub(self, topic, value):
        if self._last.get(topic) == value:
            return
        self._last[topic] = value
        self.cli.publish(topic, value, retain=True)

    def publish_state(self):
        if not self.cli:
            return
        d = self.state_fn() or {}
        self._pub(f"{BASE}/timbre", "ON" if d.get("timbre") else "OFF")
        self._pub(f"{BASE}/conectado", "ON" if d.get("conectado") else "OFF")
        self._pub(f"{BASE}/estado", str(d.get("estado", "—")))
        self._pub(f"{BASE}/llamante", str(d.get("llamante", "—")))
        self._pub(f"{BASE}/apertura", str(d.get("apertura", "—")))
