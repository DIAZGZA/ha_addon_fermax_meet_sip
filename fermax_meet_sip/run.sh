#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
bashio::log.info "Iniciando Fermax MEET SIP..."
exec python3 /app/sipprobe.py
