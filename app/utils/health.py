"""Optionaler Dead-Man's-Switch: Nach jedem erfolgreichen Lauf wird eine Ping-URL (z. B. healthchecks.io, kostenlos) aufgerufen.
Bleiben die Pings aus (GitHub-Zeitplan feuert nicht mehr), alarmiert der Dienst per E-Mail – auch wenn dieses System selbst nicht mehr läuft."""
from __future__ import annotations

import logging

import requests

log = logging.getLogger("radar.health")


def ping(url: str, failed: bool = False, session=None) -> bool:
    if not url:
        return False
    target = url.rstrip("/") + ("/fail" if failed else "")
    try:
        r = (session or requests).get(target, timeout=10)
        return r.status_code < 400
    except requests.RequestException as exc:
        log.warning("Healthcheck-Ping fehlgeschlagen (%s)", type(exc).__name__)       # nie die URL loggen
        return False
