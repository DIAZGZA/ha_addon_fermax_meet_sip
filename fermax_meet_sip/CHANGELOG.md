# Cambios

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
