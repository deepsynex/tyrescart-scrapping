"""Customer-facing Offer Banners & Offer Pages (data: services/offer_banners.py).

    /special-offers               the live "Special Offers Page" banners as cards linking to their offer pages
                                  (Client/special-offers.html)
    /special-offers/<url_key>     one offer: H1, banner image, page content, "Shop Now" (404 when the offer
                                  is missing, disabled or outside its display dates)
    offer_banners_for(page_code)  template helper for the banner sections (homepage, special_offers, services,
                                  home_usp); render them with templates/Client/offers/_banner_section.html
"""
import logging
import os

from flask import abort, render_template, request

from services import offer_banners as ob
from services.seo_builder import SITE_URL
from siteapp.clientroute import site_bp

logger = logging.getLogger(__name__)


def _local_hosts():
    """Old/other domains whose Banner Links are turned into paths on the current store."""
    raw = os.environ.get('OFFER_BANNER_LOCAL_DOMAINS', 'tyrescart.com,tyrescart.ae,tyresvision.com')
    return tuple(h.strip() for h in raw.split(',') if h.strip())


def present(banner):
    """What the templates need from one banner row."""
    title = ob.heading(banner)
    return {
        'id': banner['id'],
        'heading': title,
        'alt': title,
        'type': banner['type'],
        'content': banner.get('content') or '',
        'image': ob.image_url(banner),
        'image_mobile': ob.mobile_image_url(banner),
        'link': ob.public_link(banner.get('url_banner'), request.host, _local_hosts()),
        'newtab': bool(banner.get('newtab')),
        'offer_url': ob.offer_path(banner['url_key']),
        'page_content': banner.get('page_content') or '',
        'display_to': banner.get('display_to'),
    }


def offer_banners_for(page_code):
    """Live banners of a display page (empty list on any error, e.g. tables not created yet)."""
    if page_code not in ob.PAGE_CODES:
        return []
    try:
        return [present(b) for b in ob.live_banners(ob.DEFAULT_STORE, page_code)]
    except Exception:
        logger.exception('offer banners for %s unavailable', page_code)
        return []


@site_bp.app_context_processor
def _offer_banner_helpers():
    return {'offer_banners_for': offer_banners_for}


@site_bp.route('/special-offers')
def special_offers():
    return render_template('Client/special-offers.html', offers=offer_banners_for('special_offers'),
                           canonical_url=f'{SITE_URL}/special-offers')


@site_bp.route('/special-offers/<url_key>')
def offer_page(url_key):
    try:
        banner = ob.get_by_url_key(ob.DEFAULT_STORE, url_key)
    except Exception:
        logger.exception('offer page %s unavailable', url_key)
        banner = None
    if not ob.is_live(banner, store_code=ob.DEFAULT_STORE):
        abort(404)
    return render_template('Client/offers/offer.html', offer=present(banner),
                           page_title=ob.meta_title(banner), page_description=ob.meta_description(banner),
                           canonical_url=SITE_URL + ob.offer_path(url_key))
