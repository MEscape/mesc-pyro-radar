"""HTTP-Client für Scraping: Timeouts, Retries, Rate-Limit pro Host, robots.txt, Größenlimit.

Hält sich an robots.txt, umgeht keine Logins/Paywalls/CAPTCHAs und erkennt Blockaden
(Cloudflare & Co.), ohne zu versuchen sie zu umgehen.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

log = logging.getLogger("radar.http")

_BLOCK_MARKERS = ("cf-chl", "just a moment", "attention required", "captcha", "access denied")


@dataclass
class HttpResult:
    url: str
    status: int = 0
    text: str = ""
    content: bytes = b""
    headers: dict = field(default_factory=dict)
    not_modified: bool = False
    blocked: bool = False
    robots_disallowed: bool = False
    error: str | None = None
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.error is None and (self.not_modified or 200 <= self.status < 300)


class HttpClient:
    def __init__(self, user_agent: str, connect_timeout: float = 8, read_timeout: float = 20,
                 max_bytes: int = 3_000_000, min_delay: float = 2.0, max_per_host: int = 60,
                 retries: int = 2, session: requests.Session | None = None,
                 sleep=time.sleep, clock=time.monotonic, respect_robots: bool = True,
                 host_delays: dict[str, float] | None = None):
        self.ua = user_agent
        self.timeout = (connect_timeout, read_timeout)
        self.max_bytes = max_bytes
        self.min_delay = min_delay
        self.host_delays = {k.lower(): float(v) for k, v in (host_delays or {}).items()}   # Mindestabstand je Host (überschreibt min_delay)
        self.max_per_host = max_per_host
        self.retries = retries
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Language": "de-DE,de;q=0.9,en;q=0.6"})
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}
        self._count: dict[str, int] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self.respect_robots = respect_robots
        self.last_elapsed_ms = 0.0

    def reset_budget(self) -> None:
        """Request-Zähler je Host zurücksetzen (Loop-Modus: pro Zyklus). robots.txt-Cache bleibt erhalten."""
        self._count.clear()

    # -- robots.txt ---------------------------------------------------------------
    def _robots_for(self, scheme: str, host: str) -> RobotFileParser | None:
        key = f"{scheme}://{host}"
        if key in self._robots:
            return self._robots[key]
        rp: RobotFileParser | None = RobotFileParser()
        try:
            self._throttle(host)
            r = self.session.get(f"{key}/robots.txt", timeout=self.timeout, allow_redirects=True)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            elif 400 <= r.status_code < 500:
                rp = None  # RFC 9309: kein robots.txt -> alles erlaubt
            else:  # 5xx: vorsichtig sein
                rp.parse(["User-agent: *", "Disallow: /"])
        except requests.RequestException as exc:
            log.warning("robots.txt für %s nicht lesbar (%s) – behandle als erlaubt", host, type(exc).__name__)
            rp = None
        self._robots[key] = rp
        return rp

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        rp = self._robots_for(p.scheme, p.netloc)
        return True if rp is None else rp.can_fetch(self.ua, url)

    # -- Rate-Limit --------------------------------------------------------------
    def _throttle(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None:
            wait = self.host_delays.get(host.lower(), self.min_delay) - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last[host] = self._clock()

    # -- GET -----------------------------------------------------------------------
    def get(self, url: str, *, etag: str | None = None, last_modified: str | None = None,
            headers: dict | None = None, max_bytes: int | None = None) -> HttpResult:
        p = urlsplit(url)
        host = p.netloc
        res = HttpResult(url=url)
        limit = max_bytes or self.max_bytes
        t0 = self._clock()
        if p.scheme not in ("http", "https"):
            res.error = "unsupported scheme"
            return res
        if not self.allowed(url):
            res.robots_disallowed = True
            res.error = "robots.txt disallows"
            log.info("robots.txt verbietet %s – übersprungen", url)
            return res
        if self._count.get(host, 0) >= self.max_per_host:
            res.error = "per-host request budget exhausted"
            return res
        h = dict(headers or {})
        if etag:
            h["If-None-Match"] = etag
        if last_modified:
            h["If-Modified-Since"] = last_modified
        for attempt in range(self.retries + 1):
            self._throttle(host)
            self._count[host] = self._count.get(host, 0) + 1
            try:
                r = self.session.get(url, headers=h, timeout=self.timeout, stream=True, allow_redirects=True)
                buf = bytearray()
                for chunk in r.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > limit:
                        break
                r.close()
                res.status, res.content = r.status_code, bytes(buf[:limit])
                res.headers = {k.lower(): v for k, v in r.headers.items()}
                res.url = str(r.url)
                enc = r.encoding or "utf-8"
                res.text = res.content.decode(enc, "replace")
            except requests.RequestException as exc:
                res.error = f"{type(exc).__name__}"
                if attempt < self.retries:
                    self._sleep(min(2 ** attempt * 1.5 + random.random(), 20))
                    continue
                return res
            res.error = None
            res.elapsed_ms = max(0.0, (self._clock() - t0) * 1000.0)
            self.last_elapsed_ms = res.elapsed_ms
            if res.status == 304:
                res.not_modified = True
                return res
            low = res.text[:4000].lower()
            if res.status in (401, 403, 451):          # Zugriff verweigert: nicht wiederholen, nicht umgehen
                res.blocked = True
                res.error = f"blocked (HTTP {res.status})"
                return res
            if res.status in (429, 503) and any(m in low for m in _BLOCK_MARKERS):
                res.blocked = True
                res.error = f"blocked (HTTP {res.status})"
                return res
            if res.status in (429, 500, 502, 503, 504) and attempt < self.retries:
                try:
                    ra = float(res.headers.get("retry-after", ""))
                except ValueError:
                    ra = 0
                self._sleep(min(max(ra, 2 ** attempt * 2), 45))
                continue
            if res.status >= 400:
                res.error = f"HTTP {res.status}"
            return res
        return res
