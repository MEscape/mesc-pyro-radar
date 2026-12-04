"""Zyklus-Steuerung: ein Lauf = 1 voller Zyklus (+ optional Turbo-Loop mit schnellen Zwischenzyklen).

Turbo-Loop (settings.loop / Variable LOOP_MINUTES): Innerhalb eines Actions-Laufs werden nur die als `fast: true`
markierten leichten Feeds alle ~2 Minuten erneut abgefragt (mit ETag/If-Modified-Since). Da jeder Lauf ~9 Minuten dauert
und der Zeitplan alle 10 Minuten startet, entsteht nahezu kontinuierliche Überwachung (Erkennung typisch in 2-3 Minuten).
"""
from __future__ import annotations

import logging
import time
from dataclasses import fields

from app.pipeline import Pipeline, RunStats
from app.utils.helpers import in_season, utcnow

log = logging.getLogger("radar.runner")


def merge_stats(total: RunStats, s: RunStats) -> RunStats:
    for f in fields(RunStats):
        a, b = getattr(total, f.name), getattr(s, f.name)
        if isinstance(a, int) and not isinstance(a, bool):
            setattr(total, f.name, a + b)
        elif isinstance(a, list):
            a.extend(x for x in b if x not in a)
        elif f.name == "ai":
            total.ai = b or a
        elif isinstance(a, dict):
            a.update(b)
    return total


def loop_minutes(cfg, env_value: str | None, now=None) -> int:
    """Gewünschte Loop-Dauer: Umgebungsvariable LOOP_MINUTES hat Vorrang vor settings.loop.minutes; optional nur in der Saison."""
    lc = cfg.settings.loop or {}
    try:
        minutes = int(env_value) if env_value not in (None, "") else int(lc.get("minutes", 0))
    except ValueError:
        minutes = 0
    if minutes > 0 and lc.get("only_in_season", True) and not in_season(now or utcnow(), cfg.settings.season):
        return 0
    return max(0, min(minutes, 20))


def run_cycles(cfg, db, http, notifier, ai, *, minutes: int = 0, after_cycle=None, sleep=time.sleep,
               monotonic=time.monotonic, now_fn=utcnow) -> tuple[RunStats, int]:
    """Erster Zyklus = alle fälligen Quellen; danach (falls minutes>0) schnelle Zyklen nur für `fast`-Quellen. -> (Summe, Zyklen)"""
    interval = int((cfg.settings.loop or {}).get("fast_interval_seconds", 120))
    deadline = monotonic() + minutes * 60
    total, cycles = RunStats(), 0
    while True:
        http.reset_budget() if hasattr(http, "reset_budget") else None
        ai.begin_cycle() if hasattr(ai, "begin_cycle") else None
        stats = Pipeline(cfg, db, http, notifier, ai, now_fn=now_fn).run(fast_only=cycles > 0)
        merge_stats(total, stats)
        cycles += 1
        if after_cycle:
            after_cycle(stats, cycles)
        if minutes <= 0 or monotonic() + interval + 25 >= deadline:
            break
        log.info("Turbo-Zyklus %d fertig – nächste schnelle Abfrage in %d s", cycles, interval)
        sleep(interval)
    return total, cycles
