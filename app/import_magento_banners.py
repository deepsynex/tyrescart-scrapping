"""Import the Magento Mageplaza banners into the Offer Banners tables (banner, banner_display_page).

Magento kept up to 5 copies of one offer (base, en homepage, en offers, ar homepage, ar offers),
told apart only by a suffix on the name: "Buy 3 RoadX Tyres, Get 1 Free - en special_offers".
This script:
  * reads mageplaza_bannerslider_banner from the Magento database, or a CSV export of it;
  * takes the store from the "- en" / "- ar" suffix. No suffix = en, and the record is logged for
    review. The storefront is English-only, so "- ar" records are logged and NOT imported;
  * groups the records by (Page URL, store), merges each group into ONE banner row, combines
    their display pages (from the suffix, or a display_pages / page_code column) and removes the
    suffix from the name;
  * keeps image paths exactly as they are and copies the files from Magento's
    pub/media/mageplaza/bannerslider/banner/image/ folder into OFFER_BANNER_IMAGE_ROOT
    (an existing file there is never overwritten);
  * logs Page URL clashes (two different offers with one URL key, or a key already in the banner
    table) and skips them instead of overwriting.

Usage
    python app/import_magento_banners.py --csv banners.csv --media /path/to/magento/pub/media/mageplaza/bannerslider/banner/image --dry-run
    python app/import_magento_banners.py --magento-db mysql://user:pass@host:3306/magento --media ... [--dry-run]

--dry-run prints what would happen and writes nothing (no database rows, no files).
"""
import argparse
import csv
import os
import shutil
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from services import banner_images  # noqa: E402
from services import offer_banners as ob  # noqa: E402

MAGENTO_TABLE = 'mageplaza_bannerslider_banner'
# Columns copied straight across (Magento name -> banner column) when they exist in the source.
FIELD_MAP = {
    'status': 'status', 'type': 'type', 'image': 'image', 'image_mobile': 'image_mobile', 'title': 'title',
    'url_banner': 'url_banner', 'newtab': 'newtab', 'content': 'content', 'sort_order': 'sort_order',
    'position': 'sort_order', 'page_content': 'page_content', 'meta_title': 'meta_title',
    'meta_description': 'meta_description', 'display_from': 'display_from', 'from_date': 'display_from',
    'display_to': 'display_to', 'to_date': 'display_to',
}
INT_FIELDS = {'status', 'type', 'newtab', 'sort_order'}


# ---------------------------------------------------------------------------
# Reading the source
# ---------------------------------------------------------------------------
def read_csv(path):
    with open(path, newline='', encoding='utf-8-sig') as fh:
        return list(csv.DictReader(fh))


