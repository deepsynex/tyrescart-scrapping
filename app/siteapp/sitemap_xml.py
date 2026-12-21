"""sitemap.xml and its parts as physical files in the project root (next to robots.txt), built from the database.

    sitemap.xml                sitemap index pointing at the parts below (robots.txt points here)
    sitemap-pages.xml          main pages (home, tyre listing and directories, contact, blog...) and live offer pages
    sitemap-cms-pages.xml      active CMS pages (admin Content > Pages), at the URL each one is served on
    sitemap-blogs.xml          published blog posts
    sitemap-brands.xml         brands that have active tyres: brand page and brand tyre listing
    sitemap-sizes.xml          every tyre size with active tyres (same list as the /tyres/size directory)
    sitemap-cars.xml           car make and model pages (the makes/models of the SEO content map)
    sitemap-products.xml       active, visible tyres, with their image
    sitemap-extra.xml          URLs added by hand in Klever Settings > Sitemap

write_files() builds them all and writes each file atomically (temp file + rename), so a request never sees half a
file. The routes serve the files; when sitemap.xml is missing or older than REBUILD_SECONDS it is written again
first, so new or disabled tyres, brands and pages show up on their own. The files differ per server (each has its
own database), so they are git-ignored and never deployed.

Only URLs that are their own canonical are listed (no redirects, no filtered or paged listings), so every
<loc> matches the page's <link rel="canonical">.

Klever Settings > Sitemap (visionadmin) shows summary(), writes the files now (Refresh now) and saves
get_settings()/save_settings() (settings table, key 'sitemap_settings'), which writes the files straight away:
    disabled_parts   parts not written and left out of sitemap.xml
    excluded_urls    paths taken out of every part (e.g. a page you don't want indexed)
    extra_urls       paths added in sitemap-extra.xml (skipped when another part already lists them)
It also edits robots.txt (read_robots()/save_robots()), the physical file in the project root.
"""
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from flask import abort, send_from_directory

import db
from models.setting import Setting
from services import offer_banners as ob
from services.seo_builder import SITE_URL
from siteapp.clientroute import site_bp

logger = logging.getLogger(__name__)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SERVICES_DIR = os.path.join(ROOT_DIR, 'app', 'services')
INDEX_FILE = 'sitemap.xml'
ROBOTS_FILE = 'robots.txt'
REBUILD_SECONDS = 3600
_write_lock = threading.Lock()

# What each part lists, for the admin page.
PART_LABELS = {
    'sitemap-pages.xml': ('Main pages', 'Home, tyre listing, brand / size / car directories, contact, blog and live offer pages'),
    'sitemap-cms-pages.xml': ('CMS pages', 'Active pages from Content > Pages, at the URL each one is shown on'),
    'sitemap-blogs.xml': ('Blog posts', 'Published blog posts'),
    'sitemap-brands.xml': ('Brands', 'Brands with active tyres: brand page and the brand tyre listing'),
    'sitemap-sizes.xml': ('Tyre sizes', 'Every tyre size with active tyres'),
    'sitemap-cars.xml': ('Cars', 'Car make and model pages'),
    'sitemap-products.xml': ('Tyres', 'Active, visible tyres with their image'),
    'sitemap-extra.xml': ('Extra URLs', 'URLs added by hand below'),
}

SETTINGS_KEY = 'sitemap_settings'
MAX_URL_LINES = 1000
MAX_ROBOTS_BYTES = 50000
_SITE_HOSTS = {urlsplit(SITE_URL).netloc.lower(), urlsplit(SITE_URL).netloc.lower().replace('www.', '', 1)}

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
    'sitemap-extra.xml': None,      # built from the settings in write_files()
}


# ---------------------------------------------------------------------------
# Edit settings (Klever Settings > Sitemap)
# ---------------------------------------------------------------------------

def normalize_url(value):
    """'/tyres/pirelli', 'https://www.tyresvision.com/tyres/pirelli/' -> '/tyres/pirelli'. ValueError when it isn't
    a page of this site."""
    v = (value or '').strip()
    if not v:
        raise ValueError('empty')
    if any(ch.isspace() for ch in v) or '#' in v or len(v) > 2000:
        raise ValueError('not a valid address')
    if v.lower().startswith(('http://', 'https://')):
        parts = urlsplit(v)
        if parts.netloc.lower() not in _SITE_HOSTS:
            raise ValueError(f'not on {SITE_URL}')
        v = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
    if not v.startswith('/') or v.startswith('//'):
        raise ValueError('start it with / or https://www.tyresvision.com/')
    if len(v) > 1 and v.endswith('/') and '?' not in v:
        v = v.rstrip('/') or '/'
    return v


