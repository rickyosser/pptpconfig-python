#!/bin/sh
# PPTPConfig wrapper — uses pkexec for privilege escalation (Wayland-compatible)
# Replaces the old consolehelper-based auth mechanism.
exec pkexec /usr/libexec/pptpconfig.py "$@"
