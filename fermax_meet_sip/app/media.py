"""
Motor de media para Fermax MEET.

La placa (vía el relay Asterisk de Fermax) manda su vídeo H.264 + audio PCMU por
RTP **sin cifrar**. Este módulo:

  1) Usa los sockets RTP de la llamada (los mismos que negoció el SDP).
  2) Envía keepalive RTP al relay para abrir el NAT (Asterisk usa symmetric RTP:
     devuelve el media a la dirección de origen de nuestros paquetes).
  3) Reenvía el RTP entrante (audio+vídeo) a un ffmpeg local que produce **HLS**,
     que el panel reproduce (ver y oír la placa).

El habla de vuelta (audio nuestro -> placa) se añadirá después; por ahora
mandamos silencio como keepalive.
"""

import asyncio
import os
import shutil
import socket
import struct


def _free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class MediaSession:
    def __init__(self, aud_sock, vid_sock, relay_ip, aport, vport, out_dir,
                 logger, apt=0, vpt=102):
        self.aud = aud_sock
        self.vid = vid_sock
        self.relay_ip = relay_ip
        self.aport = aport
        self.vport = vport
        self.out_dir = out_dir
        self.log = logger
        self.apt = apt           # payload type audio (0 = PCMU)
        self.vpt = vpt           # payload type vídeo (102 = H264)
        self.proc = None
        self.fwd = None
        self.ka_task = None
        self.running = False
        self.la = None           # puerto local donde escucha ffmpeg (audio)
        self.lv = None           # puerto local donde escucha ffmpeg (vídeo)
        self._seq = 0
        self._ts = 0
        self._vseq = 0
        self._vts = 0
        self._ssrc = 0x11AA22BB
        self._rx_a = 0           # paquetes RTP de audio recibidos de la placa
        self._rx_v = 0           # paquetes RTP de vídeo recibidos de la placa
        self._talk = bytearray()   # audio nuestro (µ-law 8k) pendiente de enviar
        self.talking = False

    def stats(self):
        return {"on": bool(self.running),
                "audio": self._rx_a, "video": self._rx_v}

    def _sdp(self):
        return (
            "v=0\r\n"
            "o=- 0 0 IN IP4 127.0.0.1\r\n"
            "s=fermax\r\n"
            "c=IN IP4 127.0.0.1\r\n"
            "t=0 0\r\n"
            f"m=audio {self.la} RTP/AVP {self.apt}\r\n"
            f"a=rtpmap:{self.apt} PCMU/8000\r\n"
            f"m=video {self.lv} RTP/AVP {self.vpt}\r\n"
            f"a=rtpmap:{self.vpt} H264/90000\r\n"
            f"a=fmtp:{self.vpt} packetization-mode=1\r\n"
        )

    async def start(self):
        if not shutil.which("ffmpeg"):
            self.log("warn", "media: ffmpeg no está instalado; no habrá vídeo")
            return False
        os.makedirs(self.out_dir, exist_ok=True)
        for f in os.listdir(self.out_dir):
            try:
                os.remove(os.path.join(self.out_dir, f))
            except Exception:
                pass
        self.la = _free_udp_port()
        self.lv = _free_udp_port()
        sdp_path = os.path.join(self.out_dir, "in.sdp")
        with open(sdp_path, "w", encoding="utf-8") as fh:
            fh.write(self._sdp())
        self.fwd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file,udp,rtp",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-use_wallclock_as_timestamps", "1",
            "-i", sdp_path,
            "-c:v", "copy", "-c:a", "aac", "-b:a", "64k", "-ar", "8000",
            "-f", "hls", "-hls_time", "1", "-hls_list_size", "5",
            "-hls_flags", "delete_segments+append_list+omit_endlist+independent_segments",
            "-hls_segment_type", "mpegts",
            os.path.join(self.out_dir, "stream.m3u8"),
            # 2ª salida: instantánea JPEG continua (para paneles ESP32 / NSPanel)
            "-map", "0:v:0", "-r", "2", "-q:v", "6", "-update", "1", "-y",
            os.path.join(self.out_dir, "snapshot.jpg"),
        ]
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        self.running = True
        loop = asyncio.get_event_loop()
        try:
            loop.add_reader(self.aud.fileno(), self._fwd, self.aud, True)
            loop.add_reader(self.vid.fileno(), self._fwd, self.vid, False)
        except (NotImplementedError, ValueError) as e:
            self.log("warn", f"media: no se pudo leer el socket ({e})")
        self.ka_task = asyncio.ensure_future(self._keepalive())
        self.log("info", f"media: HLS en marcha (ffmpeg audio:{self.la} vídeo:{self.lv})")
        return True

    def _fwd(self, sock, is_audio):
        try:
            data = sock.recv(8192)
        except (BlockingIOError, InterruptedError):
            return
        except Exception:
            return
        if not data or not self.fwd:
            return
        if is_audio:
            self._rx_a += 1
        else:
            self._rx_v += 1
        try:
            self.fwd.sendto(data, ("127.0.0.1", self.la if is_audio else self.lv))
        except Exception:
            pass

    def push_audio(self, ulaw):
        """Encola audio nuestro (µ-law 8 kHz) recibido del navegador para
        enviarlo a la placa. Se recorta si se acumula (evita latencia)."""
        if not ulaw:
            return
        self._talk += bytes(ulaw)
        if len(self._talk) > 8000:          # ~1 s máx. de cola
            del self._talk[:len(self._talk) - 8000]

    async def _keepalive(self):
        """Cada 20 ms enviamos un paquete RTP de audio al relay: nuestra voz si
        hay (abre NAT + habla), o silencio si no. El vídeo lleva un keepalive
        más espaciado para que Asterisk nos devuelva su vídeo."""
        silence = b"\xff" * 160
        n = 0
        try:
            while self.running:
                self._seq = (self._seq + 1) & 0xFFFF
                self._ts = (self._ts + 160) & 0xFFFFFFFF
                if len(self._talk) >= 160:
                    payload = bytes(self._talk[:160])
                    del self._talk[:160]
                else:
                    payload = silence
                hdr = struct.pack("!BBHII", 0x80, self.apt, self._seq, self._ts, self._ssrc)
                # VÍDEO: el relay de Fermax solo empieza a mandar el vídeo cuando
                # recibe un STUN Binding Request desde el puerto de vídeo del
                # cliente. Lo confirmamos capturando la app MeetMe real: manda un
                # STUN "pelado" de 20 bytes (type=0x0001, len=0, sin atributos)
                # desde su puerto de vídeo al puerto de vídeo del relay y acto
                # seguido llega el vídeo. El audio ya latcha con RTP (lo enviamos);
                # el vídeo, al ser recvonly, no tiene RTP nuestro, así que lo
                # abrimos con STUN igual que hace el iPhone. Seguido al principio
                # (abrir antes) y luego cada ~0,5s (mantener el NAT / consent).
                vstun = self.relay_ip and self.vport and (
                    (n < 150 and n % 5 == 0) or (n % 25 == 0))
                try:
                    if self.relay_ip and self.aport:
                        self.aud.sendto(hdr + payload, (self.relay_ip, self.aport))
                    if vstun:
                        stun = (struct.pack("!HHI", 0x0001, 0, 0x2112A442)
                                + os.urandom(12))
                        self.vid.sendto(stun, (self.relay_ip, self.vport))
                except Exception:
                    pass
                if n % 250 == 0:   # cada ~5s: cuántos paquetes RTP llegan de la placa
                    self.log("info",
                             f"media: rx audio={self._rx_a} vídeo={self._rx_v}")
                n += 1
                await asyncio.sleep(0.02)
        except asyncio.CancelledError:
            pass

    def close(self):
        """Cierre síncrono: quita los readers, para el keepalive y ffmpeg.
        No cierra los sockets de la llamada (los cierra el que los creó)."""
        if not self.running and not self.proc:
            return
        self.running = False
        try:
            loop = asyncio.get_event_loop()
        except Exception:
            loop = None
        for s in (self.aud, self.vid):
            try:
                if loop:
                    loop.remove_reader(s.fileno())
            except Exception:
                pass
        if self.ka_task:
            self.ka_task.cancel()
            self.ka_task = None
        if self.proc:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None
        if self.fwd:
            try:
                self.fwd.close()
            except Exception:
                pass
            self.fwd = None
        self.log("info", "media: detenida")

    async def stop(self):
        self.close()
