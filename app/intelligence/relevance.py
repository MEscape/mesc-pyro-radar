"""Relevanz: deterministische Bewertung (ohne KI) + Zusammenführung mit KI-Urteil + Gesamt-Priorität."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config import Keywords
from app.models import AIItemResult, RawItem, Source


RAW_SCALE = 0.75


@dataclass
class DetScore:
    score: int
    reasons: list[str] = field(default_factory=list)
    matched_brands: list[str] = field(default_factory=list)
    matched_retailers: list[str] = field(default_factory=list)
    instant: bool = False
    negative: bool = False


def _find(words: list[str], hay: str) -> list[str]:
    hits = []
    for w in words:
        if re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", hay, re.I):
            hits.append(w)
    return hits


def deterministic_relevance(raw: RawItem, source: Source, categories: list[str], kw: Keywords,
                            weights: dict, is_new: bool, revived: bool) -> DetScore:
    title, text = raw.title, raw.text[:700]
    hay = f"{title}\n{text}"
    reasons: list[str] = []
    score = source.priority * 5
    reasons.append(f"Quelle {source.name} (Priorität {source.priority})")

    cw = sorted((weights.get(c, 0) for c in categories), reverse=True)
    if cw:
        score += cw[0] + 0.25 * sum(cw[1:3])
        if cw[0]:
            best = max(categories, key=lambda c: weights.get(c, 0))
            reasons.append(f"Kategorie {best}")

    brands = _find(kw.brands + source.keywords, hay)
    retailers = _find(kw.retailers, hay)
    terms = _find(kw.terms, hay)
    learned = _find(kw.learned, hay) if kw.learned else []
    score += min(12, 6 * len(brands)) + min(12, 6 * len(retailers)) + min(15, 5 * len(terms)) + min(6, 3 * len(learned))
    if brands:
        reasons.append("Marken: " + ", ".join(brands[:3]))
    if retailers:
        reasons.append("Händler: " + ", ".join(retailers[:3]))
    if terms:
        reasons.append("Schlüsselbegriffe: " + ", ".join(terms[:3]))

    if is_new and not revived:
        score += 10
        reasons.append("neu entdeckt")
    elif revived:
        score += 3
        reasons.append("älterer Thread wieder aktiv")

    negative = any(p.search(title) for p in kw.negative)
    if negative:
        score -= 40
        reasons.append("Kleinanzeige/Off-Topic-Muster")
    if source.id.endswith("sponsoren"):
        score -= 8
        reasons.append("Sponsoren-Beitrag (Werbung)")

    instant = any(p.search(f"{title} {text[:300]}") for p in kw.instant) and not negative
    score *= RAW_SCALE   # Rohsumme kann >100 werden; Skalierung verhindert Sättigung (Kalibrierung per Testfällen)
    return DetScore(score=max(0, min(100, int(round(score)))), reasons=reasons, matched_brands=brands,
                    matched_retailers=retailers, instant=instant, negative=negative)


_STATUS_FACTOR = {"confirmed": 1.0, "unclear": 1.0, "rumor": 0.9, "speculation": 0.85,
                  "advertisement": 0.75, "opinion": 0.7}


def final_relevance(det: DetScore, ai: AIItemResult | None, categories: list[str], status_hint: str,
                    revived: bool) -> tuple[int, str]:
    """Gibt (Relevanz 0-100, Status) zurück. KI und Regeln werden gemischt; Unsicherheit senkt den Wert."""
    status = ai.status if ai and ai.status != "unclear" else status_hint
    rel = det.score if ai is None else 0.5 * det.score + 0.5 * ai.relevance
    factor = _STATUS_FACTOR.get(status, 1.0)
    if status == "advertisement" and "BROCHURE_OR_PROSPECTUS" in categories:
        factor = 0.95                       # Prospekte sind per Definition Werbung, aber genau das Ziel
    if ai and ai.already_widely_known:
        factor *= 0.9
    if revived:
        factor *= 0.9
    return max(0, min(100, int(round(rel * factor)))), status


def priority_score(relevance: int, hype: int, det: DetScore, status: str, instant_floor: int,
                   is_new: bool) -> int:
    """Gesamtscore: Relevanz führt; Hype hebt nur relevante Funde an (kein Hype-Spam bei Off-Topic)."""
    boost = (hype / 100.0) * 25.0 * min(1.0, relevance / 50.0)
    score = relevance + boost
    if det.instant and is_new and status in ("confirmed", "unclear", "advertisement"):
        score = max(score, instant_floor)
    if det.negative:
        score = min(score, 40)
    return max(0, min(100, int(round(score))))


def band(score: int, thresholds: dict) -> str:
    if score >= thresholds.get("breaking", 90):
        return "BREAKING"
    if score >= thresholds.get("high", 75):
        return "HIGH PRIORITY"
    if score >= thresholds.get("interesting", 55):
        return "INTERESTING"
    if score >= thresholds.get("low", 30):
        return "LOW"
    return "ARCHIVE"
