#!/usr/bin/env python3
"""
Fermax MEET SIP – Sonda de registro (v0.1).

Se registra como cliente SIP en el servidor de Fermax (sip.fermax.com) con las
credenciales que se le indiquen, por UDP (5060) o TLS/TCP (4443). NO negocia
media todavía: ante una llamada entrante (INVITE) la registra, dispara un evento
en Home Assistant y, por defecto, responde "no disponible" (modo observe) para no
interferir con la llamada real al móvil/monitor.

Objetivo de esta fase: confirmar empíricamente si un cliente SIP estándar puede
registrarse en la nube de Fermax y recibir las llamadas del videoportero.

Opciones (de /data/options.json):
  accounts: lista de { name, server, port, transport(udp|tls), sip_user, sip_pass, auth_user? }
  answer_mode: "observe" (default, responde 480) | "ring" (responde 180 y deja sonar)
  register_expires: segundos (default 300)
  verify_tls: bool (default false; el certificado de Fermax puede no validar en todos los entornos)
  log_level: info | debug
"""

import asyncio
import base64
import hashlib
import json
import os
import random
import struct
import socket
import ssl
import string
import time
from datetime import datetime, timezone
from urllib.parse import quote

import fermax_cloud
import fermax_status as fx_status
import media as media_mod

try:
    import mqtt_bridge
except Exception:  # pragma: no cover
    mqtt_bridge = None

try:
    import aiohttp
except Exception:  # pragma: no cover
    aiohttp = None

try:
    from aiohttp import web
except Exception:  # pragma: no cover
    web = None

# carpeta donde ffmpeg escribe el HLS que sirve el panel
STREAM_DIR = "/tmp/fermax-stream"

OPTIONS_PATH = "/data/options.json"
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
HA_API = "http://supervisor/core/api"

UA = "FermaxMeetSIP/0.1 (HomeAssistant)"