def read_magento_db(dsn):
    """dsn: mysql://user:password@host:port/database"""
    import pymysql
    parts = urlsplit(dsn)
    conn = pymysql.connect(host=parts.hostname, port=parts.port or 3306, user=unquote(parts.username or ''),
                           password=unquote(parts.password or ''), database=parts.path.lstrip('/'),
                           charset='utf8mb4', cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT * FROM {MAGENTO_TABLE} ORDER BY banner_id')
            return cur.fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Planning (no side effects; covered by tests/test_offer_banners.py)
# ---------------------------------------------------------------------------
def _clean(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _record_pages(rec):
    pages = []
    raw = _clean(rec.get('display_pages')) or _clean(rec.get('page_code')) or ''
    for code in str(raw).replace(';', ',').split(','):
        code = code.strip()
        if code in ob.PAGE_CODES:
            pages.append(code)
    page = ob.suffix_page(rec.get('name'))
    if page:
        pages.append(page)
    return pages


def plan_import(records, existing_keys=()):
    """Group and merge Magento records.

    records        dicts with at least name; url_key, image ... when present
    existing_keys  {(store_code, url_key)} already in the banner table

    Returns (banners, log): banners = [{'values': {...}, 'display_pages': [...], 'source_ids': [...]}],
    log = [text] of everything that needs a person to look at it.
    """
    log, groups, order = [], {}, []
    for rec in records:
        rid = rec.get('banner_id') or rec.get('id') or '?'
        name = _clean(rec.get('name')) or ''
        store = ob.suffix_store(name)
        if store is None:
            store = ob.DEFAULT_STORE
            log.append(f'Record {rid} "{name}": no "- en"/"- ar" suffix, imported as en. Please review.')
        if store not in ob.STORE_CODES:
            log.append(f'Record {rid} "{name}": {store} store view, not imported (the storefront is English-only).')
            continue
        base_name = ob.strip_internal_suffix(name)
        url_key = ob.slugify(_clean(rec.get('url_key')) or base_name)
        if not url_key:
            log.append(f'Record {rid} "{name}": no Page URL could be made, skipped.')
            continue
        key = (store, url_key)
        if key not in groups:
            groups[key] = {'base_name': base_name, 'records': [], 'ids': []}
            order.append(key)
        group = groups[key]
        if base_name.lower() != group['base_name'].lower():
            log.append(f'Page URL clash: record {rid} "{base_name}" and "{group["base_name"]}" both use '
                       f'"{url_key}" ({store}). Record {rid} was not imported; give it its own URL key.')
            continue
        group['records'].append(rec)
        group['ids'].append(rid)

    banners = []
    for key in order:
        store, url_key = key
        group = groups[key]
        if key in existing_keys:
            log.append(f'Page URL clash: "{url_key}" ({store}) already exists in the banner table. '
                       f'Records {", ".join(map(str, group["ids"]))} were not imported.')
            continue
        values = {'store_code': store, 'name': group['base_name'], 'url_key': url_key}
        pages = []
        for rec in group['records']:
            for src, col in FIELD_MAP.items():
                value = _clean(rec.get(src))
                if value is None or col in values:
                    continue
                if col in INT_FIELDS:
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        continue
                values[col] = value
            for code in _record_pages(rec):
                if code not in pages:
                    pages.append(code)
            # enabled when any copy was enabled; the lowest sort order wins
            if str(_clean(rec.get('status')) or '0') in ('1', 'True', 'true'):
                values['status'] = 1
            for src in ('sort_order', 'position'):
                try:
                    values['sort_order'] = min(values.get('sort_order', 10 ** 9), int(rec.get(src)))
                except (TypeError, ValueError):
                    pass
        values.setdefault('status', 0)
        values.setdefault('type', ob.TYPE_IMAGE)
        if values.get('sort_order') == 10 ** 9:
            values['sort_order'] = 0
        if values.get('title'):
            values['title'] = ob.strip_internal_suffix(values['title'])
        if values.get('page_content'):
            values['page_content'] = ob.clean_page_html(values['page_content'])
        if values.get('type') == ob.TYPE_IMAGE and not values.get('image'):
            log.append(f'"{url_key}": Image banner without an image (records {group["ids"]}). Imported; add one in admin.')
        if len(group['records']) > 1:
            log.append(f'"{url_key}" ({store}): merged records {", ".join(map(str, group["ids"]))} into one banner.')
        banners.append({'values': values, 'display_pages': [c for c in ob.PAGE_CODES if c in pages],
                        'source_ids': group['ids']})
    return banners, log


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------
def copy_images(banners, media_dir, dry_run):
    log = []
    for b in banners:
        for col in ('image', 'image_mobile'):
            rel = b['values'].get(col)
            if not rel:
                continue
            src = os.path.join(media_dir, *rel.strip('/').split('/')) if media_dir else None
            dst = banner_images.absolute_path(rel)
            if not dst:
                log.append(f'{rel}: path leaves the image folder, not copied.')
            elif os.path.exists(dst):
                log.append(f'{rel}: already in the image folder, kept as it is.')
            elif not src or not os.path.isfile(src):
                log.append(f'{rel}: not found in the Magento media folder, not copied.')
            elif dry_run:
                log.append(f'{rel}: would be copied.')
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                log.append(f'{rel}: copied.')
    return log


def existing_keys():
    from db import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT store_code, url_key FROM banner')
            return {(r['store_code'], r['url_key']) for r in cur.fetchall()}
    finally:
        conn.close()


def write_banners(banners):
    from db import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            for b in banners:
                b['id'] = ob.save_banner(b['values'], b['display_pages'], cur=cur)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    src = ap.add_argument_group('source (one of)')
    src.add_argument('--csv', help='CSV export of mageplaza_bannerslider_banner')
    src.add_argument('--magento-db', help='mysql://user:password@host:port/database of the Magento store')
    ap.add_argument('--media', help="Magento's pub/media/mageplaza/bannerslider/banner/image/ folder")
    ap.add_argument('--dry-run', action='store_true', help='print what would happen, write nothing')
    args = ap.parse_args(argv)
    if bool(args.csv) == bool(args.magento_db):
        ap.error('give exactly one of --csv or --magento-db')

    records = read_csv(args.csv) if args.csv else read_magento_db(args.magento_db)
    print(f'{len(records)} Magento record(s) read.')
    try:
        taken = existing_keys()
    except Exception as e:
        if not args.dry_run:
            raise
        print(f'(banner table not readable: {e}; Page URL clashes with existing rows are not checked)')
        taken = set()
    banners, log = plan_import(records, taken)
    log += copy_images(banners, args.media, args.dry_run)

    print(f'\n{len(banners)} banner(s) {"would be" if args.dry_run else "will be"} created:')
    for b in banners:
        v = b['values']
        print(f'  {ob.offer_path(v["url_key"])}  "{v["name"]}"  pages={",".join(b["display_pages"]) or "-"}  '
              f'image={v.get("image") or "-"}  from records {",".join(map(str, b["source_ids"]))}')
    if log:
        print('\nFor review:')
        for line in log:
            print('  - ' + line)
    if args.dry_run:
        print('\nDry run: nothing was written.')
        return 0
    write_banners(banners)
    print(f'\nDone: {len(banners)} banner(s) created.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
