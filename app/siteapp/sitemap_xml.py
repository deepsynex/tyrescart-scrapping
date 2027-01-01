"""sitemap.xml and its parts as physical files in the project root (next to robots.txt), built from the database.

    sitemap.xml                sitemap index pointing at the parts below (robots.txt points here)
    sitemap-pages.xml          main pages (home, tyre listing and directories, contact, blog...) and live offer pages
    sitemap-cms-pages.xml      active CMS pages (admin Content > Pages), at the URL each one is served on
    sitemap-blogs.xml          published blog posts
    sitemap-brands.xml         brands that have active tyres: brand page and brand tyre listing
    sitemap-sizes.xml          every tyre size with active tyres (same list as the /tyres/size directory)
    sitemap-cars.xml           car make and model pages (the makes/models of the SEO content map)
    sitemap-products.xml       active, visible tyres, with their image

write_files() builds them all and writes each file atomically (temp file + rename), so a request never sees half a
file. The routes serve the files; when sitemap.xml is missing or older than REBUILD_SECONDS it is written again
first, so new or disabled tyres, brands and pages show up on their own. The files differ per server (each has its
own database), so they are git-ignored and never deployed.

SITEMAP_AUTO_REBUILD=0 in .env (live: the sitemap files are uploaded by hand) turns the hourly rewrite off: the
files on disk are served as they are, and they are only built when sitemap.xml is missing.

Only URLs that are their own canonical are listed (no redirects, no filtered or paged listings), so every
<loc> matches the page's <link rel="canonical">.
"""
import json
import logging
import os
import re
import threading
import time
from xml.sax.saxutils import escape

from flask import abort, send_from_directory

import db
from services import offer_banners as ob
from services.seo_builder import SITE_URL
from siteapp.clientroute import site_bp

logger = logging.getLogger(__name__)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SERVICES_DIR = os.path.join(ROOT_DIR, 'app', 'services')
INDEX_FILE = 'sitemap.xml'
REBUILD_SECONDS = 3600
_write_lock = threading.Lock()

# Main pages that aren't CMS pages (CMS pages come from the pages table below).
MAIN_PAGES = ['/', '/tyres', '/tyres/brands', '/tyres/size', '/tyres/cars', '/tyres/ev', '/special-offers',
              '/storelocator', '/contact', '/blog', '/sitemap']

# CMS page slugs served on another URL ('home' is '/', listed with the main pages); None = only a redirect.
CMS_SLUG_URLS = {
    'home': None,
    'off-road-4x4-tyres': '/tyres/off-road-4x4',
    'tyre-brands': None,       # 301 to /tyres/brands
    'tyres-by-car': None,      # 301 to /tyres/cars
}


def _rows(sql, params=None):
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params or ())
            return cur.fetchall()
    finally:
        conn.close()


def _day(value):
    return value.strftime('%Y-%m-%d') if hasattr(value, 'strftime') else None


def _abs(path):
    return path if path.startswith(('http://', 'https://')) else SITE_URL + ('' if path.startswith('/') else '/') + path


def _main_pages():
    urls = [{'loc': p} for p in MAIN_PAGES]
    try:
        for b in _rows("SELECT * FROM banner WHERE status = 1 AND store_code = %s AND url_key IS NOT NULL AND url_key <> ''",
                       (ob.DEFAULT_STORE,)):
            if ob.is_live(b, store_code=ob.DEFAULT_STORE):
                urls.append({'loc': ob.offer_path(b['url_key']), 'lastmod': _day(b.get('updated_at'))})
    except Exception:
        logger.exception('sitemap: offer pages skipped')
    return urls


def _cms_pages():
    urls = []
    for r in _rows("SELECT slug, updated_at FROM pages WHERE is_active = 1 AND deleted_at IS NULL ORDER BY slug"):
        slug = (r.get('slug') or '').strip()
        if not slug:
            continue
        path = CMS_SLUG_URLS.get(slug, f'/{slug}')
        if path:
            urls.append({'loc': path, 'lastmod': _day(r.get('updated_at'))})
    return urls


def _blogs():
    return [{'loc': f"/blog/{r['slug']}", 'lastmod': _day(r.get('updated_at') or r.get('published_at'))}
            for r in _rows("""SELECT slug, updated_at, published_at FROM blogs
                              WHERE deleted_at IS NULL AND status = 'published' AND slug IS NOT NULL AND slug <> ''
                                AND (published_at IS NULL OR published_at <= NOW())
                              ORDER BY published_at DESC, id DESC""")]


def _brands():
    urls = []
    for r in _rows("""SELECT b.slug, MAX(p.updated_at) AS updated_at FROM brands b
                      JOIN products p ON p.brand_id = b.id AND p.deleted_at IS NULL AND p.status = 'active'
                      WHERE b.status = 'active' AND b.slug IS NOT NULL AND b.slug <> ''
                      GROUP BY b.id, b.slug ORDER BY b.slug"""):
        day = _day(r.get('updated_at'))
        urls.append({'loc': f"/tyres/brands/{r['slug']}", 'lastmod': day})   # brand page (patterns, about)
        urls.append({'loc': f"/tyres/{r['slug']}", 'lastmod': day})          # that brand's tyres
    return urls


