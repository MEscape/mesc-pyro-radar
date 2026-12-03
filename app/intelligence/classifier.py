"""Mehrfach-Klassifikation (16 Kategorien) per Regeln + Quellen-Hinweisen; Status-Hinweise (Gerücht/Werbung/...)."""
from __future__ import annotations

import re

from app.config import Keywords
from app.models import CATEGORIES, RawItem, Source

_RUMOR = re.compile(r"\b(ger[uü]cht|leak|geleakt|angeblich|vermutlich|spekulation|spekulationen|soll wohl|unbest[aä]tigt)\b", re.I)
_SPECUL = re.compile(r"\b(spekulation|spekulationen|spekuliert|vermutung|vermutlich|wunschliste|wunschdenken)\b", re.I)
_OPINION = re.compile(r"\b(meinung|diskussion|umfrage|eure|euer|erfahrungen|fragen|wie findet|was haltet)\b", re.I)
_AD = re.compile(r"\b(sponsor|anzeige|werbung|jetzt bestellen|gewinnspiel|rabatt|aktion)\b", re.I)


def classify(raw: RawItem, source: Source, kw: Keywords, extra_defaults: list[str] | None = None) -> list[str]:
    head = f"{raw.title}\n{raw.text[:500]}"
    cats: list[str] = []
    for cat, patterns in kw.category_patterns.items():
        if cat in CATEGORIES and any(p.search(head) for p in patterns):
            cats.append(cat)
    if raw.youtube_ids or raw.kind == "video":
        if "PRODUCT_VIDEO" not in cats:
            cats.append("PRODUCT_VIDEO")
    if source.role == "competitor" and "COMPETITOR_CONTENT" not in cats:
        cats.append("COMPETITOR_CONTENT")
    if raw.kind == "link" and raw.extra.get("is_pdf") and "BROCHURE_OR_PROSPECTUS" not in cats:
        cats.append("BROCHURE_OR_PROSPECTUS")
    # Quellen-Hinweise nur als Rückfall, damit nicht jeder Thread einer Rubrik pauschal hochgestuft wird
    if not cats:
        cats = [c for c in (source.categories + (extra_defaults or [])) if c in CATEGORIES]
    # Neuheiten-Treffer impliziert Produkt-News
    if "NEW_FIREWORKS_RELEASE" in cats and "PRODUCT_NEWS" not in cats:
        cats.append("PRODUCT_NEWS")
    return list(dict.fromkeys(cats)) or ["OTHER"]


def status_hint(title: str, text: str, categories: list[str], source: Source) -> str:
    """Deterministische Vorab-Einschätzung des Wahrheitsgehalts; die KI kann sie verfeinern.
    Rückgabe: confirmed | rumor | speculation | advertisement | opinion | unclear
    """
    head = f"{title}\n{text[:400]}"
    if _SPECUL.search(head):
        return "speculation"
    if _RUMOR.search(head):
        return "rumor"
    if source.id.endswith("sponsoren") or (_AD.search(title) and "BROCHURE_OR_PROSPECTUS" not in categories):
        return "advertisement"
    if _OPINION.search(title) and not {"BROCHURE_OR_PROSPECTUS", "NEW_FIREWORKS_RELEASE"} & set(categories):
        return "opinion"
    return "unclear"
