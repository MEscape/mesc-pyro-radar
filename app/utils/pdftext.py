"""PDF-Prospekte/Kataloge: nur TEXT-Extraktion (kein Ausführen, keine Skripte). Größen-/Seitenlimits, Fehler -> None.

Liefert Preise, Artikelnummern und die relevanten Seiten (Marken/Neuheiten-Signale) als Kurztext für die Bewertung.
Bild-PDFs ohne Textebene werden erkannt und als solche gemeldet (kein OCR, bewusst).
"""
from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("radar.pdf")
PRICE_RE = re.compile(r"(?<![\d,.])(\d{1,3}(?:\.\d{3})*[,.]\d{2})\s*(?:€|(?:EUR|Euro)\b)", re.I)
ART_RE = re.compile(r"\b(?:Art\.?-?\s?Nr\.?|Artikelnummer)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-]{3,14})\b", re.I)
PDF_MAGIC = b"%PDF-"


@dataclass
class PdfSummary:
    pages: int = 0
    has_text: bool = False
    text: str = ""
    prices: list[str] = field(default_factory=list)
    articles: list[str] = field(default_factory=list)
    brands: list[str] = field(default_factory=list)
    relevant_pages: int = 0


def summarize_pdf(data: bytes, brands: list[str], signals: list[str], max_pages: int = 40, max_chars: int = 2200) -> PdfSummary | None:
    if not data.startswith(PDF_MAGIC):
        return None
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return PdfSummary(pages=len(reader.pages), has_text=False, text="PDF ist verschlüsselt – Inhalt nicht auswertbar.")
        total = len(reader.pages)
        low_brands = {b.lower(): b for b in brands}          # Originalschreibweise für die Ausgabe behalten
        low_signals = [s.lower() for s in signals]
        snippets, prices, articles, found = [], [], [], []
        chars = relevant = 0
        for idx, page in enumerate(reader.pages[:max_pages], start=1):
            try:
                txt = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - defekte Einzelseite überspringen
                continue
            chars += len(txt.strip())
            low = txt.lower()
            hit_brands = [orig for lb, orig in low_brands.items() if lb in low]
            if hit_brands or any(s in low for s in low_signals):
                relevant += 1
                found += [b for b in hit_brands if b not in found]
                prices += PRICE_RE.findall(txt)[:6]
                articles += ART_RE.findall(txt)[:4]
                if len(snippets) < 6:
                    snippets.append(f"S.{idx}: " + re.sub(r"\s+", " ", txt).strip()[:380])
        if chars < 50:
            return PdfSummary(pages=total, has_text=False, text=f"PDF mit {total} Seiten ohne Textebene (Bild-PDF) – Inhalt nicht automatisch lesbar.")
        body = " | ".join(snippets)
        meta = f"[{total} Seiten, {relevant} relevante; Preise: {', '.join(prices[:8]) or '–'}; ArtNr: {', '.join(articles[:6]) or '–'}] "
        return PdfSummary(pages=total, has_text=True, text=(meta + body)[:max_chars], prices=prices[:20], articles=articles[:20],
                          brands=found[:10], relevant_pages=relevant)
    except Exception as exc:  # noqa: BLE001
        log.warning("PDF nicht lesbar (%s)", type(exc).__name__)
        return None
