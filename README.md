# Fermax MEET SIP — pasarela para Home Assistant

[![Añadir repositorio a Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FDIAZGZA%2Fha_addon_fermax_meet_sip)

Recibe en **Home Assistant** las llamadas de videoporteros **Fermax MEET** (los de
la app **MeetMe**). Las llamadas MEET son **SIP** y todo el sistema se registra en
la **nube de Fermax** (`sip.fermax.com`): este add-on actúa como **otro cliente
SIP** y detecta las llamadas entrantes.

> 🏗️ **Fase 1 (v0.1): sonda de registro.** Se registra con tus credenciales
> (UDP 5060 / TLS 4443), muestra el estado en un panel y **avisa en cada llamada**
> (evento `fermax_meet_call`). Aún **sin audio/vídeo** — eso llega en v0.2/v0.3.
> Primero confirmamos que un cliente SIP estándar puede registrarse y recibir.

## Instalación

1. **Ajustes → Complementos → Tienda de complementos → ⋮ → Repositorios**.
2. Añade `https://github.com/DIAZGZA/ha_addon_fermax_meet_sip` (o usa el botón de arriba).
3. Instala **Fermax MEET SIP**, configúralo (ver [DOCS](fermax_meet_sip/DOCS.md)) y arráncalo.

## ⚠️ Nota sobre credenciales

Hay dos capas: las **de la placa** y las **del desvío a la app** (la que recibe la
llamada). En instalaciones modernas la app entra con **email + contraseña de
invitación** y la **nube** le da la identidad SIP. Para recibir, el add-on necesita
las credenciales **del desvío**:
- **Parcela sin monitor** (licencia **ref. 1496**): el panel llama a
  `sip:USUARIO@sip.fermax.com` → usa ese `USUARIO`/contraseña.
- **Residente de comunidad** (solo email de invitación): puede requerir una fase que
  **replique el login en la nube**. Ver [DOCS](fermax_meet_sip/DOCS.md).

## Hoja de ruta

| Versión | Contenido |
|---|---|
| **v0.1** ✅ | Registro SIP (UDP/TLS) + detección de llamadas + evento HA |
| v0.2 | Audio bidireccional + **abrir puerta (DTMF)** |
| v0.3 | **Vídeo H.264** en el panel (go2rtc/WebRTC) |

## Idiomas / Languages

Documentación principal en **español**. Traducciones (EN/FR/IT/DE/PT) previstas al
estabilizar la v0.1.

---
Autor: **DIAZGZA**. Add-on no oficial, sin relación con FERMAX ELECTRÓNICA S.A.U.
«MEET» y «MeetMe» son marcas de Fermax; se citan solo por interoperabilidad.
