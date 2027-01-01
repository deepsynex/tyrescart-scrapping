"""Internal links in storefront descriptions (SEO): brand names and tyre sizes in a description become links to
their pages, e.g. "Michelin" -> /tyres/michelin and "205/55 R16" -> /tyres/size/205-55-r16.

Used on the product page (product description), the tyres listing (the brand / size / Tyres category Description,
also when client.js swaps it after a filter change) and the Tyres by Size page (/tyres/size).

Rules:
- only brands that have active products, matched by their exact (capitalised) name, so a brand called "Fortune" or
  "Atlas" is not linked inside ordinary text ("fortune", "atlas");
- only sizes that have active products (the /tyres/size directory), written as 205/55 R16, 205/55R16, 205/55 ZR16,
  195 R15C, 10 R22.5 or 33x12.5 R17;
- the first mention of each target only, at most MAX_LINKS links per description;
- never inside an existing link, a heading, a button, script / style or code; never a link to the page itself
  (exclude) or to a page the description already links to.
The brand and size lists are cached for CACHE_SECONDS.
"""

import html as html_lib
import logging
import re
import threading
import time

from db import get_connection

logger = logging.getLogger(__name__)

MAX_LINKS = 10
CACHE_SECONDS = 600
LINK_CLASS = 'font-semibold text-theme-primary underline underline-offset-2 transition-colors hover:text-theme-secondary'

# Text inside these tags is never linked.
_SKIP_TAGS = {'a', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'button', 'script', 'style', 'code', 'pre', 'textarea',
              'select', 'option', 'label', 'title', 'svg'}
_VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
_TAG_RE = re.compile(r'(<!--.*?-->|<[^>]+>)', re.S)
_TAG_NAME_RE = re.compile(r'^<\s*(/)?\s*([a-zA-Z0-9]+)')
_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)

# 205/55 R16, 205/55R16, 205/55 ZR16, 195 R15C, 10 R22.5, 33x12.5 R17 (not part of a longer token like LT265/70)
_SIZE_RE = re.compile(
    r'(?<![\w/.])(\d{2,3}(?:\s*[xX]\s*\d{1,2}(?:\.\d{1,2})?)?(?:\s*/\s*\d{2}(?:\.\d{1,2})?)?\s*Z?[Rr]\s*\d{2}(?:\.\d)?[Cc]?)(?![\w.])')

_cache = {'at': 0.0, 'brands': [], 'sizes': {}, 'brand_re': None, 'combined': None}
_lock = threading.Lock()


def size_key(text):
    """Comparable key of a written size: '205/55 ZR16' -> '2055516', '10 R22.5' -> '1022.5', '33X12.5 R17' -> '33x12.517'.
    Same as the 'key' of the /tyres/size directory entries."""
    s = (text or '').lower().replace('zr', 'r').replace('r', '')
    return re.sub(r'[^0-9a-z.]', '', s)


def _load():
    """(brands [(name, slug)], sizes {key: slug}) of active products, cached."""
    with _lock:
        if _cache['brand_re'] is not None and time.time() - _cache['at'] < CACHE_SECONDS:
            return _cache
        brands, sizes = [], {}
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT b.name, b.slug FROM brands b
                               WHERE b.deleted_at IS NULL AND b.status = 'active' AND b.slug IS NOT NULL AND b.slug <> ''
                                 AND EXISTS (SELECT 1 FROM products p WHERE p.brand_id = b.id
                                             AND p.status = 'active' AND p.deleted_at IS NULL)""")
                brands = [(r['name'].strip(), r['slug'].strip()) for r in cur.fetchall() if (r.get('name') or '').strip()]
        finally:
            conn.close()
        try:
            from siteapp.clientroute import _load_size_directory
            sizes = {s['key']: s['slug'] for s in _load_size_directory()}
        except Exception:
            logger.exception('Size directory unavailable for internal links')
        names = sorted({n for n, _ in brands if len(n) >= 3}, key=len, reverse=True)   # longest first: "Double Coin"
        brand_re = re.compile(r'(?<![\w-])(' + '|'.join(re.escape(n) for n in names) + r')(?![\w-])') if names else None
        brand_re = brand_re or re.compile(r'(?!x)x')   # no brands: matches nothing
        combined = re.compile(f'(?P<size>{_SIZE_RE.pattern})|(?P<brand>{brand_re.pattern})')
        _cache.update(at=time.time(), brands=brands, sizes=sizes, brand_re=brand_re, combined=combined)
        return _cache


def brand_href(slug):
    return f'/tyres/{slug}'


def size_href(slug):
    return f'/tyres/size/{slug}'


def size_href_for(size_text):
    """/tyres/size/<slug> for a written size or a size filter value ('205-55-16'), None when no such size page."""
    data = _load()
    slug = data['sizes'].get(size_key(size_text))
    return size_href(slug) if slug else None   # '205-55-16' and '205-55-r16' both give key '2055516'


def _anchor(href, text):
    return f'<a href="{html_lib.escape(href, quote=True)}" class="{LINK_CLASS}">{text}</a>'


def add_links(html, exclude=(), max_links=MAX_LINKS):
    """The description HTML (or plain text) with internal links added. exclude: hrefs never to link (the page itself).
    Returns the input unchanged on any error."""
    if not html or max_links <= 0:
        return html
    try:
        data = _load()
        brand_by_name = {n: s for n, s in data['brands']}
        sizes, combined = data['sizes'], data['combined']
        used = {h.rstrip('/').lower() for h in exclude if h}
        used |= {h.rstrip('/').lower() for h in _HREF_RE.findall(html)}   # already linked in the text
        count = 0
        skip_depth = 0
        out = []
        for part in _TAG_RE.split(str(html)):
            if not part:
                continue
            if part.startswith('<'):
                m = _TAG_NAME_RE.match(part)
                if m and not part.startswith('<!--'):
                    closing, name = bool(m.group(1)), m.group(2).lower()
                    if name in _SKIP_TAGS and name not in _VOID_TAGS and not part.rstrip().endswith('/>'):
                        skip_depth = max(0, skip_depth + (-1 if closing else 1))
                out.append(part)
                continue
            if skip_depth or count >= max_links:
                out.append(part)
                continue

            def repl(mt):
                nonlocal count
                text = mt.group(0)
                if count >= max_links:
                    return text
                if mt.group('size'):
                    slug = sizes.get(size_key(text))
                    href = size_href(slug) if slug else None
                else:
                    slug = brand_by_name.get(text)
                    href = brand_href(slug) if slug else None
                if not href or href.lower() in used:
                    return text
                used.add(href.lower())
                count += 1
                return _anchor(href, text)

            out.append(combined.sub(repl, part))
        return ''.join(out)
    except Exception:
        logger.exception('Internal links could not be added')
        return html


def exclude_for_path(path):
    """Hrefs that are the page itself, for a storefront path: /tyres/michelin, /tyres/size/205-55-r16."""
    path = (path or '').split('?')[0].rstrip('/')
    path = re.sub(r'^/[a-z]{2}(?=/tyres/)', '', path)   # /ar/tyres/... -> /tyres/...
    return {path} if path.startswith('/tyres') else set()


def exclude_for_filters(brands=(), sizes=()):
    """Hrefs of the brand / size filters a listing shows (its own pages), for the listing description."""
    out = {brand_href(b.strip().lower()) for b in brands if b and b.strip()}
    for s in sizes:
        href = size_href_for(s)
        if href:
            out.add(href)
    return out