def _url_list(raw, label):
    lines = raw.splitlines() if isinstance(raw, str) else list(raw or [])
    out, bad = [], []
    for n, line in enumerate(lines, 1):
        if not str(line).strip():
            continue
        try:
            u = normalize_url(str(line))
        except ValueError as e:
            bad.append(f'{label} line {n} ({str(line).strip()[:60]}): {e}')
            continue
        if u not in out:
            out.append(u)
    if len(out) > MAX_URL_LINES:
        bad.append(f'{label}: at most {MAX_URL_LINES} URLs.')
    return out, bad


def clean_settings(data):
    data = data or {}
    disabled = [n for n in (data.get('disabled_parts') or []) if n in PARTS]
    extra, bad1 = _url_list(data.get('extra_urls'), 'Extra URLs')
    excluded, bad2 = _url_list(data.get('excluded_urls'), 'Exclude URLs')
    if bad1 or bad2:
        raise ValueError('; '.join((bad1 + bad2)[:8]))
    return {'disabled_parts': disabled, 'extra_urls': extra, 'excluded_urls': excluded}


def _default_settings():
    return {'disabled_parts': [], 'extra_urls': [], 'excluded_urls': []}


def get_settings():
    try:
        saved = Setting.get(SETTINGS_KEY, None)
        return clean_settings(saved) if isinstance(saved, dict) else _default_settings()
    except Exception:
        logger.exception('sitemap: settings unreadable, using defaults')
        return _default_settings()


def save_settings(data):
    """Validate, save and write the sitemap files with the new settings."""
    clean = clean_settings(data)
    Setting.set(SETTINGS_KEY, clean, group='sitemap')
    write_files()
    return clean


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
    """Build every part from the database and write sitemap.xml and the part files. Parts that are turned off, or
    empty, get no file. Returns {part: url count} of the written parts."""
    with _write_lock:
        settings = get_settings()
        excluded = set(settings['excluded_urls'])
        built, seen = {}, set()
        for name, source in PARTS.items():
            if name in settings['disabled_parts']:
                continue
            if source is None:
                urls = [{'loc': u} for u in settings['extra_urls'] if u not in seen]
            else:
                try:
                    urls = source()
                except Exception:
                    logger.exception('sitemap: %s failed', name)
                    old = _read_part(name)      # keep the last good file rather than dropping the part
                    if old is not None:
                        built[name] = old
                        continue
                    urls = []
            urls = [u for u in urls if u['loc'] not in excluded]
            seen |= {u['loc'] for u in urls}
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


def ensure_files():
    """Write the files when sitemap.xml is missing or older than REBUILD_SECONDS (a failure keeps the old files)."""
    age = files_age()
    if age is None or age > REBUILD_SECONDS:
        try:
            write_files()
        except Exception:
            logger.exception('sitemap: writing the files failed')


def summary():
    """[{name, label, about, enabled, written, written_at, count, images, lastmod, sample}] per part, read from the files."""
    disabled = get_settings()['disabled_parts']
    out = []
    for name in PARTS:
        text = _read_part(name) or ''
        locs = re.findall(r'<loc>([^<]+)</loc>', text)
        days = re.findall(r'<lastmod>([^<]+)</lastmod>', text)
        label, about = PART_LABELS.get(name, (name, ''))
        try:
            written_at = os.path.getmtime(os.path.join(ROOT_DIR, name)) if text else None
        except OSError:
            written_at = None
        out.append({'name': name, 'label': label, 'about': about, 'enabled': name not in disabled,
                    'written': bool(text), 'written_at': written_at, 'count': len(locs), 'images': text.count('<image:loc>'),
                    'lastmod': max(days) if days else None, 'sample': locs[:1]})
    return out


# ---------------------------------------------------------------------------
# robots.txt (physical file, edited in Klever Settings > Sitemap)
# ---------------------------------------------------------------------------

def read_robots():
    try:
        with open(os.path.join(ROOT_DIR, ROBOTS_FILE), encoding='utf-8') as f:
            return f.read()
    except OSError:
        return ''


def save_robots(text):
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n').strip() + '\n'
    if len(text.encode('utf-8')) > MAX_ROBOTS_BYTES:
        raise ValueError('robots.txt is too long (at most 50 KB).')
    if not re.search(r'(?im)^\s*user-agent\s*:', text):
        raise ValueError('robots.txt needs at least one "User-agent:" line.')
    bad = [ln for ln in text.split('\n') if ln.strip() and not ln.lstrip().startswith('#')
           and not re.match(r'(?i)^\s*(user-agent|allow|disallow|sitemap|crawl-delay|host|clean-param|content-signal)\s*:', ln)]
    if bad:
        raise ValueError('Not a robots.txt rule: ' + '; '.join(b.strip()[:60] for b in bad[:5]))
    _write(ROBOTS_FILE, text)
    return text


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
