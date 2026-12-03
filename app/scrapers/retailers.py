"""Händler-/Prospekt-Seiten (Hagebau, Müller, Shops): Link-Diff + Seitenänderung."""
from app.scrapers.htmlwatch import HtmlWatchScraper


class RetailerScraper(HtmlWatchScraper):
    default_categories = ["RETAILER_NEWS"]
