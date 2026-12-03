"""Link-Diff-Monitor für Seiten ohne RSS (Hersteller, Händler, Prospekt-Übersichten, Datenbanken).

Methode (leichtgewichtig, ohne Selektoren, robust gegen Layout-Änderungen):
  1. Seite laden (robots.txt beachtet), alle <a href> mit Text einsammeln, nach include/exclude filtern.
  2. Jeder Link ist ein "Fund" mit stabiler ID (Hash der kanonischen URL). Neue Links => neue Funde.
  3. Optional (watch_page_hash): Hash über Überschriften+Linkmenge; Änderung => Fund "Seite geändert".
Es werden keine Dateien (z. B. PDFs) heruntergeladen oder ausgeführt.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from app.models import RawItem
from app.scrapers.base import Scraper, ScrapeResult
from app.utils.deduplication import item_id
from app.utils.helpers import canonical_url, clean_text, html_to_text, sha1, truncate
from app.utils.pdftext import PRICE_RE, summarize_pdf

PDF_MAX_BYTES = 12_000_000


def _tile_text(a) -> str:
    """Beschreibung/Preis zu einem Produktlink: kleinsten Elternblock nehmen, der nur dieses Produkt enthält."""
    node, best = a, ""
    for _ in range(4):
        node = node.parent
        if node is None:
            break
        if len(node.find_all(["h2", "h3", "h4"])) > 1:
            break
        txt = clean_text(node.get_text(" "))
        if len(txt) > 500:
            break
        best = txt
    return best


def extract_links(html: str, base_url: str, ex: dict) -> tuple[list[tuple[str, str]], str]:
    links, title, _ = extract_links_rich(html, base_url, ex)
    return links, title


def extract_links_rich(html: str, base_url: str, ex: dict) -> tuple[list[tuple[str, str]], str, dict[str, str]]:
    """-> (Links[(url, text)], Seitentitel, Zusatztexte {url: Kachelinfo inkl. Preis}). Mit `link_selector` nur passende Links."""
    soup = BeautifulSoup(html, "html.parser")
    page_title = clean_text(soup.title.get_text()) if soup.title else base_url
    include = [re.compile(p, re.I) for p in ex.get("link_include", [])]
    exclude = [re.compile(p, re.I) for p in ex.get("link_exclude", [])]
    same = ex.get("same_domain_only", True)
    base_host = urlsplit(base_url).netloc.lower()
    seen: dict[str, str] = {}
    extras: dict[str, str] = {}
    sel = ex.get("link_selector")
    anchors = soup.select(sel) if sel else soup.find_all("a", href=True)
    for a in anchors:
        if not a.get("href"):
            continue
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = canonical_url(urljoin(base_url, href))
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or (same and p.netloc.lower() != base_host):
            continue
        text = clean_text(a.get_text(" ")) or clean_text(a.get("title") or "") or \
            clean_text((a.find("img") or {}).get("alt", "") if a.find("img") else "")
        if len(text) < 3 and not url.lower().endswith(".pdf"):
            continue
        hay = f"{url} {text}"
        if include and not any(r.search(hay) for r in include):
            continue
        if exclude and any(r.search(hay) for r in exclude):
            continue
        if url not in seen:
            seen[url] = text or url.rsplit("/", 1)[-1]
            if sel:
                info = _tile_text(a)
                if info and info != text:
                    extras[url] = info
    return list(seen.items()), page_title, extras


def page_signature(html: str, links: list[tuple[str, str]]) -> str:
    soup = BeautifulSoup(html, "html.parser")
    heads = [clean_text(h.get_text(" ")) for h in soup.find_all(["h1", "h2", "h3"])][:40]
    return sha1("|".join(heads) + "#" + "|".join(sorted(u for u, _ in links)))


class HtmlWatchScraper(Scraper):
    default_categories: list[str] = []

    def _fetch(self) -> ScrapeResult:
        s = self.source
        if not s.url:
            return ScrapeResult(status="skipped", error="keine URL konfiguriert")
        ex = s.extraction
        pages = max(1, int(ex.get("pages", 1)))
        param = ex.get("page_param", "page")
        links: list[tuple[str, str]] = []
        extras: dict[str, str] = {}
        page_title, first_res = "", None
        for n in range(pages):
            url = s.url if n == 0 else f"{s.url}{'&' if '?' in s.url else '?'}{param}={n}"
            res = self.http.get(url)
            if n == 0:
                if not res.ok:
                    return self.from_http_error(res)
                first_res = res
            elif not res.ok:
                break
            lk, pt, ex_txt = extract_links_rich(res.text, res.url or url, ex)
            page_title = page_title or pt
            known = {u for u, _ in links}
            links += [(u, t) for u, t in lk if u not in known]
            extras.update(ex_txt)
        res = first_res
        max_links = int(ex.get("max_links", 50))
        items: list[RawItem] = []
        for url, text in links[:max_links]:
            is_pdf = url.lower().split("?")[0].endswith(".pdf")
            info = extras.get(url, "")
            price = PRICE_RE.search(info or "")
            items.append(RawItem(
                source_id=s.id, external_id=sha1(url)[:20], url=url, title=truncate(text, 180),
                text=(info if info else f"Neuer Link auf {page_title}: {text}"), kind="link",
                extra={"page_title": page_title, "is_pdf": is_pdf, "price": price.group(1) if price else None},
            ))
        self._enrich_pdfs(items)
        sig = page_signature(res.text, links)
        st = self.db.get_source_state(s.id)
        if ex.get("watch_page_hash") and st["page_hash"] and st["page_hash"] != sig:
            items.append(RawItem(
                source_id=s.id, external_id=f"page-{sig[:12]}", url=canonical_url(s.url),
                title=f"Seite geändert: {truncate(page_title, 120)}",
                text=html_to_text(res.text, 1500), kind="page_change", extra={"page_title": page_title}))
        return ScrapeResult(items=items, page_hash=sig, info={"links": len(links)})

    def _enrich_pdfs(self, items: list[RawItem]) -> None:
        """Neue PDF-Links (Prospekte/Kataloge) herunterladen und NUR deren Text auswerten. Max. N pro Lauf; nie im Baseline-Lauf."""
        limit = int(self.source.extraction.get("pdf_max_per_run", 2))
        if limit <= 0 or not self.db.get_source_state(self.source.id)["baseline_done"]:
            return
        kw = getattr(self, "keywords", None)
        brands = (kw.brands if kw else []) + (kw.retailers if kw else [])
        signals = kw.terms if kw else []
        done = 0
        for it in items:
            if done >= limit:
                break
            if not it.extra.get("is_pdf") or self.db.get_item(item_id(self.source.fam, it.external_id)):
                continue
            res = self.http.get(it.url, max_bytes=PDF_MAX_BYTES)
            done += 1
            if not res.ok:
                continue
            summ = summarize_pdf(res.content, brands, signals)
            if summ:
                it.text = f"PDF {it.title}: {summ.text}"
                it.extra.update(pdf_pages=summ.pages, pdf_text=summ.has_text, pdf_prices=summ.prices[:10])