def _sizes():
    from siteapp.clientroute import _load_size_directory
    return [{'loc': f"/tyres/size/{s['slug']}"} for s in _load_size_directory() if s.get('slug')]


def _cars():
    urls = []
    for name in ('seo_car_makes.json', 'seo_car_models.json'):
        try:
            with open(os.path.join(_SERVICES_DIR, name), encoding='utf-8') as f:
                urls += [{'loc': f'/tyres/cars/{key}'} for key in sorted(json.load(f))]
        except Exception:
            logger.exception('sitemap: %s skipped', name)
    return urls


def _products():
    urls = []
    for r in _rows("""SELECT slug, updated_at, image_path, display_name FROM products
                      WHERE deleted_at IS NULL AND status = 'active' AND visibility = 'visible'
                        AND slug IS NOT NULL AND slug <> '' ORDER BY id"""):
        u = {'loc': f"/tyres/{r['slug']}", 'lastmod': _day(r.get('updated_at'))}
        img = (r.get('image_path') or '').strip()
        if img:
            u['image'] = _abs(img)
            u['image_title'] = (r.get('display_name') or '').strip()
        urls.append(u)
    return urls


PARTS = {
    'sitemap-pages.xml': _main_pages,
    'sitemap-cms-pages.xml': _cms_pages,
    'sitemap-blogs.xml': _blogs,
    'sitemap-brands.xml': _brands,
    'sitemap-sizes.xml': _sizes,
    'sitemap-cars.xml': _cars,
    'sitemap-products.xml': _products,
}


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def _urlset(urls):
    has_images = any(u.get('image') for u in urls)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
           + (' xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"' if has_images else '') + '>']
    for u in urls:
        out.append('  <url>')
        out.append(f"    <loc>{escape(_abs(u['loc']))}</loc>")
        if u.get('lastmod'):
            out.append(f"    <lastmod>{u['lastmod']}</lastmod>")
        if u.get('image'):
            out.append('    <image:image>')
            out.append(f"      <image:loc>{escape(u['image'])}</image:loc>")
            if u.get('image_title'):
                out.append(f"      <image:title>{escape(u['image_title'])}</image:title>")
            out.append('    </image:image>')
        out.append('  </url>')
    out.append('</urlset>')
    return '\n'.join(out) + '\n'


def _write(name, text):
    path = os.path.join(ROOT_DIR, name)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, path)


def write_files():
    """Build every part from the database and write sitemap.xml and the part files. Empty parts get no file.
    Returns {part: url count} of the written parts."""
    with _write_lock:
        built = {}
        for name, source in PARTS.items():
            try:
                urls = source()
            except Exception:
                logger.exception('sitemap: %s failed', name)
                old = _read_part(name)      # keep the last good file rather than dropping the part
                if old is not None:
                    built[name] = old
                continue
            if urls:
                built[name] = _urlset(urls)
        for name, text in built.items():
            if isinstance(text, str):
                _write(name, text)
        for name in PARTS:
            if name not in built:
                try:
                    os.remove(os.path.join(ROOT_DIR, name))
                except OSError:
                    pass
        index = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for name in PARTS:
            if name not in built:
                continue
            days = re.findall(r'<lastmod>([^<]+)</lastmod>', built[name])
            index.append('  <sitemap>')
            index.append(f'    <loc>{SITE_URL}/{name}</loc>')
            if days:
                index.append(f'    <lastmod>{max(days)}</lastmod>')
            index.append('  </sitemap>')
        index.append('</sitemapindex>')
        _write(INDEX_FILE, '\n'.join(index) + '\n')
        return {name: built[name].count('<url>') for name in built}


def _read_part(name):
    try:
        with open(os.path.join(ROOT_DIR, name), encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


def files_age():
    """Seconds since sitemap.xml was written, or None when there is no file."""
    try:
        return time.time() - os.path.getmtime(os.path.join(ROOT_DIR, INDEX_FILE))
    except OSError:
        return None


def auto_rebuild():
    """False when SITEMAP_AUTO_REBUILD is 0 / false / no / off in the environment (.env): keep the files on disk."""
    return os.getenv('SITEMAP_AUTO_REBUILD', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def ensure_files():
    """Write the files when sitemap.xml is missing, or older than REBUILD_SECONDS unless auto_rebuild() is off
    (a failure keeps the old files)."""
    age = files_age()
    if age is None or (auto_rebuild() and age > REBUILD_SECONDS):
        try:
            write_files()
        except Exception:
            logger.exception('sitemap: writing the files failed')


# ---------------------------------------------------------------------------
# Routes: serve the physical files
# ---------------------------------------------------------------------------

def _send(name):
    ensure_files()
    if not os.path.exists(os.path.join(ROOT_DIR, name)):
        abort(404)
    resp = send_from_directory(ROOT_DIR, name, mimetype='application/xml', max_age=3600)
    return resp


@site_bp.route('/sitemap.xml')
def sitemap_index():
    return _send(INDEX_FILE)


def _part_view(name):
    def view():
        return _send(name)
    view.__name__ = 'sitemap_part_' + name.replace('-', '_').replace('.xml', '')
    return view


for _name in PARTS:
    site_bp.add_url_rule('/' + _name, view_func=_part_view(_name))
