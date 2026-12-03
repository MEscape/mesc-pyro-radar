"""Scraper-Registry: Quelle (type) -> Scraper-Klasse."""
from __future__ import annotations

from app.scrapers.base import Scraper, ScrapeResult  # noqa: F401
from app.scrapers.forum import ForumListScraper, ForumRssScraper
from app.scrapers.htmlwatch import HtmlWatchScraper
from app.scrapers.manufacturers import ManufacturerScraper
from app.scrapers.retailers import RetailerScraper
from app.scrapers.pdfwatch import PdfWatchScraper
from app.scrapers.rss import RssScraper, SearchRssScraper
from app.scrapers.sitemap import SitemapScraper
from app.scrapers.youtube import YouTubeScraper

REGISTRY: dict[str, type[Scraper]] = {
    "forum_rss": ForumRssScraper, "forum_html": ForumListScraper, "rss": RssScraper,
    "youtube_channel": YouTubeScraper, "search_rss": SearchRssScraper, "sitemap": SitemapScraper, "pdf_watch": PdfWatchScraper, "html_watch": HtmlWatchScraper,
    "manufacturer_site": ManufacturerScraper, "retailer_site": RetailerScraper,
}


def get_scraper(source, http, db, keywords=None) -> Scraper | None:
    cls = REGISTRY.get(source.type)
    return cls(source, http, db, keywords) if cls else None
