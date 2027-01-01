# app/siteapp/__init__.py
from siteapp.clientroute import site_bp
from siteapp import offer_pages  # noqa: F401  /en|ar/special-offers routes on site_bp
from siteapp import sitemap_xml  # noqa: F401  /sitemap.xml and its parts on site_bp
from siteapp import page_meta  # noqa: F401  FAQPage JSON-LD and the hero as og:image, added to finished pages

__all__ = ['site_bp']
