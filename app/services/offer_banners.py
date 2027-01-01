"""Offer Banners & Offer Pages (VisionAdmin > Marketing > Offer Banners).

Replaces the Magento Mageplaza Banner Slider + custom offer-page fields with ONE row per offer.
Where a banner shows is the "Display on Page" multi-select, stored in banner_display_page, instead
of copying the offer into one record per page. The storefront is English-only, so every banner is
store_code 'en' (the column is kept so another store view can be added later).

    banner                 the offer: names, images (relative paths), link, dates, page content, SEO
    banner_display_page    (banner_id, page_code) for homepage | special_offers | services | home_usp

Sections in this file:
    1. constants and table definitions (app/migrate_offer_banners.py creates the tables)
    2. text helpers: page URL, internal-suffix removal, H1 / meta fallbacks, live check, links
    3. BannerForm: the admin form's server-side validation (the "schema" of a banner)
    4. database access
"""
import re
from datetime import datetime, date, time, timedelta, timezone
from urllib.parse import urlsplit

from services.html_clean import clean_page_html
from services import banner_images

# ---------------------------------------------------------------------------
# 1. Constants and tables
# ---------------------------------------------------------------------------
STORE_CODES = ('en',)          # English-only storefront
DEFAULT_STORE = 'en'
TYPE_IMAGE, TYPE_ADVANCED = 0, 1
TYPE_LABELS = {TYPE_IMAGE: 'Image', TYPE_ADVANCED: 'Advanced'}
PAGE_CODES = {
    'homepage': 'Homepage Offers',
    'special_offers': 'Special Offers Page',
    'services': 'Services Page',
    'home_usp': 'Home USP Slider',
}
PER_PAGE_CHOICES = (20, 50, 100, 200)
UAE_TZ = timezone(timedelta(hours=4))
META_TITLE_LIMIT, META_DESCRIPTION_LIMIT = 60, 160