def now_iso():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def rand_token(n=10):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def load_options():
    if os.path.exists(OPTIONS_PATH):
        with open(OPTIONS_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


# ---------------------------------------------------------------------------
# Digest auth (RFC 2617), soporta qop=auth
# ---------------------------------------------------------------------------
def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def digest_response(user, password, realm, nonce, method, uri, qop=None,
                    nc=None, cnonce=None, algorithm="MD5", ha1=None):
    if ha1 is None:
        ha1 = _md5(f"{user}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    if qop in ("auth", "auth-int"):
        return _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return _md5(f"{ha1}:{nonce}:{ha2}")


def parse_auth_header(value):
    """Parsea un header WWW-Authenticate / Proxy-Authenticate 'Digest ...'."""
    out = {}
    value = value.strip()
    if value.lower().startswith("digest"):
        value = value[6:].strip()
    # separa por comas respetando comillas
    parts, buf, inq = [], "", False
    for ch in value:
        if ch == '"':
            inq = not inq
            buf += ch
        elif ch == "," and not inq:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf:
        parts.append(buf)
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip().lower()] = v.strip().strip('"')
    return out


# ---------------------------------------------------------------------------
# SIP message helpers
# ---------------------------------------------------------------------------
def build_request(method, ruri, headers, body=""):
    lines = [f"{method} {ruri} SIP/2.0"]
    for k, v in headers:
        lines.append(f"{k}: {v}")
    lines.append(f"Content-Length: {len(body.encode('utf-8'))}")
    lines.append("")
    lines.append(body)
    return "\r\n".join(lines)


def parse_message(data):
    """Devuelve (start_line, headers(list of (k,v)), body)."""
    head, _, body = data.partition("\r\n\r\n")
    lines = head.split("\r\n")
    start = lines[0]
    headers = []
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers.append((k.strip(), v.strip()))
    return start, headers, body


def get_header(headers, name):
    name = name.lower()
    for k, v in headers:
        if k.lower() == name:
            return v
    return None


def get_all(headers, name):
    name = name.lower()
    return [v for k, v in headers if k.lower() == name]


# ---------------------------------------------------------------------------
# Estado compartido para el panel
# ---------------------------------------------------------------------------
VERSION = "0.11.9"  # mantener en sincronía con config.yaml

STATE = {
    "started": now_iso(),
    "accounts": {},   # name -> dict(status, detail, contact, last_register, expires)
    "calls": [],      # lista de llamadas recibidas (más reciente primero)
    "log": [],        # líneas de log recientes
    "discovery": {},  # estructura (sin secretos) de la respuesta de la nube
    "contacts": [],   # contactos (placas/usuarios) para llamar/abrir
    "ringing": None,  # llamada entrante en curso (para el aviso del panel)
    "outcall": None,  # llamada SALIENTE en curso (Llamar/Abrir puerta)
    "last_open": None,  # resultado de la última apertura de puerta (SIP MESSAGE)
    "probe": False,     # muestra la sonda de registro (diagnóstico) en el panel
    "history": [],      # registro de llamadas (entrantes/salientes/aperturas)
    "fermax_status": {},  # estado de los servidores de Fermax MEET
    "mqtt": {"enabled": False},  # actividad MQTT (solo panel sonda)
}


def add_history(direction, name, kind="", result=""):
    """Añade una entrada al registro de llamadas y devuelve su id.
    direction: 'entrante' | 'saliente' | 'apertura'."""
    e = {"id": rand_token(8), "time": now_iso(), "dir": direction,
         "name": name or "?", "kind": kind or "", "result": result}
    STATE["history"].insert(0, e)
    del STATE["history"][100:]
    return e["id"]


def set_history(hid, result):
    """Actualiza el resultado de una entrada del registro (por id)."""
    if not hid:
        return
    for e in STATE["history"]:
        if e["id"] == hid:
            e["result"] = result
            return

# configuración de nube para acciones del panel (abrir puerta, etc.)
CLOUD = {"ready": False}
MQTT = None   # puente MQTT (descubrimiento), si mqtt_discovery está activo

# cuentas SIP activas por nombre (para lanzar llamadas desde el panel)
ACCOUNTS = {}


def log(level, msg, want="info"):
    line = f"{now_iso()} [{level.upper()}] {msg}"
    print(line, flush=True)
    STATE["log"].insert(0, line)
    del STATE["log"][300:]


async def ha_fire_event(event_type, data):
    if not SUPERVISOR_TOKEN or web is None:
        return
    try:
        import aiohttp
        url = f"{HA_API}/events/{event_type}"
        headers = {"Authorization": f"Bearer {SUPERVISOR_TOKEN}",
                   "Content-Type": "application/json"}
        async with aiohttp.ClientSession() as s:
            async with s.post(url, headers=headers, json=data, timeout=10) as r:
                await r.read()
    except Exception as e:  # pragma: no cover
        log("warn", f"No se pudo disparar evento HA: {e}")


# ---------------------------------------------------------------------------
# Cuenta SIP (una conexión / registro)
# ---------------------------------------------------------------------------
class SipAccount:
    def __init__(self, cfg, answer_mode, expires, verify_tls):
        self.name = cfg.get("name") or cfg.get("sip_user") or "cuenta"
        self.server = cfg.get("server", "sip.fermax.com").strip()
        self.port = int(cfg.get("port", 5060))
        self.transport = cfg.get("transport", "udp").lower()
        self.user = str(cfg.get("sip_user", "")).strip()
        self.password = str(cfg.get("sip_pass", ""))
        self.auth_user = str(cfg.get("auth_user") or self.user).strip()
        # HA1 precalculado (MD5(user:realm:pass)); si está, autenticamos sin la clave
        self.ha1 = str(cfg.get("ha1") or "").strip()
        self.answer_mode = answer_mode
        self.expires = int(expires)
        self.verify_tls = verify_tls

        # dominio de la identidad SIP (AOR/realm); puede diferir del host del proxy
        self.domain = str(cfg.get("domain") or self.server).strip()
        self.realm = str(cfg.get("realm") or self.domain).strip()
        self.call_id = f"{rand_token(16)}@fermax-meet-sip"
        self.from_tag = rand_token(8)
        self.cseq = 0
        self.local_ip = "0.0.0.0"
        self.local_port = 0
        self.reader = None
        self.writer = None
        self.udp_transport = None
        self.out = None            # llamada saliente activa (dict de diálogo)
        self.msg = None            # MESSAGE de apertura de puerta pendiente
        self.media = None          # MediaSession (vídeo/audio) de la llamada
        self.inc = None            # llamada ENTRANTE pendiente de atender (dict)
        ACCOUNTS[self.name] = self
        self._state("INICIANDO", "")

    def _state(self, status, detail):
        STATE["accounts"][self.name] = {
            "status": status, "detail": detail,
            "server": f"{self.server}:{self.port}/{self.transport}",
            "user": self.user,
            "updated": now_iso(),
        }

    def _uri_user(self):
        # Permite que el usuario sea un email: se escapa para que la URI SIP
        # sea válida (p.ej. foo@dominio.com -> foo%40dominio.com).
        return quote(self.user, safe="")

    @property
    def aor(self):
        return f"sip:{self._uri_user()}@{self.domain}"

    def contact(self):
        scheme = "sip"
        tp = ";transport=tls" if self.transport == "tls" else ""
        return f"<{scheme}:{self._uri_user()}@{self.local_ip}:{self.local_port}{tp}>"

    def via(self, branch):
        tp = "TLS" if self.transport == "tls" else "UDP"
        return f"SIP/2.0/{tp} {self.local_ip}:{self.local_port};branch={branch};rport"

    # ----- envío según transporte -----
    async def _send(self, data):
        raw = data.encode("utf-8")
        if self.transport in ("tls", "tcp"):
            self.writer.write(raw)
            await self.writer.drain()
        else:
            self.udp_transport.sendto(raw, (self._server_ip, self.port))

    def _build_register(self, auth_hdr=None, challenge=None):
        self.cseq += 1
        branch = "z9hG4bK" + rand_token(12)
        headers = [
            ("Via", self.via(branch)),
            ("Max-Forwards", "70"),
            ("From", f"<{self.aor}>;tag={self.from_tag}"),
            ("To", f"<{self.aor}>"),
            ("Call-ID", self.call_id),
            ("CSeq", f"{self.cseq} REGISTER"),
            ("Contact", self.contact()),
            ("Expires", str(self.expires)),
            ("User-Agent", UA),
        ]
        if auth_hdr:
            headers.append((auth_hdr[0], auth_hdr[1]))
        return build_request("REGISTER", f"sip:{self.domain}", headers)

    def _auth_for(self, challenge, method, uri, header_name):
        qop = challenge.get("qop")
        nonce = challenge.get("nonce", "")
        realm = challenge.get("realm", "")
        # si tenemos HA1 y el realm del reto coincide con el nuestro, lo usamos
        ha1 = self.ha1 if (self.ha1 and (not realm or realm == self.realm)) else None
        if qop:
            qop = qop.split(",")[0].strip()
            nc = "00000001"
            cnonce = rand_token(16)
            resp = digest_response(self.auth_user, self.password, realm, nonce,
                                   method, uri, qop=qop, nc=nc, cnonce=cnonce, ha1=ha1)
            val = (f'Digest username="{self.auth_user}", realm="{realm}", '
                   f'nonce="{nonce}", uri="{uri}", response="{resp}", '
                   f'qop={qop}, nc={nc}, cnonce="{cnonce}", algorithm=MD5')
        else:
            resp = digest_response(self.auth_user, self.password, realm, nonce,
                                   method, uri, ha1=ha1)
            val = (f'Digest username="{self.auth_user}", realm="{realm}", '
                   f'nonce="{nonce}", uri="{uri}", response="{resp}", algorithm=MD5')
        opaque = challenge.get("opaque")
        if opaque:
            val += f', opaque="{opaque}"'
        return (header_name, val)

    # ----- registro -----
    async def _do_register(self):
        reg = self._build_register()
        log("debug", f"[{self.name}] -> REGISTER")
        await self._send(reg)
        start, headers, body = await self._recv_response(expect="REGISTER")
        if start is None:
            return False
        code = int(start.split()[1])
        if code in (401, 407):
            hdr_name = "WWW-Authenticate" if code == 401 else "Proxy-Authenticate"
            auth_name = "Authorization" if code == 401 else "Proxy-Authorization"
            chal_raw = get_header(headers, hdr_name)
            if not chal_raw:
                self._state("FALLO", f"{code} sin cabecera de reto")
                return False
            challenge = parse_auth_header(chal_raw)
            auth = self._auth_for(challenge, "REGISTER", f"sip:{self.domain}", auth_name)
            reg2 = self._build_register(auth_hdr=auth)
            log("debug", f"[{self.name}] -> REGISTER (auth)")
            await self._send(reg2)
            start, headers, body = await self._recv_response(expect="REGISTER")
            if start is None:
                return False
            code = int(start.split()[1])
        if 200 <= code < 300:
            self._state("REGISTRADO", f"OK ({code})")
            log("info", f"[{self.name}] REGISTRADO en {self.server}:{self.port}/{self.transport}")
            return True
        self._state("FALLO", f"respuesta {code} {start.split(' ', 2)[-1]}")
        log("warn", f"[{self.name}] registro rechazado: {start}")
        return False

    async def _recv_response(self, expect, timeout=12):
        """Lee mensajes hasta encontrar una respuesta a nuestro método (ignora
        requests entrantes delegándolos a handle_request)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = await self._read_message(timeout=deadline - time.time())
            if msg is None:
                return None, None, None
            start, headers, body = parse_message(msg)
            if start.startswith("SIP/2.0"):
                cseq = get_header(headers, "CSeq") or ""
                if expect in cseq or code_is_provisional(start):
                    if code_is_provisional(start):
                        continue  # 1xx, seguir esperando
                    return start, headers, body
            else:
                # request entrante (p.ej. INVITE) durante el registro
                await self.handle_request(start, headers, body, msg)
        return None, None, None

    # ----- bucle de lectura permanente -----
    async def _read_loop(self):
        while True:
            msg = await self._read_message(timeout=None)
            if msg is None:
                log("warn", f"[{self.name}] conexión cerrada por el servidor")
                return
            start, headers, body = parse_message(msg)
            if start.startswith("SIP/2.0"):
                await self._on_response(start, headers, body)
            else:
                await self.handle_request(start, headers, body, msg)

    # ----- manejo de requests entrantes -----
    async def handle_request(self, start, headers, body, raw):
        method = start.split()[0].upper()
        if method == "OPTIONS":
            await self._respond(start, headers, 200, "OK")
            return
        if method == "INVITE":
            frm = get_header(headers, "From") or ""
            display, user = parse_caller(frm)
            caller, kind = resolve_caller(display, user)
            call_id = get_header(headers, "Call-ID") or ""
            call = {
                "time": now_iso(),
                "account": self.name,
                "from": frm,
                "caller": caller,
                "kind": kind,            # 'placa' | 'usuario'
                "to": get_header(headers, "To") or "",
                "has_video": "m=video" in body,
                "has_audio": "m=audio" in body,
                "sdp": body[:1200],
            }
            STATE["calls"].insert(0, call)
            del STATE["calls"][50:]
            # guardamos todo lo necesario para poder CONTESTAR (enviar 200+SDP)
            self.inc = {
                "vias": get_all(headers, "Via"),
                "from": frm,
                "to": get_header(headers, "To") or "",
                "call_id": call_id,
                "cseq": get_header(headers, "CSeq") or "",
                "contact": get_header(headers, "Contact") or "",
                "sdp": body,
                "caller": caller, "kind": kind,
                "license": user,
                "our_tag": rand_token(8),
                "hist": add_history("entrante", caller, kind, "sonando"),
            }
            # llamada entrante activa -> el panel mostrará "Atender llamada de …"
            STATE["ringing"] = {
                "caller": caller, "kind": kind, "account": self.name,
                "has_video": call["has_video"], "has_audio": call["has_audio"],
                "call_id": call_id, "time": call["time"],
            }
            log("info", f"[{self.name}] *** LLAMADA ENTRANTE *** de {caller} ({kind}) "
                        f"(audio={call['has_audio']} video={call['has_video']})")
            await ha_fire_event("fermax_meet_call", {
                "account": self.name, "from": frm, "caller": caller, "kind": kind,
                "has_video": call["has_video"], "has_audio": call["has_audio"],
            })
            # respondemos 180 Ringing: la llamada sigue sonando (también en el móvil)
            # mientras el panel muestra el aviso. Atender/colgar con audio/vídeo = v0.4.
            await self._respond(start, headers, 180, "Ringing")
            # Flujo "ver la placa" de MEET: si estamos llamando a la placa y esta
            # nos DEVUELVE la llamada (entrante con vídeo), la auto-atendemos sin
            # que el usuario valide (igual que hace la app MeetMe).
            if (kind == "placa" and self.out
                    and self.out.get("state") in self.ACTIVE_STATES
                    and not self.out.get("incoming")):
                log("info", f"[{self.name}] auto-atendiendo la llamada de vuelta "
                            f"de {caller}")
                ok, msg = await self.answer_incoming()
                if not ok:
                    log("warn", f"[{self.name}] auto-atender falló: {msg}")
            return
        if method in ("CANCEL", "BYE"):
            await self._respond(start, headers, 200, "OK")
            STATE["ringing"] = None      # se acabó la llamada entrante
            cid = get_header(headers, "Call-ID") or ""
            if self.inc and cid == self.inc.get("call_id"):
                set_history(self.inc.get("hist"), "perdida")
                self.inc = None          # cancelaron antes de atender
            # ¿es el BYE/CANCEL de nuestra llamada (saliente o entrante atendida)?
            if self.out and cid == self.out.get("call_id"):
                self._cleanup_out("finalizado por el otro extremo")
            if method == "BYE":
                log("info", f"[{self.name}] llamada finalizada (BYE)")
            return
        if method == "ACK":
            return
        await self._respond(start, headers, 200, "OK")

    async def _respond(self, req_start, req_headers, code, reason):
        via = get_all(req_headers, "Via")
        to = get_header(req_headers, "To") or ""
        if ";tag=" not in to and code >= 200:
            to = to + f";tag={rand_token(8)}"
        headers = []
        for v in via:
            headers.append(("Via", v))
        headers += [
            ("From", get_header(req_headers, "From") or ""),
            ("To", to),
            ("Call-ID", get_header(req_headers, "Call-ID") or ""),
            ("CSeq", get_header(req_headers, "CSeq") or ""),
            ("User-Agent", UA),
        ]
        resp = ["SIP/2.0 {} {}".format(code, reason)]
        for k, v in headers:
            resp.append(f"{k}: {v}")
        resp.append("Content-Length: 0")
        resp.append("")
        resp.append("")
        await self._send("\r\n".join(resp))

    # ----- transporte: lectura de un mensaje completo -----
    async def _read_message(self, timeout):
        if self.transport in ("tls", "tcp"):
            return await self._read_stream_message(timeout)
        return await self._read_udp_message(timeout)

    async def _read_stream_message(self, timeout):
        try:
            # cabeceras hasta \r\n\r\n
            coro = self.reader.readuntil(b"\r\n\r\n")
            head = await (asyncio.wait_for(coro, timeout) if timeout else coro)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            return None
        head_txt = head.decode("utf-8", "replace")
        clen = 0
        for ln in head_txt.split("\r\n"):
            if ln.lower().startswith("content-length:"):
                try:
                    clen = int(ln.split(":", 1)[1].strip())
                except ValueError:
                    clen = 0
        body = b""
        if clen > 0:
            try:
                body = await asyncio.wait_for(self.reader.readexactly(clen), 10)
            except Exception:
                body = b""
        return head_txt + body.decode("utf-8", "replace")

    async def _read_udp_message(self, timeout):
        try:
            if timeout:
                return await asyncio.wait_for(self._udp_queue.get(), timeout)
            return await self._udp_queue.get()
        except asyncio.TimeoutError:
            return None

    # ----- conexión -----
    async def connect(self):
        loop = asyncio.get_event_loop()
        self._server_ip = socket.gethostbyname(self.server)
        if self.transport in ("tls", "tcp"):
            ssl_ctx = None
            if self.transport == "tls":
                ssl_ctx = ssl.create_default_context()
                if not self.verify_tls:
                    ssl_ctx.check_hostname = False
                    ssl_ctx.verify_mode = ssl.CERT_NONE
            self.reader, self.writer = await asyncio.open_connection(
                self._server_ip, self.port, ssl=ssl_ctx,
                server_hostname=self.server if self.transport == "tls" else None)
            sock = self.writer.get_extra_info("socket")
            self.local_ip, self.local_port = sock.getsockname()[:2]
        else:
            self._udp_queue = asyncio.Queue()
            account = self

            class _Proto(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    account._udp_queue.put_nowait(data.decode("utf-8", "replace"))

                def error_received(self, exc):
                    log("warn", f"[{account.name}] UDP error: {exc}")

            self.udp_transport, _ = await loop.create_datagram_endpoint(
                _Proto, remote_addr=(self._server_ip, self.port))
            sock = self.udp_transport.get_extra_info("socket")
            self.local_ip, self.local_port = sock.getsockname()[:2]
        log("info", f"[{self.name}] conectado {self.local_ip}:{self.local_port} "
                    f"-> {self.server}:{self.port}/{self.transport}")

    async def run(self):
        backoff = 5
        while True:
            try:
                self._state("CONECTANDO", "")
                await self.connect()
                if not await self._do_register():
                    raise RuntimeError("registro fallido")
                backoff = 5
                # lanzar lectura permanente y re-registro periódico
                reader_task = asyncio.ensure_future(self._read_loop())
                while True:
                    await asyncio.sleep(max(30, self.expires - 30))
                    if reader_task.done():
                        break
                    ok = await self._reregister()
                    if not ok:
                        break
                reader_task.cancel()
            except Exception as e:
                self._state("FALLO", str(e))
                log("warn", f"[{self.name}] {e}; reintento en {backoff}s")
            finally:
                await self._close()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 120)

    async def _reregister(self):
        try:
            reg = self._build_register()
            await self._send(reg)
            # el read_loop manejará respuestas; asumimos OK salvo cierre
            return True
        except Exception as e:
            log("warn", f"[{self.name}] re-registro falló: {e}")
            return False

    # ----- llamadas salientes (Llamar / Abrir puerta por DTMF / Colgar) -----
    ACTIVE_STATES = ("calling", "sonando", "progreso", "media", "en curso")

    def _rtp_sockets(self):
        aud = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        vid = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        aud.bind((self.local_ip, 0))
        vid.bind((self.local_ip, 0))
        aud.setblocking(False)
        vid.setblocking(False)
        return aud, vid

    def _sdp_offer(self, aport, vport):
        ip = self.local_ip
        sess = int(time.time())
        return "\r\n".join([
            "v=0", f"o=- {sess} {sess} IN IP4 {ip}", "s=MeetMe",
            f"c=IN IP4 {ip}", "t=0 0",
            f"m=audio {aport} RTP/AVP 0 101",
            "a=rtpmap:0 PCMU/8000",
            "a=rtpmap:101 telephone-event/8000", "a=fmtp:101 0-15",
            "a=sendrecv",
            f"m=video {vport} RTP/AVP 102",
            "a=rtpmap:102 H264/90000",
            "a=fmtp:102 profile-level-id=42801F;packetization-mode=1",
            # sendrecv (no recvonly): así Asterisk hace symmetric RTP también con
            # el vídeo (aprende nuestra IP real del keepalive) y nos lo envía.
            "a=sendrecv", "",
        ])

    def _build_invite(self, auth=None):
        o = self.out
        headers = [
            ("Via", self.via(o["branch"])), ("Max-Forwards", "70"),
            ("From", f"<{self.aor}>;tag={o['from_tag']}"),
            ("To", f"<{o['ruri']}>"), ("Call-ID", o["call_id"]),
            ("CSeq", f"{o['cseq']} INVITE"), ("Contact", self.contact()),
            ("Content-Type", "application/sdp"), ("User-Agent", UA),
        ]
        if auth:
            headers.append(auth)
        return build_request("INVITE", o["ruri"], headers, o["invite_sdp"])

    def _route_headers(self):
        return [("Route", r) for r in (self.out.get("route_set") or [])]

    def _build_ack(self):
        o = self.out
        headers = [
            ("Via", self.via("z9hG4bK" + rand_token(12))), ("Max-Forwards", "70"),
        ] + self._route_headers() + [
            ("From", f"<{self.aor}>;tag={o['from_tag']}"),
            ("To", o["to"] or f"<{o['ruri']}>"), ("Call-ID", o["call_id"]),
            ("CSeq", f"{o['cseq']} ACK"), ("User-Agent", UA),
        ]
        return build_request("ACK", o["remote_target"], headers)

    async def place_call(self, target):
        if self.out and self.out.get("state") in self.ACTIVE_STATES:
            return False, "ya hay una llamada en curso"
        if not self.writer and not self.udp_transport:
            return False, "cuenta no conectada"
        aud, vid = self._rtp_sockets()
        self.cseq += 1
        self.out = {
            "call_id": f"{rand_token(16)}@fermax-meet-sip",
            "from_tag": rand_token(8), "cseq": self.cseq,
            "branch": "z9hG4bK" + rand_token(12),
            "ruri": f"sip:{target}@{self.domain}", "target": target,
            "state": "calling", "to": None, "auth_tried": False,
            "aud": aud, "vid": vid, "started": now_iso(), "media_on": False,
            "invite_sdp": self._sdp_offer(aud.getsockname()[1],
                                          vid.getsockname()[1]),
        }
        self.out["remote_target"] = self.out["ruri"]
        await self._send(self._build_invite())
        log("info", f"[{self.name}] -> INVITE a {target}")
        self._update_outcall()
        return True, "llamando"

    @staticmethod
    def _parse_media(sdp):
        """Saca de la respuesta SDP: ip de media, puerto audio/vídeo y payload de
        telephone-event (para el DTMF RFC2833)."""
        ip = None
        aport = vport = None
        te = 101
        for ln in sdp.splitlines():
            ln = ln.strip()
            if ln.startswith("c=IN IP4 "):
                ip = ln.split()[-1]
            elif ln.startswith("m=audio "):
                try:
                    aport = int(ln.split()[1])
                except Exception:
                    pass
            elif ln.startswith("m=video "):
                try:
                    vport = int(ln.split()[1])
                except Exception:
                    pass
            elif ln.startswith("a=rtpmap:") and "telephone-event" in ln:
                try:
                    te = int(ln.split(":", 1)[1].split()[0])
                except Exception:
                    pass
        return ip, aport, vport, te

    def _ensure_media(self):
        o = self.out
        if not o or o.get("media") or not o.get("answer_sdp"):
            return
        ip, aport, vport, te = self._parse_media(o["answer_sdp"])
        o["media"] = {
            "ip": ip, "aport": aport, "vport": vport, "te": te,
            "seq": random.randint(0, 30000), "ts": random.randint(0, 100000),
            "ssrc": random.randint(1, 2 ** 31 - 1),
        }

    async def _start_media(self):
        """Arranca el vídeo/audio (HLS) de la llamada en curso una sola vez."""
        o = self.out
        if not o or o.get("media_on"):
            return
        self._ensure_media()
        m = o.get("media") or {}
        if not m.get("ip") or not m.get("aport"):
            return
        o["media_on"] = True
        self.media = media_mod.MediaSession(
            o["aud"], o["vid"], m["ip"], m["aport"], m.get("vport"),
            STREAM_DIR, log)
        try:
            await self.media.start()
        except Exception as e:
            log("warn", f"[{self.name}] media no arrancó: {e}")

    async def _stop_media(self):
        if self.media:
            try:
                await self.media.stop()
            except Exception:
                pass
            self.media = None

    def _sdp_answer(self, aport, vport):
        ip = self.local_ip
        sess = int(time.time())
        return "\r\n".join([
            "v=0", f"o=- {sess} {sess} IN IP4 {ip}", "s=MeetMe",
            f"c=IN IP4 {ip}", "t=0 0",
            f"m=audio {aport} RTP/AVP 0 101",
            "a=rtpmap:0 PCMU/8000",
            "a=rtpmap:101 telephone-event/8000", "a=fmtp:101 0-15",
            "a=sendrecv",
            f"m=video {vport} RTP/AVP 102",
            "a=rtpmap:102 H264/90000",
            "a=fmtp:102 profile-level-id=42801F;packetization-mode=1",
            # sendrecv (no recvonly): así Asterisk hace symmetric RTP también con
            # el vídeo (aprende nuestra IP real del keepalive) y nos lo envía.
            "a=sendrecv", "",
        ])

    def _inc_build(self, code, reason, body=None):
        """Construye una respuesta al INVITE entrante (con o sin SDP)."""
        inc = self.inc
        to = inc["to"]
        if ";tag=" not in to:
            to = to + f";tag={inc['our_tag']}"
        lines = [f"SIP/2.0 {code} {reason}"]
        for v in inc["vias"]:
            lines.append(f"Via: {v}")
        lines += [
            f"From: {inc['from']}",
            f"To: {to}",
            f"Call-ID: {inc['call_id']}",
            f"CSeq: {inc['cseq']}",
            f"Contact: {self.contact()}",
            f"User-Agent: {UA}",
        ]
        if body:
            b = body.encode()
            lines += ["Content-Type: application/sdp",
                      f"Content-Length: {len(b)}", "", body]
        else:
            lines += ["Content-Length: 0", "", ""]
        return "\r\n".join(lines)

    def _remote_uri(self, inc):
        ct = inc.get("contact") or ""
        p = ct.find("sip:")
        if p >= 0:
            end = ct.find(">", p)
            return ct[p:end] if end > 0 else ct[p:].strip()
        frm = inc.get("from") or ""
        p = frm.find("sip:")
        if p >= 0:
            end = frm.find(">", p)
            return frm[p:end] if end > 0 else frm[p:].split(";")[0].strip()
        return f"sip:{inc.get('license','')}@{self.domain}"

    async def answer_incoming(self):
        inc = self.inc
        if not inc:
            return False, "no hay llamada entrante"
        if self.out and self.out.get("state") in self.ACTIVE_STATES:
            if self.out.get("incoming"):
                return False, "ya hay una llamada en curso"
            # Saliente en curso: al llamar a la placa, esta nos DEVUELVE la
            # llamada (con vídeo). Colgamos la saliente y nos quedamos con la
            # entrante, que es la que trae el vídeo (flujo "ver placa" de MEET).
            log("info", f"[{self.name}] cuelgo la saliente y me quedo con la "
                        f"llamada de vuelta de {inc['caller']}")
            try:
                await self.hangup()
            except Exception:
                pass
            self.out = None
        aud, vid = self._rtp_sockets()
        answer = self._sdp_answer(aud.getsockname()[1], vid.getsockname()[1])
        await self._send(self._inc_build(200, "OK", answer))
        self.cseq += 1
        remote = self._remote_uri(inc)
        self.out = {
            "call_id": inc["call_id"], "from_tag": inc["our_tag"], "cseq": self.cseq,
            "ruri": remote, "remote_target": remote, "target": inc["caller"],
            "state": "en curso", "to": inc["from"], "aud": aud, "vid": vid,
            "media_on": False, "answer_sdp": inc["sdp"], "incoming": True,
            "license": inc.get("license"), "started": now_iso(),
            "is_placa": inc.get("kind") == "placa",
        }
        log("info", f"[{self.name}] llamada entrante CONTESTADA de {inc['caller']}")
        set_history(inc.get("hist"), "atendida")
        STATE["ringing"] = None
        self.inc = None
        await self._start_media()
        self._update_outcall()
        return True, "atendida"

    async def reject_incoming(self):
        inc = self.inc
        if not inc:
            return False, "no hay llamada entrante"
        await self._send(self._inc_build(603, "Decline"))
        log("info", f"[{self.name}] llamada entrante RECHAZADA de {inc['caller']}")
        set_history(inc.get("hist"), "rechazada")
        STATE["ringing"] = None
        self.inc = None
        return True, "rechazada"

    @staticmethod
    def _dtmf_event(d):
        table = {str(n): n for n in range(10)}
        table.update({"*": 10, "#": 11, "A": 12, "B": 13, "C": 14, "D": 15})
        return table.get(str(d).upper())

    async def send_dtmf(self, digit):
        """Envía el dígito como RFC2833 (telephone-event) por el RTP de audio,
        que es como lo espera Asterisk (el SIP INFO daba 404)."""
        o = self.out
        if not o or o.get("state") not in ("en curso", "media"):
            return False, "no hay llamada activa"
        self._ensure_media()
        m = o.get("media") or {}
        if not m.get("ip") or not m.get("aport"):
            return False, "sin datos de media todavía (espera al 183)"
        ev = self._dtmf_event(digit)
        if ev is None:
            return False, "dígito no válido"
        sock = o.get("aud")
        if not sock:
            return False, "sin socket de audio"
        addr = (m["ip"], m["aport"])
        te, ssrc, base_ts = m["te"], m["ssrc"], m["ts"]
        pkts = []
        for i in range(4):                       # 4 paquetes del evento
            dur = 160 * (i + 1)
            marker = 0x80 if i == 0 else 0
            hdr = struct.pack("!BBHII", 0x80, marker | te, m["seq"] & 0xFFFF, base_ts, ssrc)
            pkts.append(hdr + struct.pack("!BBH", ev, 10, dur))   # vol 10, E=0
            m["seq"] += 1
        for _ in range(3):                       # 3 paquetes de fin (E=1)
            hdr = struct.pack("!BBHII", 0x80, te, m["seq"] & 0xFFFF, base_ts, ssrc)
            pkts.append(hdr + struct.pack("!BBH", ev, 0x80 | 10, dur))
            m["seq"] += 1
        for p in pkts:
            try:
                sock.sendto(p, addr)
            except Exception as e:
                return False, f"error RTP: {e}"
            await asyncio.sleep(0.02)
        m["ts"] = base_ts + 160 * 8
        log("info", f"[{self.name}] -> DTMF RTP '{digit}' a {addr[0]}:{addr[1]}")
        return True, f"DTMF '{digit}' (RTP) enviado"

    async def hangup(self):
        o = self.out
        if not o:
            return False, "no hay llamada"
        st = o.get("state")
        if st == "en curso":
            self.cseq += 1
            headers = [
                ("Via", self.via("z9hG4bK" + rand_token(12))), ("Max-Forwards", "70"),
            ] + self._route_headers() + [
                ("From", f"<{self.aor}>;tag={o['from_tag']}"),
                ("To", o["to"] or f"<{o['ruri']}>"), ("Call-ID", o["call_id"]),
                ("CSeq", f"{self.cseq} BYE"), ("User-Agent", UA),
            ]
            await self._send(build_request("BYE", o["remote_target"], headers))
            log("info", f"[{self.name}] -> BYE")
        elif st in ("calling", "sonando", "progreso", "media"):
            headers = [
                ("Via", self.via(o["branch"])), ("Max-Forwards", "70"),
                ("From", f"<{self.aor}>;tag={o['from_tag']}"),
                ("To", f"<{o['ruri']}>"), ("Call-ID", o["call_id"]),
                ("CSeq", f"{o['cseq']} CANCEL"), ("User-Agent", UA),
            ]
            await self._send(build_request("CANCEL", o["ruri"], headers))
            log("info", f"[{self.name}] -> CANCEL")
        self._cleanup_out("finalizado")
        return True, "colgado"

    def _cleanup_out(self, state="finalizado"):
        o = self.out
        if not o:
            return
        if self.media:                       # parar vídeo/audio antes de cerrar sockets
            try:
                self.media.close()
            except Exception:
                pass
            self.media = None
        for k in ("aud", "vid"):
            try:
                o[k].close()
            except Exception:
                pass
        o["state"] = state
        hid = o.get("hist")
        if hid and not o.get("incoming"):
            set_history(hid, "finalizada" if o.get("answered") else "sin respuesta")
        self._update_outcall()

    def _update_outcall(self):
        o = self.out
        STATE["outcall"] = None if not o else {
            "account": self.name, "target": o.get("target"),
            "state": o.get("state"), "started": o.get("started"),
            "answer_sdp": o.get("answer_sdp", ""),
            "is_placa": bool(o.get("is_placa")),
            "incoming": bool(o.get("incoming")),
            "license": o.get("license"),
        }

    def _log_answer_sdp(self):
        sdp = (self.out or {}).get("answer_sdp") or ""

        def mask(ln):
            i = ln.find("inline:")
            return (ln[:i + 7] + "***") if i >= 0 else ln

        red = "\n".join(mask(ln) for ln in sdp.splitlines())
        log("info", f"[{self.name}] SDP de la placa (clave oculta):\n{red}")

    async def _on_response(self, start, headers, body):
        o = self.out
        cid = get_header(headers, "Call-ID") or ""
        cseq = get_header(headers, "CSeq") or ""
        try:
            code = int(start.split()[1])
        except Exception:
            return
        # ¿respuesta al MESSAGE de abrir puerta?
        if self.msg and cid == self.msg.get("call_id") and "MESSAGE" in cseq:
            await self._on_message_response(code, start, headers)
            return
        if not o or cid != o.get("call_id"):
            log("debug", f"[{self.name}] <= {start}")
            return
        # log detallado de TODA respuesta a nuestra llamada (diagnóstico)
        log("info", f"[{self.name}] <= {start} (cseq={cseq})")
        if "INVITE" not in cseq:
            return
        if code in (401, 407) and not o["auth_tried"]:
            hdr = "WWW-Authenticate" if code == 401 else "Proxy-Authenticate"
            an = "Authorization" if code == 401 else "Proxy-Authorization"
            chal = get_header(headers, hdr)
            if chal:
                auth = self._auth_for(parse_auth_header(chal), "INVITE", o["ruri"], an)
                o["auth_tried"] = True
                self.cseq += 1
                o["cseq"] = self.cseq
                o["branch"] = "z9hG4bK" + rand_token(12)
                await self._send(self._build_invite(auth))
                log("debug", f"[{self.name}] -> INVITE (auth)")
            return
        to = get_header(headers, "To") or ""
        if ";tag=" in to:
            o["to"] = to
        if not o.get("route_set"):
            rr = []
            for h in get_all(headers, "Record-Route"):
                rr.extend(x.strip() for x in h.split(",") if x.strip())
            if rr:
                o["route_set"] = list(reversed(rr))
                log("debug", f"[{self.name}] route-set capturado ({len(rr)} saltos)")
        if body and "m=" in body:
            first = not o.get("answer_sdp")
            o["answer_sdp"] = body[:2000]
            self._ensure_media()         # ip/puertos de media para el DTMF RTP
            if first:
                self._log_answer_sdp()   # registra el SDP de la placa una vez
        if 100 <= code < 200:
            o["state"] = ("sonando" if code == 180
                          else "media" if code == 183 else "progreso")
            if code == 183:
                await self._start_media()   # early media: ya hay vídeo/audio
                if not o.get("incoming"):
                    o["answered"] = True
                    set_history(o.get("hist"), "contestada")
            self._update_outcall()
            return
        if 200 <= code < 300:
            ct = get_header(headers, "Contact") or ""
            p = ct.find("sip:")
            if p >= 0:
                end = ct.find(">", p)
                o["remote_target"] = ct[p:end] if end > 0 else ct[p:].strip()
            await self._send(self._build_ack())   # (re)ACK en cada 200 OK recibido
            o["state"] = "en curso"
            if not o.get("acked"):
                o["acked"] = True
                if not o.get("incoming"):
                    o["answered"] = True
                    set_history(o.get("hist"), "contestada")
                log("info", f"[{self.name}] llamada CONTESTADA por {o['target']}")
                self._log_answer_sdp()
                await self._start_media()
                self._update_outcall()
            return
        if o.get("state") == "finalizado":
            # 487 Request Terminated (u otro 4xx) que llega DESPUÉS de que
            # colgásemos nosotros (CANCEL/BYE). No es un rechazo de la placa.
            log("info", f"[{self.name}] llamada colgada (local): {start}")
            return
        log("warn", f"[{self.name}] llamada rechazada: {start}")
        self._cleanup_out(f"fallo {code}")

    # ----- abrir puerta por mensaje SIP (unlock_main / unlock_sec) -----
    def _build_message(self, auth=None):
        m = self.msg
        headers = [
            ("Via", self.via(m["branch"])), ("Max-Forwards", "70"),
            ("From", f"<{self.aor}>;tag={m['from_tag']}"),
            ("To", f"<{m['ruri']}>"), ("Call-ID", m["call_id"]),
            ("CSeq", f"{m['cseq']} MESSAGE"),
            ("Content-Type", "text/plain"), ("User-Agent", UA),
        ]
        if auth:
            headers.append(auth)
        return build_request("MESSAGE", m["ruri"], headers, m["text"])

    async def send_open(self, target, text):
        """Abre la puerta enviando un SIP MESSAGE con el texto 'unlock_main' o
        'unlock_sec' a la placa (mecanismo oficial de la app MeetMe)."""
        if not self.writer and not self.udp_transport:
            return False, "cuenta no conectada"
        self.cseq += 1
        self.msg = {
            "call_id": f"{rand_token(16)}@fermax-meet-sip",
            "from_tag": rand_token(8), "cseq": self.cseq,
            "branch": "z9hG4bK" + rand_token(12),
            "ruri": f"sip:{target}@{self.domain}", "text": text,
            "auth_tried": False,
        }
        await self._send(self._build_message())
        log("info", f"[{self.name}] -> MESSAGE '{text}' a {target}")
        return True, f"enviado '{text}'"

    async def _on_message_response(self, code, start, headers):
        m = self.msg
        log("info", f"[{self.name}] <= {start} (MESSAGE abrir)")
        if code in (401, 407) and not m["auth_tried"]:
            hdr = "WWW-Authenticate" if code == 401 else "Proxy-Authenticate"
            an = "Authorization" if code == 401 else "Proxy-Authorization"
            chal = get_header(headers, hdr)
            if chal:
                auth = self._auth_for(parse_auth_header(chal), "MESSAGE", m["ruri"], an)
                m["auth_tried"] = True
                self.cseq += 1
                m["cseq"] = self.cseq
                m["branch"] = "z9hG4bK" + rand_token(12)
                await self._send(self._build_message(auth))
                log("debug", f"[{self.name}] -> MESSAGE (auth)")
            return
        ok = 200 <= code < 300
        STATE["last_open"] = {"ok": ok, "text": m.get("text"),
                              "detail": start, "time": now_iso()}
        if ok:
            log("info", f"[{self.name}] ✅ apertura aceptada: {start}")
        else:
            log("warn", f"[{self.name}] apertura rechazada: {start}")

    async def _close(self):
        try:
            if self.writer:
                self.writer.close()
        except Exception:
            pass
        try:
            if self.udp_transport:
                self.udp_transport.close()
        except Exception:
            pass
        self.reader = self.writer = self.udp_transport = None


def code_is_provisional(start):
    try:
        return 100 <= int(start.split()[1]) < 200
    except Exception:
        return False


def parse_caller(frm):
    """Extrae (nombre_mostrado, usuario/licencia) de una cabecera From."""
    display = ""
    if '"' in frm:
        try:
            display = frm.split('"', 2)[1]
        except Exception:
            display = ""
    user = ""
    low = frm.lower()
    i = low.find("sip:")
    if i >= 0:
        rest = frm[i + 4:]
        for sep in ("@", ">", ";", " "):
            j = rest.find(sep)
            if j >= 0:
                rest = rest[:j]
        user = rest.strip()
    return display.strip(), user


def resolve_caller(display, user):
    """Devuelve (nombre, tipo) identificando al que llama con la lista de contactos.
    tipo = 'placa' | 'usuario'."""
    for c in STATE.get("contacts", []):
        if user and str(c.get("license")) == str(user):
            return (c.get("name") or display or user,
                    "placa" if c.get("placa") else "usuario")
    name = display or user or "desconocido"
    return name, "usuario"


# ---------------------------------------------------------------------------
# Panel web (ingress)
# ---------------------------------------------------------------------------
PANEL = """<!doctype html><html lang=es><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Fermax MEET SIP</title>
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#0f172a;color:#e2e8f0}
 header{padding:14px 18px;background:#020617;font-size:18px;font-weight:600}
 header .ver{font-size:12px;font-weight:500;color:#64748b;margin-left:6px}
 .wrap{padding:16px;max-width:900px;margin:0 auto}
 .card{background:#1e293b;border-radius:12px;padding:14px 16px;margin-bottom:14px}
 .acc{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #334155}
 .acc:last-child{border-bottom:0}
 .b{padding:3px 10px;border-radius:20px;font-size:12px;font-weight:700}
 .ok{background:#065f46;color:#d1fae5}.bad{background:#7f1d1d;color:#fee2e2}
 .mid{background:#78350f;color:#fef3c7}
 .call{font-size:13px;padding:6px 0;border-bottom:1px solid #334155}
 .hres{color:#cbd5e1;font-weight:600}
 .fxg{font-size:12px;font-weight:700;color:#93c5fd;margin:8px 0 2px}
 .fxs{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:13px;padding:4px 0;border-bottom:1px solid #1f2a3a}
 .fxs .b{padding:2px 8px;font-size:11px}
 small{color:#94a3b8}
 pre{white-space:pre-wrap;font-size:11px;color:#94a3b8;max-height:220px;overflow:auto}
 .hd{display:flex;justify-content:space-between;align-items:center;margin:2px 0 8px}
 h3{margin:0;font-size:15px}
 .cpy{background:#334155;color:#e2e8f0;border:0;border-radius:8px;padding:4px 12px;font-size:12px;font-weight:600;cursor:pointer}
 .cpy:hover{background:#475569}.cpy.ok{background:#065f46;color:#d1fae5}
 .actions{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}
 .act{background:#334155;color:#e2e8f0;border:0;border-radius:8px;padding:5px 11px;font-size:12px;font-weight:600;cursor:pointer}
 .act:hover{background:#475569}.act:disabled{opacity:.5;cursor:default}
 .act.door{background:#1d4ed8}.act.door:hover{background:#2563eb}
 .act.hang{background:#7f1d1d}.act.hang:hover{background:#991b1b}
 /* lista de contactos estilo tarjeta (icono + nombre + CALL) */
 .crow{display:flex;align-items:center;gap:14px;padding:10px 2px;border-bottom:1px solid #1f2a3a}
 .crow:last-child{border-bottom:0}
 .cico{flex:0 0 auto;width:34px;height:34px;border-radius:9px;display:flex;align-items:center;justify-content:center;font-size:18px;background:#1f2a3a}
 .cico.placa{background:#3b2f0b;color:#fbbf24}
 .cico.conc{background:#0b2f3b;color:#67e8f9}
 .cico.user{background:#0b1e3b;color:#93c5fd}
 .cico.num{background:#3b1f0b;color:#fdba74}
 .cinfo{flex:1;min-width:0}
 .cinfo b{display:block;font-size:15px;color:#e2e8f0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .cinfo small{font-size:12px}
 .callbtn{flex:0 0 auto;background:transparent;border:0;color:#38bdf8;font-size:14px;font-weight:800;letter-spacing:.5px;cursor:pointer;padding:8px 10px;border-radius:8px}
 .callbtn:hover{background:#13233b;color:#7dd3fc}
 .callbtn:active{transform:scale(.96)}
 .callbtn.door{color:#93c5fd;font-size:18px;padding:8px 12px}
 .callbtn.door:hover{background:#13233b}
 #ring{display:none;position:fixed;inset:0;background:rgba(2,6,23,.92);z-index:50;
   align-items:center;justify-content:center}
 #ring.on{display:flex}
 .rbox{background:#1e293b;border:1px solid #334155;border-radius:16px;padding:28px 26px;
   text-align:center;max-width:380px;width:90%;box-shadow:0 20px 60px rgba(0,0,0,.5)}
 .rbox .ic{font-size:46px;animation:shake 1s infinite}
 @keyframes shake{0%,100%{transform:rotate(0)}25%{transform:rotate(12deg)}75%{transform:rotate(-12deg)}}
 .rbox h2{margin:10px 0 2px;font-size:22px}
 .rbox .sub{color:#94a3b8;font-size:13px;margin-bottom:20px}
 .rbtns{display:flex;gap:12px;justify-content:center}
 .rbtn{border:0;border-radius:40px;padding:12px 22px;font-size:15px;font-weight:700;cursor:pointer;color:#fff}
 .rbtn.ans{background:#16a34a}.rbtn.ans:hover{background:#22c55e}
 .rbtn.rej{background:#dc2626}.rbtn.rej:hover{background:#ef4444}
 #callui{display:none;position:fixed;inset:0;background:#0b1220;z-index:49;flex-direction:column}
 #callui.on{display:flex}
 .callhdr{display:flex;align-items:center;justify-content:space-between;padding:14px 18px;color:#e2e8f0;font-size:18px;font-weight:700}
 .ctimer{color:#94a3b8;font-size:15px;font-weight:600;font-variant-numeric:tabular-nums}
 #callui #cam{flex:1;min-height:0;width:100%;max-width:100%;aspect-ratio:auto;object-fit:contain;background:#000;border-radius:0;margin:0}
 #callui .cstate{text-align:center;padding:6px 14px}
 #callui .hint{text-align:center;padding:0 14px 8px}
 .callbar{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;padding:14px;background:#0b1220;border-top:1px solid #1f2a3a}
 .callbar .rbtn{min-width:104px;display:inline-flex;align-items:center;justify-content:center;gap:6px}
 .rbtn.talk{background:#0ea5e9}.rbtn.talk:hover{background:#38bdf8}
 .rbtn.talk.on{background:#dc2626}
 .rbtn.door2{background:#1d4ed8}.rbtn.door2:hover{background:#2563eb}
 .keys{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:16px 0}
 .key{background:#334155;color:#e2e8f0;border:0;border-radius:10px;padding:14px 0;font-size:18px;font-weight:700;cursor:pointer}
 .key:hover{background:#475569}
 .cstate{color:#93c5fd;font-size:14px;margin-bottom:4px}
 .hint{color:#94a3b8;font-size:12px;margin-top:6px}
 #cam{width:100%;max-width:380px;aspect-ratio:4/3;background:#000;border-radius:12px;margin:8px 0}
 .rbox.call{max-width:440px}
 .probe{display:none}
 .dialv{background:#0b1220;border:1px solid #334155;border-radius:10px;padding:12px;margin-bottom:10px;text-align:center;font-size:24px;letter-spacing:3px;color:#e2e8f0;min-height:30px}
 /* modo kiosko: ?kiosk=1 -> solo Contactos + indicador En linea (video/atender/abrir salen solos en el overlay) */
 .konline{display:none}
 body.kiosk header{display:none}
 body.kiosk .k-hide{display:none!important}
 body.kiosk .probe{display:none!important}
 body.kiosk .wrap{padding-top:10px}
 body.kiosk .konline{display:flex;align-items:center;gap:8px;justify-content:center;margin:6px auto 2px;padding:8px 16px;max-width:440px;background:#0b1220;border:1px solid #334155;border-radius:999px;color:#e2e8f0;font-size:15px}
 .konline .dot{width:10px;height:10px;border-radius:50%;background:#64748b;flex:0 0 auto}
 .konline.on .dot{background:#22c55e}
 .konline.off .dot{background:#ef4444}
</style>
<script src="vendor/hls.min.js"></script></head><body>
<div id=callui>
 <div class=callhdr><span id=ctitle>Llamada</span><span id=ctimer class=ctimer></span></div>
 <video id=cam autoplay playsinline muted></video>
 <div class=cstate id=cstate></div>
 <div class=callbar>
  <button class="rbtn ans" id=unmute onclick="unmuteCam()">🔇 Oír</button>
  <button class="rbtn talk" id=talkbtn onclick="toggleTalk()">🎙️ Hablar</button>
  <button class="rbtn door2" id=opencall onclick="openDoorActive('MAIN')">🚪 Abrir</button>
  <button class="rbtn rej" onclick="hangcall()">📞 Colgar</button>
 </div>
 <div class=hint id=callhint>¿Dos puertas? <a href="#" style=color:#93c5fd onclick="openDoorActive('SECONDARY');return false">Abrir secundaria</a></div>
</div>
<div id=ring><div class=rbox>
 <div class=ic>📞</div>
 <h2 id=rtitle>Llamada entrante</h2>
 <div class=sub id=rsub></div>
 <div class=rbtns>
  <button class="rbtn ans" onclick="atender()">Atender</button>
  <button class="rbtn rej" onclick="rechazar()">Rechazar</button>
 </div>
</div></div>
<header>🔔 Fermax MEET <small class=ver>v{{VERSION}}</small></header>
<div class=wrap>
 <div id=konline class=konline><span class=dot></span><span id=konlinetxt>Conectando…</span></div>
 <div class="card probe"><div class=hd><h3>Cuentas</h3><button class=cpy onclick="cp('accs',this)">Copiar</button></div><div id=accs>…</div></div>
 <div class=card><div class=hd><h3>Contactos</h3><button class=cpy onclick="cp('conts',this)">Copiar</button></div><div id=conts><small>—</small></div></div>
 <div class="card k-hide"><div class=hd><h3>Llamar por número</h3></div>
  <div id=dialv class=dialv>—</div>
  <div class=keys>
   <button class=key onclick="dkey('1')">1</button><button class=key onclick="dkey('2')">2</button><button class=key onclick="dkey('3')">3</button>
   <button class=key onclick="dkey('4')">4</button><button class=key onclick="dkey('5')">5</button><button class=key onclick="dkey('6')">6</button>
   <button class=key onclick="dkey('7')">7</button><button class=key onclick="dkey('8')">8</button><button class=key onclick="dkey('9')">9</button>
   <button class=key onclick="dback()">⌫</button><button class=key onclick="dkey('0')">0</button><button class=key style=background:#16a34a onclick="dialcall()">Llamar</button>
  </div>
  <div class=hint>Marca el número (licencia) del usuario o placa y pulsa Llamar.</div>
 </div>
 <div class="card k-hide"><div class=hd><h3>Estado de Fermax MEET</h3><a id=fxlink class=cpy href="https://status-es-meetme.fermax.io/" target=_blank rel=noopener>Ver estado ↗</a></div><div id=fxstatus><small>—</small></div></div>
 <div class="card k-hide"><div class=hd><h3>Registro de llamadas</h3><button class=cpy onclick="cp('history',this)">Copiar</button></div><div id=history><small>sin actividad todavía</small></div></div>
 <div class="card k-hide probe"><div class=hd><h3>Actividad MQTT</h3><span id=mqttconn class=b>—</span></div><div id=mqttlog><small>—</small></div></div>
 <div class="card k-hide probe"><div class=hd><h3>Audio (RTP recibido)</h3><span id=rxaudiob class=b>—</span></div><div id=rxaudio><small>—</small></div></div>
 <div class="card k-hide probe"><div class=hd><h3>Vídeo (RTP recibido)</h3><span id=rxvideob class=b>—</span></div><div id=rxvideo><small>—</small></div></div>
 <div class="card probe"><div class=hd><h3>Llamadas recibidas (detalle)</h3><button class=cpy onclick="cp('calls',this)">Copiar</button></div><div id=calls><small>ninguna todavía</small></div></div>
 <div class="card probe"><div class=hd><h3>Nube (discovery)</h3><button class=cpy onclick="cp('disc',this)">Copiar</button></div><pre id=disc><small>—</small></pre></div>
 <div class="card probe"><div class=hd><h3>Log</h3><button class=cpy onclick="cp('log',this)">Copiar</button> <button class=cpy onclick="clearlog(this)">Borrar</button></div><pre id=log></pre></div>
</div>
<script>
function cp(id,btn){
 var t=document.getElementById(id).innerText;
 var done=function(){var o=btn.textContent;btn.textContent='¡Copiado!';btn.classList.add('ok');setTimeout(function(){btn.textContent=o;btn.classList.remove('ok')},1200)};
 if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(done,function(){fb(t,done)})}else{fb(t,done)}
}
function fb(t,done){var a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();try{document.execCommand('copy')}catch(e){}document.body.removeChild(a);done()}
async function clearlog(btn){try{await fetch('clearlog',{method:'POST'});document.getElementById('log').textContent='';var o=btn.textContent;btn.textContent='¡Borrado!';btn.classList.add('ok');setTimeout(function(){btn.textContent=o;btn.classList.remove('ok')},1200);}catch(e){}}
function esc(s){return String(s==null?'':s).replace(/[&<>\"]/g,function(m){return{'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[m]})}

// ---- contactos (placas / usuarios) ----
var CONTS=[];
async function loadContacts(){
 try{const r=await fetch('contacts');CONTS=await r.json();}catch(e){CONTS=[]}
 var box=document.getElementById('conts');
 if(!CONTS.length){box.innerHTML='<small>sin contactos (activa el modo nube con tu email y contraseña)</small>';return}
 box.innerHTML=CONTS.map(function(c,i){
  var traw=String(c.type||'usuario');var tU=traw.toUpperCase();
  var ico='📞',cls='user';
  if(c.placa){ico='🔔';cls='placa';}
  else if(tU=='CONCIERGE'||tU=='GUARD'){ico='🛎️';cls='conc';}
  var tmap={CONCIERGE:'conserje',HOME:'usuario',GUARD:'conserje'};
  var tag=c.placa?'placa':(tmap[tU]||esc(traw.toLowerCase()));
  var openb=c.placa?'<button class="callbtn door" data-i='+i+' data-a=open title="Abrir puerta">🚪</button>':'';
  return '<div class=crow><span class="cico '+cls+'">'+ico+'</span>'+
   '<div class=cinfo><b>'+esc(c.name)+'</b><small>'+esc(c.license||'')+' · '+tag+'</small></div>'+
   '<button class=callbtn data-i='+i+' data-a=call>CALL</button>'+openb+'</div>';
 }).join('');
 var btns=box.querySelectorAll('[data-a]');
 for(var k=0;k<btns.length;k++){btns[k].onclick=function(){act(this)}}
}
async function startCall(cid){
 try{const r=await fetch('call',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({contact_id:cid})});
  const d=await r.json();if(!d.ok)alert('No se pudo llamar: '+(d.error||d.msg||''));
 }catch(e){alert('Error de red al llamar')}
}
async function hangcall(){try{await fetch('hangup',{method:'POST'})}catch(e){}}
// ---- teclado numérico: llamar por número (licencia) ----
var DIAL='';
function dshow(){document.getElementById('dialv').textContent=DIAL||'—';}
function dkey(n){if(DIAL.length<12){DIAL+=n;dshow();}}
function dback(){DIAL=DIAL.slice(0,-1);dshow();}
async function dialcall(){
 if(!DIAL){return;}
 try{const r=await fetch('call',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({license:DIAL})});
  const d=await r.json();if(!d.ok){alert('No se pudo llamar: '+(d.error||d.msg||''));}else{DIAL='';dshow();}
 }catch(e){alert('Error de red al llamar')}
}
async function dtmf(dg){try{const r=await fetch('dtmf',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({digit:dg})});const d=await r.json();if(!d.ok)alert(d.error||d.msg||'')}catch(e){}}
async function openDoor(c,relay,btn){
 var o=btn.textContent;btn.disabled=true;btn.textContent='…';
 try{const r=await fetch('open',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({contact_id:c.contact_id,relay:relay})});
  const d=await r.json();btn.textContent=d.ok?'✓ enviado':'✗';
 }catch(e){btn.textContent='✗ red'}
 setTimeout(function(){btn.textContent=o;btn.disabled=false},2200);
}
async function act(btn){
 var c=CONTS[+btn.dataset.i],a=btn.dataset.a;
 if(a=='open'){await openDoor(c,'MAIN',btn);}   // mensaje SIP unlock_main
 else{await startCall(c.contact_id);}            // llamada SIP
}
var CAM=null,camUp=false,curTarget=null;
function startCam(){
 if(camUp)return;camUp=true;
 var v=document.getElementById('cam'),src='stream/stream.m3u8';
 if(window.Hls&&Hls.isSupported()){
  CAM=new Hls({liveSyncDurationCount:2,manifestLoadingMaxRetry:10,manifestLoadingRetryDelay:1000,levelLoadingMaxRetry:10});
  CAM.loadSource(src);CAM.attachMedia(v);
  CAM.on(Hls.Events.MANIFEST_PARSED,function(){v.play().catch(function(){})});
  CAM.on(Hls.Events.ERROR,function(e,d){if(d&&d.fatal&&CAM){try{CAM.startLoad()}catch(x){}}});
 }else{v.src=src;v.play().catch(function(){})}
}
function stopCam(){
 camUp=false;var v=document.getElementById('cam');
 if(CAM){try{CAM.destroy()}catch(e){}CAM=null}
 try{v.pause();v.removeAttribute('src');v.load()}catch(e){}
 v.muted=true;var u=document.getElementById('unmute');if(u)u.textContent='🔇 Oír';
}
function unmuteCam(){var v=document.getElementById('cam');v.muted=!v.muted;v.play().catch(function(){});
 document.getElementById('unmute').textContent=v.muted?'🔇 Oír':'🔊 Audio';}
async function openDoorActive(relay){
 try{const r=await fetch('open',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({license:curTarget,relay:relay})});
  const d=await r.json();var b=document.getElementById('opencall');if(b){var o=b.textContent;b.textContent=d.ok?'✓ enviado':'✗';setTimeout(function(){b.textContent=o},1800)}
 }catch(e){}
}
// ---- hablar: micro del navegador -> µ-law 8k -> WebSocket -> placa ----
var TALK=null,talkCtx=null,talkNode=null,talkStream=null,talking=false;
function muLaw(s){var B=0x84,C=32635,sign=(s<0)?0x80:0;if(sign)s=-s;if(s>C)s=C;s+=B;
 var e=7,m=0x4000;for(;(s&m)==0&&e>0;e--,m>>=1){}var man=(s>>(e+3))&0x0f;return (~(sign|(e<<4)|man))&0xff;}
async function startTalk(){
 try{talkStream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});}
 catch(e){alert('No se pudo acceder al micrófono. En Home Assistant el panel debe abrirse por HTTPS para permitir el micro.');return;}
 var u=new URL('talk',location.href);u.protocol=u.protocol.replace('http','ws');
 TALK=new WebSocket(u.href);TALK.binaryType='arraybuffer';
 talkCtx=new (window.AudioContext||window.webkitAudioContext)();
 var src=talkCtx.createMediaStreamSource(talkStream);
 talkNode=talkCtx.createScriptProcessor(2048,1,1);
 var ratio=talkCtx.sampleRate/8000,acc=0;
 talkNode.onaudioprocess=function(ev){
  if(!TALK||TALK.readyState!=1)return;
  var inp=ev.inputBuffer.getChannelData(0),out=[];
  for(var i=0;i<inp.length;i++){acc+=1;if(acc>=ratio){acc-=ratio;var v=Math.max(-1,Math.min(1,inp[i]));out.push(muLaw(v<0?v*32768:v*32767));}}
  if(out.length)TALK.send(new Uint8Array(out).buffer);
 };
 src.connect(talkNode);talkNode.connect(talkCtx.destination);
 talking=true;var tb=document.getElementById('talkbtn');tb.textContent='🔴 Hablando';tb.classList.add('on');
}
function stopTalk(){
 talking=false;var b=document.getElementById('talkbtn');if(b){b.textContent='🎙️ Hablar';b.classList.remove('on');}
 try{talkNode&&talkNode.disconnect()}catch(e){}try{talkCtx&&talkCtx.close()}catch(e){}
 try{talkStream&&talkStream.getTracks().forEach(function(t){t.stop()})}catch(e){}
 try{TALK&&TALK.close()}catch(e){}TALK=talkCtx=talkNode=talkStream=null;
}
function toggleTalk(){if(talking)stopTalk();else startTalk();}
var callT0=0,callTI=null;
function updTimer(){var s=Math.floor((Date.now()-callT0)/1000);var m=Math.floor(s/60),ss=s%60;var ct=document.getElementById('ctimer');if(ct)ct.textContent=(m<10?'0':'')+m+':'+(ss<10?'0':'')+ss;}
function showCall(oc){
 var box=document.getElementById('callui');
 var active=oc&&['calling','sonando','progreso','media','en curso'].indexOf(oc.state)>=0;
 if(active){
  curTarget=oc.license||oc.target||null;
  document.getElementById('ctitle').textContent=(oc.incoming?'Llamada de ':'Llamada: ')+esc(oc.target||'');
  var map={calling:'Llamando…',sonando:'Sonando…','progreso':'Conectando…',media:'Conectada · vídeo en curso','en curso':'En llamada'};
  document.getElementById('cstate').textContent=map[oc.state]||oc.state;
  var op=document.getElementById('opencall'),ch=document.getElementById('callhint');
  op.style.display=oc.is_placa?'':'none';ch.style.display=oc.is_placa?'':'none';
  if(oc.state=='media'||oc.state=='en curso')startCam();
  if(!box.classList.contains('on')){callT0=Date.now();if(callTI)clearInterval(callTI);callTI=setInterval(updTimer,1000);updTimer();}
  box.classList.add('on');
 }else{if(camUp)stopCam();if(talking)stopTalk();box.classList.remove('on');
  if(callTI){clearInterval(callTI);callTI=null;}var ct=document.getElementById('ctimer');if(ct)ct.textContent='';}
}

// ---- aviso de llamada entrante ----
function showRing(rg){
 var box=document.getElementById('ring');
 if(rg){
  var t=Date.parse(rg.time);
  if(t&&(Date.now()-t)>90000){box.classList.remove('on');return}  // caducada
  document.getElementById('rtitle').textContent='Atender llamada de '+(rg.caller||'desconocido');
  document.getElementById('rsub').textContent=(rg.kind=='placa'?'Placa de calle':'Usuario')+
    (rg.has_video?' · con vídeo':'')+' · '+(rg.account||'');
  box.classList.add('on');
 }else{box.classList.remove('on')}
}
async function atender(){
 document.getElementById('ring').classList.remove('on');
 try{const r=await fetch('answer',{method:'POST'});const d=await r.json();
  if(!d.ok)alert('No se pudo atender: '+(d.error||d.msg||''));}catch(e){alert('Error de red al atender')}
}
async function rechazar(){document.getElementById('ring').classList.remove('on');
 try{await fetch('reject',{method:'POST'})}catch(e){}}

async function tick(){
 try{const r=await fetch('status');const d=await r.json();
  document.getElementById('accs').innerHTML=Object.entries(d.accounts).map(([n,a])=>{
   let c=a.status=='REGISTRADO'?'ok':(a.status=='FALLO'?'bad':'mid');
   return `<div class=acc><div><b>${n}</b><br><small>${a.server} · ${a.user||'—'}</small></div>`+
          `<div style=text-align:right><span class="b ${c}">${a.status}</span><br><small>${a.detail||''}</small></div></div>`;
  }).join('')||'<small>sin cuentas configuradas</small>';
  // indicador "En linea" (modo kiosko): verde si alguna cuenta esta REGISTRADA
  var konline=Object.values(d.accounts||{}).some(function(a){return a.status=='REGISTRADO'});
  var kb=document.getElementById('konline');
  if(kb){kb.className='konline '+(konline?'on':'off');document.getElementById('konlinetxt').textContent=konline?'En línea':'Sin conexión';}
  document.getElementById('calls').innerHTML=(d.calls.length?d.calls.map(c=>
   `<div class=call><b>${esc(c.caller||c.account)}</b> <small>(${c.kind||'—'})</small> · ${c.time}`+
   ` <small>[audio:${c.has_audio?'sí':'no'} vídeo:${c.has_video?'sí':'no'}]</small></div>`).join('')
   :'<small>ninguna todavía</small>');
  // registro de llamadas (entrantes / salientes / aperturas)
  var H=d.history||[];var di={entrante:'📥',saliente:'📤',apertura:'🔓'};
  document.getElementById('history').innerHTML=(H.length?H.map(function(h){
   return `<div class=call>${di[h.dir]||'•'} <b>${esc(h.name)}</b> <small>(${esc(h.kind||h.dir)})</small> · <span class=hres>${esc(h.result||'')}</span> <small>${esc((h.time||'').replace('T',' ').slice(0,19))}</small></div>`;
  }).join(''):'<small>sin actividad todavía</small>');
  // estado de los servidores de Fermax MEET (Global + zona elegida)
  var fs=d.fermax_status||{};
  if(fs.overall){
   var ov=fs.overall=='ok'?'ok':(fs.overall=='unknown'?'mid':'bad');
   var fh='<div class=call><span class="b '+ov+'">'+esc(fs.overall_text||'')+'</span></div>';
   (fs.clusters||[]).forEach(function(cl){
    fh+='<div class=fxg>'+esc(cl.title)+'</div>';
    (cl.services||[]).forEach(function(s){
     var sc=s.status=='ok'?'ok':'bad';
     fh+='<div class=fxs><span>'+esc(s.name)+'</span><span class="b '+sc+'">'+esc(s.status_text||s.status)+'</span></div>';
    });
   });
   document.getElementById('fxstatus').innerHTML=fh;
  }
  // actividad MQTT (solo panel sonda)
  var mq=d.mqtt||{};var mc=document.getElementById('mqttconn');
  if(mc){
   if(mq.enabled){mc.className='b '+(mq.connected?'ok':'bad');mc.textContent=mq.connected?'conectado':'desconectado';}
   else{mc.className='b mid';mc.textContent='MQTT no activo';}
   document.getElementById('mqttlog').innerHTML=(mq.events&&mq.events.length?mq.events.map(function(l){return '<div class=call><small>'+esc(l)+'</small></div>';}).join(''):'<small>sin eventos</small>');
  }
  // media: paquetes RTP recibidos de la placa (audio / vídeo) por separado
  var md=d.media||{};
  var rab=document.getElementById('rxaudiob'),rvb=document.getElementById('rxvideob');
  if(rab){
   if(md.on){rab.className='b '+(md.audio>0?'ok':'mid');rab.textContent=(md.audio>0?'recibiendo':'esperando');
    document.getElementById('rxaudio').innerHTML='<b>'+md.audio+'</b> paquetes RTP';}
   else{rab.className='b mid';rab.textContent='sin llamada';document.getElementById('rxaudio').innerHTML='<small>—</small>';}
  }
  if(rvb){
   if(md.on){rvb.className='b '+(md.video>0?'ok':'bad');rvb.textContent=(md.video>0?'recibiendo':'SIN vídeo');
    document.getElementById('rxvideo').innerHTML='<b>'+md.video+'</b> paquetes RTP';}
   else{rvb.className='b mid';rvb.textContent='sin llamada';document.getElementById('rxvideo').innerHTML='<small>—</small>';}
  }
  showRing(d.ringing);
  showCall(d.outcall);
  document.getElementById('disc').textContent=d.discovery&&Object.keys(d.discovery).length?JSON.stringify(d.discovery,null,1):'—';
  document.getElementById('log').textContent=d.log.slice(0,80).join('\\n');
  // sonda de registro: muestra las tarjetas de diagnóstico solo si está activada
  var pr=document.querySelectorAll('.probe');
  for(var i=0;i<pr.length;i++)pr[i].style.display=d.probe?'block':'none';
 }catch(e){}
}
if(/[?&#]kiosk/.test(location.search+location.hash)){document.body.classList.add('kiosk');}
loadContacts();tick();setInterval(tick,2000);
</script></body></html>"""


async def start_panel():
    if web is None:
        return
    app = web.Application()

    async def index(_):
        return web.Response(text=PANEL.replace("{{VERSION}}", VERSION),
                            content_type="text/html")

    async def status(_):
        m = None
        for a in ACCOUNTS.values():
            if getattr(a, "media", None) and getattr(a.media, "running", False):
                m = a.media
                break
        STATE["media"] = (m.stats() if m
                          else {"on": False, "audio": 0, "video": 0})
        return web.json_response(STATE)

    async def clearlog_route(_):
        STATE["log"].clear()
        log("info", "log borrado desde el panel")
        return web.json_response({"ok": True})

    async def contacts(_):
        return web.json_response(STATE.get("contacts", []))

    async def open_door_route(request):
        """Abre la puerta enviando un SIP MESSAGE (unlock_main / unlock_sec) a la
        placa, que es el mecanismo oficial de la app MeetMe."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        c = _contact_by_id(data.get("contact_id"))
        license = data.get("license") or (c.get("license") if c else None)
        if not license:
            return web.json_response({"ok": False, "error": "contacto no encontrado"}, status=404)
        acc = _account_for(c) or _active_account()
        if not acc:
            return web.json_response({"ok": False, "error": "sin cuenta SIP"}, status=400)
        relay = str(data.get("relay", "MAIN")).upper()
        sec = relay in ("SECONDARY", "SEC", "2")
        text = "unlock_sec" if sec else "unlock_main"
        ok, msg = await acc.send_open(license, text)
        name = (c.get("name") if c else None) or str(license)
        res = ("abierta" if ok else "fallo") + (" (2ª puerta)" if sec else "")
        add_history("apertura", name, "placa", res)
        return web.json_response({"ok": ok, "msg": msg, "sent": text})

    async def dismiss(_):
        STATE["ringing"] = None
        return web.json_response({"ok": True})

    def _contact_by_id(cid):
        for c in STATE.get("contacts", []):
            if str(c.get("contact_id")) == str(cid):
                return c
        return None

    def _account_for(contact):
        if contact:
            a = ACCOUNTS.get(contact.get("home_tag"))
            if a:
                return a
        return next(iter(ACCOUNTS.values()), None)

    def _active_account():
        for a in ACCOUNTS.values():
            if a.out and a.out.get("state") in SipAccount.ACTIVE_STATES:
                return a
        return next(iter(ACCOUNTS.values()), None)

    async def call_route(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        c = _contact_by_id(data.get("contact_id"))
        # permite marcar un número (licencia) directamente desde el teclado
        license = data.get("license") or (c.get("license") if c else None)
        if not license:
            return web.json_response({"ok": False, "error": "contacto no encontrado"}, status=404)
        acc = _account_for(c)
        if not acc:
            return web.json_response({"ok": False, "error": "sin cuenta SIP"}, status=400)
        ok, msg = await acc.place_call(license)
        if ok and acc.out:
            acc.out["is_placa"] = fermax_cloud.is_placa(c) if c else False
            acc.out["license"] = license
            name = (c.get("name") if c else None) or str(license)
            kind = "placa" if acc.out["is_placa"] else "usuario"
            acc.out["hist"] = add_history("saliente", name, kind, "llamando")
            acc._update_outcall()
        return web.json_response({"ok": ok, "msg": msg})

    async def hangup_route(_):
        acc = _active_account()
        if not acc:
            return web.json_response({"ok": False, "error": "sin cuenta"}, status=400)
        ok, msg = await acc.hangup()
        return web.json_response({"ok": ok, "msg": msg})

    async def dtmf_route(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        digit = str(data.get("digit", "")).strip()
        if not digit:
            return web.json_response({"ok": False, "error": "falta digit"}, status=400)
        acc = _active_account()
        if not acc:
            return web.json_response({"ok": False, "error": "sin llamada"}, status=400)
        ok, msg = await acc.send_dtmf(digit)
        return web.json_response({"ok": ok, "msg": msg})

    async def answer_route(_):
        acc = next((a for a in ACCOUNTS.values() if a.inc), None)
        if not acc:
            return web.json_response({"ok": False, "error": "no hay llamada entrante"}, status=400)
        ok, msg = await acc.answer_incoming()
        return web.json_response({"ok": ok, "msg": msg})

    async def reject_route(_):
        acc = next((a for a in ACCOUNTS.values() if a.inc), None)
        if not acc:
            return web.json_response({"ok": False, "error": "no hay llamada entrante"}, status=400)
        ok, msg = await acc.reject_incoming()
        return web.json_response({"ok": ok, "msg": msg})

    async def talk_ws(request):
        """Recibe audio del navegador (µ-law 8 kHz, binario) y lo manda a la placa."""
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        try:
            async for m in ws:
                if m.type == web.WSMsgType.BINARY:
                    a = _active_account()
                    if a and a.media:
                        a.media.push_audio(m.data)
                elif m.type == web.WSMsgType.ERROR:
                    break
        except Exception:
            pass
        return ws

    # ---- API LAN sencilla para paneles externos (ESPHome / NSPanel) ----
    API_TOKEN = str((load_options() or {}).get("api_token", "") or "").strip()

    def _authed(request):
        if not API_TOKEN:
            return True
        tok = request.headers.get("X-Token") or request.query.get("token") or ""
        return tok == API_TOKEN

    async def api_state(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        oc = STATE.get("outcall") or {}
        rg = STATE.get("ringing") or {}
        fs = STATE.get("fermax_status") or {}
        return web.json_response({
            "ringing": bool(STATE.get("ringing")),
            "caller": rg.get("caller"), "kind": rg.get("kind"),
            "has_video": rg.get("has_video"),
            "in_call": bool(STATE.get("outcall")),
            "call_state": oc.get("state"), "call_target": oc.get("target"),
            "is_placa": oc.get("is_placa"), "incoming": oc.get("incoming"),
            "fermax_ok": fs.get("overall") == "ok",
            "fermax_status": fs.get("overall"),
            "fermax_text": fs.get("overall_text"),
        })

    async def api_snapshot(request):
        p = os.path.join(STREAM_DIR, "snapshot.jpg")
        if not os.path.exists(p):
            return web.Response(status=404, text="sin imagen")
        return web.FileResponse(p, headers={"Cache-Control": "no-store"})

    async def api_answer(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        acc = next((a for a in ACCOUNTS.values() if a.inc), None)
        if not acc:
            return web.json_response({"ok": False, "error": "no hay llamada entrante"}, status=400)
        ok, msg = await acc.answer_incoming()
        return web.json_response({"ok": ok, "msg": msg})

    async def api_reject(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        acc = next((a for a in ACCOUNTS.values() if a.inc), None)
        if not acc:
            return web.json_response({"ok": False, "error": "no hay llamada entrante"}, status=400)
        ok, msg = await acc.reject_incoming()
        return web.json_response({"ok": ok, "msg": msg})

    async def api_hangup(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        acc = _active_account()
        if not acc:
            return web.json_response({"ok": False, "error": "sin llamada"}, status=400)
        ok, msg = await acc.hangup()
        return web.json_response({"ok": ok, "msg": msg})

    async def api_open(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        relay = str(request.query.get("relay", "MAIN")).upper()
        lic = request.query.get("license")
        acc = _active_account()
        if not lic:
            lic = (STATE.get("outcall") or {}).get("license")
        if not lic:
            c = _contact_by_id(request.query.get("contact_id"))
            lic = c.get("license") if c else None
        if not lic or not acc:
            return web.json_response({"ok": False, "error": "sin placa"}, status=400)
        text = "unlock_sec" if relay in ("SECONDARY", "SEC", "2") else "unlock_main"
        ok, msg = await acc.send_open(lic, text)
        return web.json_response({"ok": ok, "msg": msg, "sent": text})

    async def api_call(request):
        if not _authed(request):
            return web.json_response({"error": "token"}, status=403)
        lic = request.query.get("license")
        c = _contact_by_id(request.query.get("contact_id"))
        if c and not lic:
            lic = c.get("license")
        acc = _account_for(c)
        if not lic or not acc:
            return web.json_response({"ok": False, "error": "falta license/contacto"}, status=400)
        ok, msg = await acc.place_call(lic)
        if ok and acc.out:
            acc.out["is_placa"] = fermax_cloud.is_placa(c) if c else True
            acc.out["license"] = lic
            acc._update_outcall()
        return web.json_response({"ok": ok, "msg": msg})

    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/snapshot.jpg", api_snapshot)
    app.router.add_route("*", "/api/answer", api_answer)
    app.router.add_route("*", "/api/reject", api_reject)
    app.router.add_route("*", "/api/hangup", api_hangup)
    app.router.add_route("*", "/api/open", api_open)
    app.router.add_route("*", "/api/call", api_call)

    app.router.add_post("/call", call_route)
    app.router.add_post("/hangup", hangup_route)
    app.router.add_post("/dtmf", dtmf_route)
    try:
        os.makedirs(STREAM_DIR, exist_ok=True)
        app.router.add_static("/stream/", STREAM_DIR)
        app.router.add_static("/vendor/", os.path.join(os.path.dirname(__file__), "vendor"))
    except Exception as e:
        log("warn", f"no se pudieron montar rutas estáticas: {e}")
    app.router.add_get("/", index)
    app.router.add_get("/status", status)
    app.router.add_post("/clearlog", clearlog_route)
    app.router.add_get("/contacts", contacts)
    app.router.add_post("/open", open_door_route)
    app.router.add_post("/dismiss", dismiss)
    app.router.add_post("/answer", answer_route)
    app.router.add_post("/reject", reject_route)
    app.router.add_get("/talk", talk_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", 8099)
    await site.start()
    log("info", "Panel en el puerto 8099 (ingress)")
    # 2º puerto para paneles externos (ESPHome / NSPanel) por la LAN
    try:
        api_site = web.TCPSite(runner, "0.0.0.0", 8098)
        await api_site.start()
        log("info", "API LAN en el puerto 8098 "
                    + ("(protegida con token)" if API_TOKEN else "(SIN token; pon api_token para proteger la apertura)"))
    except Exception as e:
        log("warn", f"no se pudo abrir la API LAN (8098): {e}")

    # --- MQTT discovery (opcional) -----------------------------------------
    if bool((load_options() or {}).get("mqtt_discovery", True)) and mqtt_bridge \
            and mqtt_bridge.available():
        def _mqtt_states():
            accts = STATE.get("accounts", {})
            registered = any(str(a.get("status")) == "REGISTRADO"
                             for a in accts.values())
            ringing = STATE.get("ringing")
            outcall = STATE.get("outcall")
            active = bool(outcall and outcall.get("state") in SipAccount.ACTIVE_STATES)
            if ringing:
                estado = "sonando"
            elif active:
                estado = "en llamada"
            elif registered:
                estado = "registrado"
            else:
                estado = "sin registrar"
            hist = STATE.get("history") or []
            llam = (ringing.get("caller") if ringing
                    else (hist[0]["name"] if hist else "—"))
            ap = next((e for e in hist if e.get("dir") == "apertura"), None)
            apertura = f'{ap["result"]} ({ap["time"][-8:]})' if ap else "—"
            return {"timbre": bool(ringing), "conectado": registered,
                    "estado": estado, "llamante": llam or "—", "apertura": apertura}

        async def _h_answer():
            acc = next((a for a in ACCOUNTS.values() if a.inc), None)
            return await acc.answer_incoming() if acc else (False, "no hay entrante")

        async def _h_reject():
            acc = next((a for a in ACCOUNTS.values() if a.inc), None)
            return await acc.reject_incoming() if acc else (False, "no hay entrante")

        async def _h_hangup():
            acc = _active_account()
            return await acc.hangup() if acc else (False, "sin cuenta")

        async def _h_open(relay):
            acc = next((a for a in ACCOUNTS.values() if a.inc), None)
            if acc and acc.inc and acc.inc.get("license"):
                lic = acc.inc["license"]
            else:
                c = next((x for x in STATE.get("contacts", [])
                          if fermax_cloud.is_placa(x)), None)
                if not c:
                    return False, "no hay placa"
                lic, acc = c.get("license"), _account_for(c)
            if not acc:
                return False, "sin cuenta"
            sec = str(relay).upper() in ("SEC", "SECONDARY", "2")
            ok, msg = await acc.send_open(lic, "unlock_sec" if sec else "unlock_main")
            add_history("apertura", str(lic), "placa",
                        ("abierta" if ok else "fallo") + (" (2ª puerta)" if sec else ""))
            return ok, msg

        handlers = {
            "answer": _h_answer, "reject": _h_reject, "hangup": _h_hangup,
            "open_main": lambda: _h_open("MAIN"), "open_sec": lambda: _h_open("SEC"),
        }
        global MQTT
        MQTT = mqtt_bridge.MqttBridge(asyncio.get_event_loop(), log, handlers, _mqtt_states)
        if MQTT.start():
            async def _mqtt_loop():
                while True:
                    try:
                        MQTT.publish_state()
                        STATE["mqtt"] = dict(enabled=True, **MQTT.status())
                    except Exception as e:
                        log("warn", f"MQTT publish: {e}")
                    await asyncio.sleep(1)
            asyncio.ensure_future(_mqtt_loop())


def _norm(s):
    import unicodedata
    return (unicodedata.normalize("NFKD", s or "")
            .encode("ascii", "ignore").decode().lower())


# clave de región (configuración) -> subcadena a buscar en el título del grupo
_REGION_SUB = {"europa": "europa", "asia": "asia", "america": "america"}


async def fermax_status_loop(region):
    """Cada 5 min descarga el estado de los servidores de Fermax MEET y deja en
    STATE solo 'Servicios Globales' + la zona elegida en la configuración."""
    if aiohttp is None:
        log("warn", "aiohttp no disponible: no se mostrará el estado de Fermax")
        return
    region = str(region or "europa").lower()
    sub = _REGION_SUB.get(region)
    allr = region in ("todas", "all", "")
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                data = await fx_status.fetch_status(s)
            cl = []
            for c in data.get("clusters", []):
                t = _norm(c.get("title"))
                if allr or "global" in t or (sub and sub in t):
                    cl.append(c)
            data["clusters"] = cl
            data["region"] = region
            STATE["fermax_status"] = data
            log("debug", f"Estado Fermax: {data.get('overall')} ({len(cl)} grupos)")
        except Exception as e:
            log("warn", f"estado de Fermax no disponible: {e}")
            STATE["fermax_status"] = {
                "overall": "unknown",
                "overall_text": "Estado no disponible",
                "clusters": [], "url": fx_status.STATUS_URL, "region": region,
            }
        await asyncio.sleep(300)


async def main():
    opts = load_options()
    answer_mode = opts.get("answer_mode", "observe")
    expires = int(opts.get("register_expires", 300))
    verify_tls = bool(opts.get("verify_tls", False))
    accounts = list(opts.get("accounts", []) or [])

    email = str(opts.get("fermax_email", "")).strip()
    password = str(opts.get("fermax_password", ""))
    api_base = str(opts.get("api_base") or "https://meetmestream.fermax.io").strip()
    STATE["probe"] = bool(opts.get("sonda_registro", False))
    status_region = str(opts.get("status_region", "europa") or "europa").lower()

    log("info", f"Arranque Fermax MEET SIP; modo={answer_mode}")
    await start_panel()
    asyncio.ensure_future(fermax_status_loop(status_region))

    # --- modo nube: login con email+contraseña y obtener credenciales SIP ---
    if email and password:
        log("info", f"Modo nube: login de {email} en {api_base}")
        cloud_accounts, discovery = await fermax_cloud.login_and_discover(
            api_base, email, password, verify_tls, log)
        STATE["discovery"] = discovery
        for ca in cloud_accounts:
            # evita duplicar una cuenta ya puesta a mano con el mismo usuario
            if any(str(a.get("sip_user")) == ca["sip_user"] for a in accounts):
                continue
            accounts.append(ca)
        if not cloud_accounts:
            log("warn", "La nube no devolvió credenciales SIP. Revisa 'discovery' en el panel.")
        # guarda config y contactos para las acciones del panel (abrir puerta…)
        CLOUD.update({"base": api_base, "email": email, "password": password,
                      "verify_tls": verify_tls})
        STATE["contacts"] = fermax_cloud.contacts_summary(fermax_cloud.LAST_HOMES)
        CLOUD["ready"] = True
        log("info", f"Contactos cargados: {len(STATE['contacts'])}")

    tasks = []
    for cfg in accounts:
        if not str(cfg.get("sip_user", "")).strip():
            log("warn", f"Cuenta '{cfg.get('name','?')}' sin sip_user, se omite")
            continue
        acc = SipAccount(cfg, answer_mode, expires, verify_tls)
        tasks.append(asyncio.ensure_future(acc.run()))

    if not tasks:
        log("warn", "No hay cuentas SIP. Pon fermax_email+fermax_password o 'accounts'.")
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
