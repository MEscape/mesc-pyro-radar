"""Direkte PDF-URL überwachen (z. B. fester Prospekt-/Katalog-Link): bei Änderung Text auswerten."""
from __future__ import annotations

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.helpers import canonical_url, sha256
from app.utils.pdftext import summarize_pdf

PDF_MAX_BYTES = 12_000_000


class PdfWatchScraper(Scraper):
    def _fetch(self) -> ScrapeResult:
        s = self.source
        if not s.url:
            return ScrapeResult(status="skipped", error="keine URL konfiguriert")
        res = self.http.get(s.url, max_bytes=PDF_MAX_BYTES)
        if not res.ok:
            return self.from_http_error(res)
        digest = sha256(res.content.hex()[:200000] + str(len(res.content)))
        st = self.db.get_source_state(s.id)
        if st["page_hash"] == digest:
            return ScrapeResult(items=[], page_hash=digest)
        kw = self.keywords
        summ = summarize_pdf(res.content, (kw.brands + kw.retailers) if kw else [], kw.terms if kw else [])
        if summ is None:
            return ScrapeResult(status="error", error="Antwort ist kein lesbares PDF")
        item = RawItem(source_id=s.id, external_id=f"pdf-{digest[:12]}", url=canonical_url(s.url),
                       title=f"PDF aktualisiert: {s.name}", text=summ.text, kind="page_change",
                       extra={"is_pdf": True, "pdf_pages": summ.pages, "pdf_text": summ.has_text, "pdf_prices": summ.prices[:10]})
        return ScrapeResult(items=[item], page_hash=digest)
