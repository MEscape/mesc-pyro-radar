"""Hersteller-Webseiten (Funke, WECO, NICO, ...): Link-Diff + Seitenänderung."""
from app.scrapers.htmlwatch import HtmlWatchScraper


class ManufacturerScraper(HtmlWatchScraper):
    default_categories = ["MANUFACTURER_ANNOUNCEMENT"]
