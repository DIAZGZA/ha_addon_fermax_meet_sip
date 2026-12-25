<p align="center"><img src="fermax_meet_sip/logo.png" alt="Fermax MEET SIP" width="420"></p>

# Fermax MEET SIP — pasarela para Home Assistant

[![Añadir repositorio a Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FDIAZGZA%2Fha_addon_fermax_meet_sip)

Lleva tu videoportero **Fermax MEET** (el de la app **MeetMe**) a **Home
Assistant**. Las llamadas MEET son **SIP** sobre la **nube de Fermax**
(`sip.fermax.com`): este add-on actúa como **otro cliente SIP**.

> ✅ **Estado (v0.6):** con tu **email + contraseña de MeetMe** el add-on hace
> **login en la nube**, obtiene tus **placas y usuarios** y los registra (TLS 4443).
> Desde el panel puedes **llamar**, **ver el vídeo y oír** la placa, **hablar**,
> **atender/rechazar** llamadas entrantes y **abrir la puerta**. Además expone una
> **API en la LAN** (puerto 8098) para integrarlo en **paneles**: **NSPanel Pro**
> (vídeo completo), **Waveshare ESP32-S3-Touch-LCD-7** y **NSPanel** original
> (instantánea + botones). Ver [DOCS](fermax_meet_sip/DOCS.md).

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
