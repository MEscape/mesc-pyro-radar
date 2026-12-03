"""Content-Ideen für MESC: deterministische Vorlagen als Rückfall (ohne KI). Keine Clickbait-Titel."""
from __future__ import annotations

from datetime import datetime

from app.utils.helpers import truncate


def fallback_ideas(title: str, categories: list[str], brands: list[str], retailers: list[str],
                   competitor_hit: bool, now: datetime) -> tuple[str, list[str], bool]:
    """-> (Chance-Beschreibung, Titelvorschläge, zeitkritisch?)"""
    year = now.year if now.month < 11 else now.year  # Saison endet 31.12.; Titel nennen das Verkaufsjahr
    season = f"{year}/{str(year + 1)[-2:]}" if now.month >= 6 else f"{year - 1}/{str(year)[-2:]}"
    brand = brands[0] if brands else None
    retailer = retailers[0] if retailers else None
    cats = set(categories)
    titles: list[str] = []
    opp = ""
    urgent = False
    if "BROCHURE_OR_PROSPECTUS" in cats:
        who = retailer or "Händler"
        titles = [f"{who} Feuerwerk-Prospekt {season}: Alle Artikel im Überblick",
                  f"Prospekt-Check {who}: Was lohnt sich wirklich?"]
        opp = "Prospekt-Überblick mit Einordnung der Highlights; früh veröffentlichte Prospekt-Videos erzielen die meiste Aufmerksamkeit."
        urgent = True
    elif cats & {"NEW_FIREWORKS_RELEASE", "PRODUCT_NEWS", "MANUFACTURER_ANNOUNCEMENT"}:
        who = brand or truncate(title, 50)
        titles = [f"{who}: Das sind die Neuheiten {year if now.month < 11 else year}",
                  f"{who} im Überblick: Was ist wirklich neu?"]
        opp = "Produktüberblick bzw. Vergleich mit dem Vorjahressortiment; Zuschauer suchen vor dem Verkaufsstart gezielt nach Neuheiten."
        urgent = True
    elif "REGULATORY_NEWS" in cats:
        titles = ["Feuerwerksregeln aktuell: Was gilt für Silvester?", "Böllerverbot-Debatte: Der Stand der Dinge"]
        opp = "Erklär-/Nachrichtenvideo zur Rechtslage; hoher Informationsbedarf vor Silvester. Quellenlage vorher sorgfältig prüfen."
        urgent = True
    elif "EVENT_OR_EXHIBITION" in cats:
        titles = [f"Vorschießen & Events: Eindrücke und Highlights ({truncate(title, 40)})"]
        opp = "Event-Rückblick bzw. Terminhinweis, falls Zuschauer vor Ort sein können."
    elif "COMPETITOR_CONTENT" in cats:
        titles = [f"Eigener Blickwinkel zu: {truncate(title, 60)}"]
        opp = "Konkurrent hat veröffentlicht – eigene Perspektive, Vergleich oder tiefere Analyse statt Kopie."
    elif cats & {"VIRAL_DISCUSSION", "COMMUNITY_TREND"}:
        titles = [f"Community-Thema: {truncate(title, 60)} – Einordnung"]
        opp = "Diskussion greifen, Fakten sammeln und Community-Fragen beantworten."
    if opp and competitor_hit:
        opp += " Hinweis: Konkurrenz hat das Thema bereits behandelt – eigenen Mehrwert (Vergleich, Tests, Preise) herausarbeiten."
    return opp, titles[:3], urgent
