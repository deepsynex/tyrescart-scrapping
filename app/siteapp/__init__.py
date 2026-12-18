# app/siteapp/__init__.py
from siteapp.clientroute import site_bp
from siteapp import offer_pages  # noqa: F401  /en|ar/special-offers routes on site_bp

__all__ = ['site_bp']
