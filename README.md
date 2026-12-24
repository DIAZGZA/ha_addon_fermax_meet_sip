# Fermax MEET SIP — pasarela para Home Assistant

[![Añadir repositorio a Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FDIAZGZA%2Fha_addon_fermax_meet_sip)

Recibe en **Home Assistant** las llamadas de videoporteros **Fermax MEET** (los de
la app **MeetMe**). Las llamadas MEET son **SIP** y todo el sistema se registra en
la **nube de Fermax** (`sip.fermax.com`): este add-on actúa como **otro cliente
SIP** y detecta las llamadas entrantes.

> 🏗️ **Estado:** pon tu **email + contraseña de MeetMe** y el add-on hace el
> **login en la nube de Fermax**, obtiene las **credenciales SIP** de tus viviendas
> y las **registra** (UDP 5060 / TLS 4443), mostrando el estado en un panel y
> **avisando en cada llamada** (evento `fermax_meet_call`). Aún **sin audio/vídeo**
> — eso llega después. La app usa **Linphone** + API REST; el add-on reproduce ese
> flujo.

## Instalación

1. **Ajustes → Complementos → Tienda de complementos → ⋮ → Repositorios**.
2. Añade `https://github.com/DIAZGZA/ha_addon_fermax_meet_sip` (o usa el botón de arriba).
3. Instala **Fermax MEET SIP**, configúralo (ver [DOCS](fermax_meet_sip/DOCS.md)) y arráncalo.

## Credenciales

Solo necesitas tu **email + contraseña de la app MeetMe**. El add-on hace el login
en la nube de Fermax y obtiene por ti las credenciales SIP de cada vivienda. (Tu
email por sí solo **no** es una credencial SIP; por eso hace falta el login.)
Ver [DOCS](fermax_meet_sip/DOCS.md).

## Hoja de ruta

| Versión | Contenido |
|---|---|
| **v0.1** ✅ | Sonda de registro SIP (UDP/TLS) + detección de llamadas + evento HA |
| **v0.2** ✅ | **Login en la nube** → credenciales SIP automáticas y registro |
| v0.3 | **Abrir puerta** (REST por `homeId`) + audio |
| v0.4 | **Vídeo H.264** en el panel (go2rtc/WebRTC) |

## Idiomas / Languages

Documentación principal en **español**. Traducciones (EN/FR/IT/DE/PT) previstas al
estabilizar la v0.1.

---
Autor: **DIAZGZA**. Add-on no oficial, sin relación con FERMAX ELECTRÓNICA S.A.U.
«MEET» y «MeetMe» son marcas de Fermax; se citan solo por interoperabilidad.
