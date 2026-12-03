"""Video-Chancen-Engine für MESC: Wie früh, wie exklusiv, wie dringend ist ein Thema – und was ist vor dem Dreh zu klären?

Ergebnis: video_score 0-100 (getrennt vom Gesamtscore), Zeitfenster, Konkurrenz-Status, Formate, Prüfliste.
Ehrlichkeit: Der Konkurrenz-Check gilt nur für die ÜBERWACHTEN Kanäle und im Thread verlinkte Videos. Ist keine
Konkurrenz-Quelle aktiv, wird das ausdrücklich so gemeldet statt "keine Konkurrenz" zu behaupten.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

from app.utils.helpers import from_iso

TYPE_BONUS = {"BROCHURE_OR_PROSPECTUS": 15, "NEW_FIREWORKS_RELEASE": 12, "MANUFACTURER_ANNOUNCEMENT": 10, "PRODUCT_NEWS": 6,
              "REGULATORY_NEWS": 6, "EVENT_OR_EXHIBITION": 4, "RETAILER_NEWS": 3, "DISCOUNT_OR_OFFER": 2}
STATUS_PENALTY = {"rumor": 8, "speculation": 12, "opinion": 15, "advertisement": 5}
WINDOWS = [
    ("BROCHURE_OR_PROSPECTUS", "Stunden – die ersten Prospekt-Videos bekommen die meiste Reichweite"),
    ("NEW_FIREWORKS_RELEASE", "heute/24 h – vor dem Verkaufsstart suchen Zuschauer gezielt nach Neuheiten"),
    ("MANUFACTURER_ANNOUNCEMENT", "24–48 h"),
    ("REGULATORY_NEWS", "1–3 Tage – Quelle sorgfältig prüfen, Falschmeldungen schaden"),
    ("EVENT_OR_EXHIBITION", "bis zum Termin (Ankündigung früh, Rückblick danach)"),
    ("DISCOUNT_OR_OFFER", "bis das Angebot endet"),
]
FORMATS = {
    "BROCHURE_OR_PROSPECTUS": ["Short: 3 Highlights", "Video: Prospekt-Check mit Einordnung", "Livestream/Community-Post optional"],
    "NEW_FIREWORKS_RELEASE": ["Short: Erster Eindruck", "Video: Überblick/Vergleich zum Vorjahr"],
    "MANUFACTURER_ANNOUNCEMENT": ["Video: Hersteller-Neuheiten im Überblick"],
    "PRODUCT_NEWS": ["Short oder Video: Produktvorstellung"],
    "REGULATORY_NEWS": ["Erklär-Video: Was gilt jetzt?"],
    "EVENT_OR_EXHIBITION": ["Vlog/Rückblick", "Community-Post mit Termin"],
}
CHECKLIST = {
    "BROCHURE_OR_PROSPECTUS": ["Gültigkeit/Verkaufsstart im Prospekt prüfen", "Preise und Artikelnummern gegenprüfen", "Marken/Hersteller korrekt benennen"],
    "NEW_FIREWORKS_RELEASE": ["Quelle: offiziell, Händler oder nur Gerücht?", "Preis und Verfügbarkeit bestätigen", "Vergleich mit Vorjahressortiment"],
    "MANUFACTURER_ANNOUNCEMENT": ["Offizielle Hersteller-Quelle verlinken", "Zulassung/Kategorie (F2/F3) prüfen"],
    "REGULATORY_NEWS": ["Originalquelle/Gesetzestext lesen", "Gilt bundesweit oder nur lokal?", "Datum des Inkrafttretens"],
    "EVENT_OR_EXHIBITION": ["Datum, Ort, Einlass/Anmeldung prüfen", "Genehmigung zum Filmen klären"],
}
_STOP = {"der", "die", "das", "und", "mit", "für", "von", "im", "in", "am", "zum", "ist", "neu", "neue", "neuen", "feuerwerk", "silvester"}


@dataclass
class Opportunity:
    score: int = 0
    window: str = ""
    coverage: list[dict] = field(default_factory=list)       # [{"who", "title", "url", "age_h"|None, "kind": "kanal"|"thread-video"}]
    coverage_label: str = ""
    monitored: bool = False
    reasons: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)
    age_minutes: float | None = None
    scoop: bool = False
    yt_query: str = ""

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("score", "window", "coverage", "coverage_label", "monitored", "reasons", "formats",
                                               "checklist", "age_minutes", "scoop", "yt_query")}


def topic_query(title: str, brands: list[str], retailers: list[str], products: list[str]) -> str:
    """Suchbegriff für die YouTube-Konkurrenzprüfung: Produkt > Händler+Prospekt > Marke > Titelwörter."""
    low = title.lower()
    if products:
        return products[0]
    r = next((x for x in retailers if x.lower() in low), None)
    if r:
        return f"{r} Feuerwerk Prospekt"
    b = next((x for x in brands if x.lower() in low), None)
    words = [w for w in re.findall(r"[\wäöüß]+", title) if w.lower() not in _STOP and not re.fullmatch(r"20\d\d", w)]
    return f"{b} {' '.join(words[:3])}".strip() if b else " ".join(words[:5])


def youtube_search_url(query: str) -> str:
    return f"https://www.youtube.com/results?search_query={quote(query)}&sp=CAI%253D"      # sp = sortiert nach Hochladedatum


def compute_opportunity(*, priority: int, hype: int, categories: list[str], status: str, published_at: str | None,
                        now: datetime, coverage: list[dict], monitored: bool, is_new: bool, new_products: list[str],
                        title: str, brands: list[str], retailers: list[str], scoop_score: int = 82) -> Opportunity:
    reasons: list[str] = []
    score = 0.6 * priority
    cats = set(categories)
    bonus = max((TYPE_BONUS.get(c, 0) for c in cats), default=0)
    if bonus:
        score += bonus
        reasons.append(f"Themenart (+{bonus})")
    age_min: float | None = None
    if published_at and is_new:
        pub = from_iso(published_at)
        if pub:
            age_min = max(0.0, (now - pub).total_seconds() / 60.0)
            fb = 12 if age_min < 30 else 8 if age_min < 120 else 4 if age_min < 360 else 0 if age_min < 1440 else -10
            score += fb
            reasons.append(f"Alter {int(age_min)} Min. ({fb:+d})")
    if coverage:
        newest = min((c.get("age_h") for c in coverage if c.get("age_h") is not None), default=None)
        pen = 20 if newest is not None and newest < 6 else 30
        score -= pen
        reasons.append(f"Konkurrenz hat bereits Video(s) ({-pen:+d})")
        label = "⚠ Bereits Videos: " + "; ".join(f"{c['who']}: {c['title'][:60]}" for c in coverage[:2])
    elif monitored:
        score += 8
        reasons.append("noch kein Konkurrenzvideo in überwachten Kanälen (+8)")
        label = "✅ Noch kein Video in den überwachten Kanälen gefunden"
    else:
        label = "Konkurrenz-Check nicht möglich (keine Kanäle konfiguriert/erreichbar)"
    if hype >= 70:
        score += 8
        reasons.append("viraler Hype (+8)")
    if new_products:
        score += 4
        reasons.append("neues Produkt (+4)")
    pen = STATUS_PENALTY.get(status, 0)
    if pen:
        score -= pen
        reasons.append(f"Status {status} (-{pen})")
    final = max(0, min(100, int(round(score))))
    window = next((w for c, w in WINDOWS if c in cats), "kein besonderer Zeitdruck")
    if coverage:
        window = "Konkurrenz ist schon dran – nur mit eigenem Winkel (Vergleich, Preise, Test) lohnt es sich"
    formats = next((FORMATS[c] for c, _ in WINDOWS if c in cats and c in FORMATS), ["Community-Post/Short testen"])
    checklist = next((CHECKLIST[c] for c, _ in WINDOWS if c in cats and c in CHECKLIST), ["Quelle und Aktualität prüfen"])
    return Opportunity(score=final, window=window, coverage=coverage, coverage_label=label, monitored=monitored, reasons=reasons,
                       formats=formats, checklist=checklist, age_minutes=age_min,
                       scoop=final >= scoop_score and not coverage and monitored and status not in ("rumor", "speculation", "opinion"),
                       yt_query=topic_query(title, brands, retailers, new_products))


def fallback_brief(title: str, extra: dict, new_products: list[str], brands: list[str], retailers: list[str]) -> dict:
    """Deterministisches Briefing ohne KI – nur aus extrahierten Fakten (nichts erfunden)."""
    points: list[str] = []
    if extra.get("pdf_prices"):
        points.append("Preise im Prospekt: " + ", ".join(f"{p} €" for p in extra["pdf_prices"][:5]))
    if extra.get("price"):
        points.append(f"Preis laut Seite: {extra['price']} €")
    if new_products:
        points.append("Neue Produkte: " + ", ".join(new_products[:3]))
    if brands:
        points.append("Marken: " + ", ".join(brands[:4]))
    if retailers:
        points.append("Händler: " + ", ".join(retailers[:3]))
    return {"hook": title, "talking_points": points[:5], "verify": [], "short_idea": "", "thumbnail_text": ""}