CREATE_BANNER_SQL = """
CREATE TABLE IF NOT EXISTS banner (
    id INT NOT NULL AUTO_INCREMENT,
    store_code VARCHAR(10) NOT NULL DEFAULT 'en',
    name VARCHAR(255) NOT NULL,
    url_key VARCHAR(255) NOT NULL,
    status TINYINT(1) NOT NULL DEFAULT 1,
    type SMALLINT NOT NULL DEFAULT 0 COMMENT '0 = Image, 1 = Advanced',
    image VARCHAR(255) NULL COMMENT 'path relative to OFFER_BANNER_IMAGE_ROOT, e.g. b/u/file.webp',
    image_mobile VARCHAR(255) NULL COMMENT 'relative path; empty = use image',
    title VARCHAR(255) NULL,
    url_banner VARCHAR(500) NULL,
    newtab TINYINT(1) NOT NULL DEFAULT 0,
    content TEXT NULL,
    display_from DATETIME NULL,
    display_to DATETIME NULL,
    sort_order INT NOT NULL DEFAULT 0,
    page_content TEXT NULL,
    meta_title VARCHAR(255) NULL,
    meta_description VARCHAR(500) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_banner_store_url_key (store_code, url_key),
    KEY idx_banner_store_code (store_code),
    KEY idx_banner_live (status, store_code, sort_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

CREATE_BANNER_DISPLAY_PAGE_SQL = """
CREATE TABLE IF NOT EXISTS banner_display_page (
    banner_id INT NOT NULL,
    page_code VARCHAR(32) NOT NULL,
    PRIMARY KEY (banner_id, page_code),
    KEY idx_banner_display_page_code (page_code),
    CONSTRAINT fk_banner_display_page_banner FOREIGN KEY (banner_id) REFERENCES banner (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


def create_tables(cursor):
    """Create both tables if they do not exist (safe to run again)."""
    cursor.execute(CREATE_BANNER_SQL)
    cursor.execute(CREATE_BANNER_DISPLAY_PAGE_SQL)


# ---------------------------------------------------------------------------
# 2. Text helpers and display rules
# ---------------------------------------------------------------------------
def slugify(text):
    """Page URL from a name: lowercase, a-z / 0-9 and single hyphens only."""
    text = (text or '').lower().replace('&', ' and ')
    return re.sub(r'[^a-z0-9]+', '-', text).strip('-')


# "... - en special_offers", "... - ar homepage", "... - en", "... | ar special offers"
_INTERNAL_SUFFIX_RE = re.compile(
    r'\s*[-\u2013\u2014|]\s*(?:en|ar|base)'
    r'(?:\s+(?:homepage|special[_ ]offers|services|home[_ ]usp|offers?|usp))*\s*$',
    re.IGNORECASE)


def strip_internal_suffix(name):
    """Remove the Magento admin suffix ('- en special_offers', '- ar homepage', '- en')."""
    return _INTERNAL_SUFFIX_RE.sub('', (name or '').strip()).strip()


def suffix_store(name):
    """'en' / 'ar' from a Magento name suffix, or None when the name has no suffix."""
    m = _INTERNAL_SUFFIX_RE.search((name or '').strip())
    if not m:
        return None
    code = re.search(r'\b(en|ar|base)\b', m.group(0), re.IGNORECASE).group(1).lower()
    return None if code == 'base' else code


def suffix_page(name):
    """The display page named in a Magento suffix ('- en special_offers' -> 'special_offers')."""
    m = _INTERNAL_SUFFIX_RE.search((name or '').strip())
    if not m:
        return None
    for code in PAGE_CODES:
        if re.search(code.replace('_', '[_ ]'), m.group(0), re.IGNORECASE):
            return code
    return None


def heading(banner):
    """Offer page H1 / image alt: Banner title, else Name, never with an internal suffix."""
    return strip_internal_suffix(banner.get('title')) or strip_internal_suffix(banner.get('name'))


def meta_title(banner):
    return (banner.get('meta_title') or '').strip() or heading(banner)


def meta_description(banner):
    """Meta Description, else one built from the Banner title."""
    text = (banner.get('meta_description') or '').strip()
    if text:
        return text
    text = f'{heading(banner)}. Shop this offer now at TyresVision UAE, with fitting at a centre near you or at your location.'
    if len(text) > META_DESCRIPTION_LIMIT:
        text = text[:META_DESCRIPTION_LIMIT - 1].rsplit(' ', 1)[0].rstrip(' .,،') + '…'
    return text


def now_uae():
    """Current UAE time, naive (display_from / display_to are stored as UAE local time)."""
    return datetime.now(UAE_TZ).replace(tzinfo=None)


def is_live(banner, now=None, store_code=None):
    """Enabled, in this store (if given) and today within its display dates (when set)."""
    now = now or now_uae()
    if not banner or not int(banner.get('status') or 0):
        return False
    if store_code and banner.get('store_code') != store_code:
        return False
    start, end = banner.get('display_from'), banner.get('display_to')
    if start and now < start:
        return False
    if end and now > end:
        return False
    return True


def image_url(banner):
    return banner_images.public_url(banner.get('image'))


def mobile_image_url(banner):
    """The mobile image, falling back to the desktop image."""
    return banner_images.public_url(banner.get('image_mobile') or banner.get('image'))


def offer_path(url_key):
    return f'/special-offers/{url_key}'


def check_link(url):
    """'' when the Banner Link is empty or valid, else the error text. Valid: http(s) URL or '/path'."""
    url = (url or '').strip()
    if not url:
        return ''
    if len(url) > 500:
        return 'Banner Link must be 500 characters or fewer.'
    if url.startswith('/') and not url.startswith('//'):
        return ''
    parts = urlsplit(url)
    if parts.scheme in ('http', 'https') and parts.netloc:
        return ''
    return 'Enter a full http(s):// URL or a path that starts with "/".'


def _bare_host(host):
    host = (host or '').lower().split(':')[0]
    return host[4:] if host.startswith('www.') else host


def link_domain_warning(url, store_host):
    """Warning text when an absolute Banner Link points at another domain than this store's."""
    url = (url or '').strip()
    if not url or url.startswith('/') or not store_host:
        return ''
    host = urlsplit(url).netloc
    if host and _bare_host(host) != _bare_host(store_host):
        return (f'Banner Link goes to {host}, not this store ({store_host}). '
                'Use a path such as /tyres to keep shoppers on the current store.')
    return ''


def public_link(url, store_host=None, local_hosts=()):
    """The Banner Link as rendered: links to this store, or to one of `local_hosts` (e.g. the old
    tyrescart.com / tyrescart.ae), become relative paths, so shoppers stay on the current store.
    A leading /en/ is dropped too: the storefront is English-only and has no /en/ URLs."""
    url = (url or '').strip()
    if not url:
        return ''
    if not url.startswith('/'):
        parts = urlsplit(url)
        hosts = {_bare_host(h) for h in (store_host, *local_hosts) if h}
        if parts.netloc and _bare_host(parts.netloc) in hosts:
            url = (parts.path or '/') + (f'?{parts.query}' if parts.query else '') + (f'#{parts.fragment}' if parts.fragment else '')
    if re.match(r'^/en(?=/|$)', url):
        url = url[3:] or '/'
    return url


# ---------------------------------------------------------------------------
# 3. BannerForm: server-side validation of the admin form
# ---------------------------------------------------------------------------
def _parse_date(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ValueError('Enter a valid date.')


def _flag(value, default):
    if value is None or value == '':
        return default
    return str(value).strip().lower() in ('1', 'true', 'on', 'yes', 'enable', 'enabled')


class BannerForm:
    """Validated values of the New / Edit Banner form.

    form          request.form (needs .get and .getlist), or a dict with lists for display_pages
    existing      the saved banner when editing, else None
    new_image / new_image_mobile   True when a file was uploaded for that field
    url_key_taken(store_code, url_key, exclude_id) -> bool
    store_host    this store's host, for the Banner Link domain warning

    After .validate(): .data (column values + display_pages), .errors {field: message},
    .warnings [text].
    """

    def __init__(self, form, existing=None, new_image=False, new_image_mobile=False,
                 url_key_taken=None, store_host=''):
        self.form = form
        self.existing = existing or {}
        self.new_image = new_image
        self.new_image_mobile = new_image_mobile
        self.url_key_taken = url_key_taken or (lambda *_: False)
        self.store_host = store_host
        self.data, self.errors, self.warnings = {}, {}, []

    def _get(self, key):
        value = self.form.get(key)
        return value.strip() if isinstance(value, str) else value

    def _getlist(self, key):
        if hasattr(self.form, 'getlist'):
            return self.form.getlist(key)
        value = self.form.get(key)
        return value if isinstance(value, (list, tuple)) else ([value] if value else [])

    def validate(self):
        d, err = self.data, self.errors

        d['name'] = self._get('name') or ''
        if not d['name']:
            err['name'] = 'Name is required.'
        elif len(d['name']) > 255:
            err['name'] = 'Name must be 255 characters or fewer.'

        d['store_code'] = (self._get('store_code') or DEFAULT_STORE).lower()
        if d['store_code'] not in STORE_CODES:
            err['store_code'] = 'Unknown store view.'

        raw_key = self._get('url_key') or ''
        d['url_key'] = slugify(raw_key or strip_internal_suffix(d['name']))
        if not d['url_key']:
            err['url_key'] = ('Enter a Page URL (a-z, 0-9 and hyphens): the name has no letters to build one from.'
                              if not raw_key else 'Use letters a-z, numbers and hyphens.')
        elif len(d['url_key']) > 255:
            err['url_key'] = 'Page URL must be 255 characters or fewer.'
        elif 'store_code' not in err and self.url_key_taken(d['store_code'], d['url_key'], self.existing.get('id')):
            err['url_key'] = f'"{d["url_key"]}" is already used by another banner. Choose another Page URL.'

        d['status'] = 1 if _flag(self._get('status'), True) else 0
        try:
            d['type'] = int(self._get('type') or TYPE_IMAGE)
            if d['type'] not in TYPE_LABELS:
                raise ValueError
        except ValueError:
            d['type'], err['type'] = TYPE_IMAGE, 'Choose Image or Advanced.'

        d['title'] = self._get('title') or ''
        if len(d['title']) > 255:
            err['title'] = 'Banner title must be 255 characters or fewer.'

        d['url_banner'] = self._get('url_banner') or ''
        link_error = check_link(d['url_banner'])
        if link_error:
            err['url_banner'] = link_error
        else:
            warning = link_domain_warning(d['url_banner'], self.store_host)
            if warning:
                self.warnings.append(warning)
        d['newtab'] = 1 if _flag(self._get('newtab'), False) else 0

        d['content'] = self.form.get('content') or ''
        if d['type'] == TYPE_ADVANCED and not d['content'].strip():
            err['content'] = 'Content is required for an Advanced banner.'

        d['remove_image'] = _flag(self._get('remove_image'), False)
        d['remove_image_mobile'] = _flag(self._get('remove_image_mobile'), False)
        keeps_image = bool(self.existing.get('image')) and not d['remove_image']
        if d['type'] == TYPE_IMAGE and not self.new_image and not keeps_image:
            err['image'] = 'Upload a desktop image.'

        pages = []
        for code in self._getlist('display_pages'):
            code = (code or '').strip()
            if code not in PAGE_CODES:
                err['display_pages'] = 'Unknown display page.'
            elif code not in pages:
                pages.append(code)
        d['display_pages'] = pages

        try:
            start = _parse_date(self._get('display_from'))
        except ValueError as e:
            start, err['display_from'] = None, str(e)
        try:
            end = _parse_date(self._get('display_to'))
        except ValueError as e:
            end, err['display_to'] = None, str(e)
        if start and end and end < start:
            err['display_to'] = 'Display To must be on or after Display From.'
        # Whole days: from the start of Display From to the end of Display To (UAE time)
        d['display_from'] = datetime.combine(start, time.min) if start else None
        d['display_to'] = datetime.combine(end, time(23, 59, 59)) if end else None

        try:
            d['sort_order'] = int(self._get('sort_order') or 0)
        except ValueError:
            d['sort_order'], err['sort_order'] = 0, 'Sort Order must be a whole number.'

        d['page_content'] = clean_page_html(self.form.get('page_content') or '')

        d['meta_title'] = self._get('meta_title') or ''
        if len(d['meta_title']) > 255:
            err['meta_title'] = 'Meta Title must be 255 characters or fewer.'
        d['meta_description'] = self._get('meta_description') or ''
        if len(d['meta_description']) > 500:
            err['meta_description'] = 'Meta Description must be 500 characters or fewer.'
        return not err


# ---------------------------------------------------------------------------
# 4. Database access (PyMySQL, DictCursor; one connection per call like the rest of the app)
# ---------------------------------------------------------------------------
COLUMNS = ('store_code', 'name', 'url_key', 'status', 'type', 'image', 'image_mobile', 'title', 'url_banner',
           'newtab', 'content', 'display_from', 'display_to', 'sort_order', 'page_content', 'meta_title',
           'meta_description')
SORTABLE = {'id': 'b.id', 'name': 'b.name', 'type': 'b.type', 'status': 'b.status', 'store_code': 'b.store_code',
            'created_at': 'b.created_at', 'updated_at': 'b.updated_at', 'sort_order': 'b.sort_order',
            'url_key': 'b.url_key', 'display_pages': 'display_pages'}


def _connect():
    from db import get_connection
    return get_connection()


def tables_exist():
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES LIKE 'banner_display_page'")
            return bool(cur.fetchone())
    finally:
        conn.close()


def _attach_pages(cur, rows):
    if not rows:
        return rows
    ids = [r['id'] for r in rows]
    cur.execute(f"SELECT banner_id, page_code FROM banner_display_page WHERE banner_id IN ({','.join(['%s'] * len(ids))})", ids)
    pages = {}
    for p in cur.fetchall():
        pages.setdefault(p['banner_id'], []).append(p['page_code'])
    order = list(PAGE_CODES)
    for r in rows:
        r['display_pages'] = sorted(pages.get(r['id'], []), key=order.index)
    return rows


def list_banners(q='', status='', type_='', store='', page_code='', sort='id', direction='desc', page=1, per_page=20):
    """Admin grid: (rows, total). Search on Name and Page URL; filters; paging; sort by any column."""
    where, params = [], []
    if q:
        where.append('(b.name LIKE %s OR b.url_key LIKE %s)')
        params += [f'%{q}%', f'%{q}%']
    if status in ('0', '1'):
        where.append('b.status = %s')
        params.append(int(status))
    if type_ in ('0', '1'):
        where.append('b.type = %s')
        params.append(int(type_))
    if store in STORE_CODES:
        where.append('b.store_code = %s')
        params.append(store)
    if page_code in PAGE_CODES:
        where.append('EXISTS (SELECT 1 FROM banner_display_page p WHERE p.banner_id = b.id AND p.page_code = %s)')
        params.append(page_code)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    order_col = SORTABLE.get(sort, 'b.id')
    order_dir = 'ASC' if str(direction).lower() == 'asc' else 'DESC'
    per_page = per_page if per_page in PER_PAGE_CHOICES else PER_PAGE_CHOICES[0]
    page = max(1, int(page or 1))
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT COUNT(*) AS n FROM banner b {where_sql}', params)
            total = cur.fetchone()['n']
            cur.execute(f"""
                SELECT b.*, (SELECT GROUP_CONCAT(p.page_code ORDER BY p.page_code) FROM banner_display_page p
                             WHERE p.banner_id = b.id) AS display_pages
                FROM banner b {where_sql}
                ORDER BY {order_col} {order_dir}, b.id {order_dir}
                LIMIT %s OFFSET %s""", params + [per_page, (page - 1) * per_page])
            rows = cur.fetchall()
            for r in rows:
                r.pop('display_pages', None)
            return _attach_pages(cur, rows), total
    finally:
        conn.close()


def get_banner(banner_id):
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT * FROM banner WHERE id = %s', (banner_id,))
            row = cur.fetchone()
            return _attach_pages(cur, [row])[0] if row else None
    finally:
        conn.close()


def get_by_url_key(store_code, url_key):
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT * FROM banner WHERE store_code = %s AND url_key = %s', (store_code, url_key))
            row = cur.fetchone()
            return _attach_pages(cur, [row])[0] if row else None
    finally:
        conn.close()


def url_key_taken(store_code, url_key, exclude_id=None):
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT id FROM banner WHERE store_code = %s AND url_key = %s AND id <> %s',
                        (store_code, url_key, exclude_id or 0))
            return bool(cur.fetchone())
    finally:
        conn.close()


def live_banners(store_code, page_code, now=None):
    """Banners to show on a page: enabled, this store, within display dates; sort_order then id."""
    now = now or now_uae()
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT b.* FROM banner b
                JOIN banner_display_page p ON p.banner_id = b.id AND p.page_code = %s
                WHERE b.status = 1 AND b.store_code = %s
                  AND (b.display_from IS NULL OR b.display_from <= %s)
                  AND (b.display_to IS NULL OR b.display_to >= %s)
                ORDER BY b.sort_order ASC, b.id ASC""", (page_code, store_code, now, now))
            return cur.fetchall()
    finally:
        conn.close()


def image_in_use(rel_path, exclude_id=None):
    """True when a banner other than exclude_id uses rel_path as its desktop or mobile image."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT id FROM banner WHERE (image = %s OR image_mobile = %s) AND id <> %s LIMIT 1',
                        (rel_path, rel_path, exclude_id or 0))
            return bool(cur.fetchone())
    finally:
        conn.close()


def save_banner(values, display_pages, banner_id=None, cur=None):
    """Insert (banner_id None) or update one banner and replace its display pages. Returns the id.
    `values` holds any of COLUMNS. Pass `cur` to run inside the caller's transaction."""
    own = cur is None
    conn = _connect() if own else None
    try:
        c = conn.cursor() if own else cur
        cols = [k for k in COLUMNS if k in values]
        if banner_id:
            c.execute(f"UPDATE banner SET {', '.join(f'{k} = %s' for k in cols)} WHERE id = %s",
                      [values[k] for k in cols] + [banner_id])
        else:
            c.execute(f"INSERT INTO banner ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                      [values[k] for k in cols])
            banner_id = c.lastrowid
        c.execute('DELETE FROM banner_display_page WHERE banner_id = %s', (banner_id,))
        for code in display_pages:
            c.execute('INSERT INTO banner_display_page (banner_id, page_code) VALUES (%s, %s)', (banner_id, code))
        if own:
            conn.commit()
        return banner_id
    except Exception:
        if own:
            conn.rollback()
        raise
    finally:
        if own:
            conn.close()


def set_status(ids, status):
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    conn = _connect()
    try:
        with conn.cursor() as cur:
            n = cur.execute(f"UPDATE banner SET status = %s WHERE id IN ({','.join(['%s'] * len(ids))})",
                            [1 if status else 0] + ids)
        conn.commit()
        return n
    finally:
        conn.close()


def delete_banners(ids):
    """Delete banners (their display pages go with them) and any image no other banner uses.
    Returns the number deleted."""
    ids = [int(i) for i in ids]
    if not ids:
        return 0
    marks = ','.join(['%s'] * len(ids))
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT image, image_mobile FROM banner WHERE id IN ({marks})', ids)
            paths = {p for r in cur.fetchall() for p in (r['image'], r['image_mobile']) if p}
            n = cur.execute(f'DELETE FROM banner WHERE id IN ({marks})', ids)
        conn.commit()
    finally:
        conn.close()
    for path in paths:
        banner_images.delete_if_unused(path, lambda p: image_in_use(p))
    return n
