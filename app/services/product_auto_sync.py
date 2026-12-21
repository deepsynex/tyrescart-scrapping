"""
app/services/product_auto_sync.py - Runs Product Sync on its own, on a timer, and on demand.

Same steps as the manual Product Sync page (static/visionadmin/product_sync.js), done on the
server with the choices saved in Klever Settings > Auto Product Sync:
  1. fetch every page of each chosen parts category from Tyrescart
  2. compare with the local catalog
  3. import new products and update changed ones (only the chosen fields), via
     product_sync.import_rows, which re-fetches each SKU from Tyrescart before writing
  4. disable (status 'inactive') products Tyrescart no longer lists, via product_sync.disable_products,
     which re-checks every SKU on Tyrescart first; nothing is deleted, so a product that comes back
     on Tyrescart is enabled again by step 3 when the Enable Product field is ticked

Safety:
  - One run at a time across processes (MySQL GET_LOCK), so runs never overlap.
  - Disabling is skipped for a category when its fetch was incomplete or empty, or when more
    products would be disabled than the configured limit; the run then reports a warning and
    the admin reviews them in the manual Product Sync.
  - Products in Trash locally are never restored by an automatic run.

Every run is recorded in product_sync_runs (trigger, status, counts, warnings, failures) and
writes a CSV log with one row per product (logs/product_sync/Product_Sync_<UAE time>.csv):
Sku, Item Code, Product Name, Category, old/new Price, Stock and Enabled, Status
(New / Updated / Disabled / Skipped / Failed) and a Message saying why.
The scheduler is a daemon thread started with the app (start_scheduler); it checks every 30s
whether a run is due. Set PRODUCT_AUTO_SYNC_SCHEDULER=0 to keep it from starting.

Schedules: 'interval' runs every N minutes (counted from the last run's start); 'daily' runs
at fixed times of day in UAE time (e.g. 13:00), with a catch-up of up to CATCH_UP_HOURS
when the server was down at that moment.
"""

import csv
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from db import get_connection
from models.setting import Setting
from services import product_sync as ps

logger = logging.getLogger(__name__)

SETTINGS_KEY = 'product_auto_sync'
LOCK_NAME = 'tyresvision_product_auto_sync'
MIN_INTERVAL = 5
MAX_INTERVAL = 24 * 60
CHECK_EVERY = 30
IMPORT_CHUNK = 100
DELETE_CHUNK = 100  # products disabled per batch (Tyrescart re-check)
COMPARE_CHUNK = 2000
MAX_LISTED_FAILURES = 50
# The UAE has no daylight saving, so a fixed +04:00 is exact (and needs no tz database).
UAE_TZ = timezone(timedelta(hours=4), 'UAE')
CATCH_UP_HOURS = 3
MAX_DAILY_TIMES = 12
SYNC_NAME = 'Tyrescart Product Sync'
LOG_DIR = os.path.join(ps.PROJECT_ROOT, 'logs', 'product_sync')
LOG_KEEP_DAYS = 30
LOG_KEEP_FILES = 500
_LOG_NAME_RE = re.compile(r'^Product_Sync_[0-9_-]+\.csv$')
LOG_COLUMNS = ['Sku', 'Item Code', 'Product Name', 'Category', 'Old Price', 'New Price', 'Old Stock',
               'New Stock', 'Old Enabled', 'New Enabled', 'Status', 'Message']
SUCCESS_STATUSES = ('New', 'Updated', 'Disabled', 'Deleted')
FIELD_LABELS = dict(ps.COMPARE_FIELDS)
RUN_STATUSES = ('running', 'success', 'partial', 'failed', 'interrupted')
_TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')


def _default_settings():
    return {
        'enabled': False,
        'schedule': 'interval',
        'interval_minutes': MIN_INTERVAL,
        'daily_times': ['13:00'],
        'categories': [k for k, _, _ in ps.SYNC_CATEGORIES],
        'add_new': True,
        'update_changed': True,
        'delete_missing': True,
        'delete_limit': 50,
        'fields': [f['key'] for f in ps.field_labels() if f['default_on']],
    }


def clean_settings(data):
    """Validated settings from an admin form; raises ValueError with a readable message."""
    base = _default_settings()
    data = data or {}
    out = dict(base)
    out['enabled'] = bool(data.get('enabled', base['enabled']))
    out['add_new'] = bool(data.get('add_new', base['add_new']))
    out['update_changed'] = bool(data.get('update_changed', base['update_changed']))
    out['delete_missing'] = bool(data.get('delete_missing', base['delete_missing']))
    try:
        out['interval_minutes'] = int(data.get('interval_minutes', base['interval_minutes']))
    except (TypeError, ValueError):
        raise ValueError('Run every: enter a number of minutes.')
    if not MIN_INTERVAL <= out['interval_minutes'] <= MAX_INTERVAL:
        raise ValueError(f'Run every: choose between {MIN_INTERVAL} and {MAX_INTERVAL} minutes.')
    out['schedule'] = 'daily' if data.get('schedule') == 'daily' else 'interval'
    times = []
    for raw in data.get('daily_times', base['daily_times']) or []:
        m = _TIME_RE.match(str(raw).strip())
        if not m:
            raise ValueError(f'Every day at: "{raw}" is not a time like 13:00.')
        t = f'{int(m.group(1)):02d}:{m.group(2)}'
        if t not in times:
            times.append(t)
    out['daily_times'] = sorted(times)[:MAX_DAILY_TIMES]
    if out['schedule'] == 'daily' and not out['daily_times']:
        raise ValueError('Every day at: add at least one time.')
    try:
        out['delete_limit'] = int(data.get('delete_limit', base['delete_limit']))
    except (TypeError, ValueError):
        raise ValueError('Delete limit: enter a whole number.')
    if not 0 <= out['delete_limit'] <= 100000:
        raise ValueError('Delete limit: choose between 0 and 100,000.')
    known_cats = [k for k, _, _ in ps.SYNC_CATEGORIES]
    cats = data.get('categories', base['categories'])
    out['categories'] = [k for k in known_cats if k in (cats or [])]
    if not out['categories']:
        raise ValueError('Choose at least one category to sync.')
    fields = data.get('fields', base['fields'])
    out['fields'] = [k for k in ps.COMPARE_KEYS if k in (fields or [])]
    if out['update_changed'] and not out['fields']:
        raise ValueError('Choose at least one field to update, or turn off "Update changed products".')
    if not (out['add_new'] or out['update_changed'] or out['delete_missing']):
        raise ValueError('Turn on at least one of add, update or delete.')
    return out


def get_settings():
    saved = Setting.get(SETTINGS_KEY, None)
    if not isinstance(saved, dict):
        return _default_settings()
    try:
        return clean_settings({**_default_settings(), **saved})
    except ValueError:
        return _default_settings()


def save_settings(data):
    clean = clean_settings(data)
    Setting.set(SETTINGS_KEY, clean, group='product_sync')
    return clean


# ---------------------------------------------------------------------------
# Run history
# ---------------------------------------------------------------------------

_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `product_sync_runs` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `trigger_type` VARCHAR(10) NOT NULL,
  `status` VARCHAR(12) NOT NULL,
  `dry_run` TINYINT(1) NOT NULL DEFAULT 0,
  `user_id` INT NULL,
  `started_at` DATETIME NOT NULL,
  `finished_at` DATETIME NULL,
  `fetched` INT NOT NULL DEFAULT 0,
  `created` INT NOT NULL DEFAULT 0,
  `updated` INT NOT NULL DEFAULT 0,
  `deleted` INT NOT NULL DEFAULT 0,
  `skipped` INT NOT NULL DEFAULT 0,
  `failed` INT NOT NULL DEFAULT 0,
  `message` VARCHAR(500) NULL,
  `details` LONGTEXT NULL,
  `total_records` INT NOT NULL DEFAULT 0,
  `success_records` INT NOT NULL DEFAULT 0,
  `failed_records` INT NOT NULL DEFAULT 0,
  `log_file` VARCHAR(255) NULL,
  KEY `idx_product_sync_runs_started` (`started_at`),
  KEY `idx_product_sync_runs_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
_table_ready = False


def ensure_table():
    global _table_ready
    if _table_ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(_TABLE_SQL)
            # Tables created before the CSV log existed get its columns added.
            cur.execute("""SELECT COLUMN_NAME AS c FROM information_schema.COLUMNS
                           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'product_sync_runs'""")
            have = {r['c'] for r in cur.fetchall()}
            for col, ddl in (('total_records', 'INT NOT NULL DEFAULT 0'), ('success_records', 'INT NOT NULL DEFAULT 0'),
                             ('failed_records', 'INT NOT NULL DEFAULT 0'), ('log_file', 'VARCHAR(255) NULL')):
                if col not in have:
                    cur.execute(f'ALTER TABLE product_sync_runs ADD COLUMN `{col}` {ddl}')
        conn.commit()
        _table_ready = True
    finally:
        conn.close()


def _exec(sql, params=None, fetch=None):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params or [])
            out = cur.fetchone() if fetch == 'one' else cur.fetchall() if fetch == 'all' else cur.lastrowid
        conn.commit()
        return out
    finally:
        conn.close()


_RUN_COLUMNS = """*, TIMESTAMPDIFF(SECOND, started_at, NOW()) AS started_ago_s,
                   TIMESTAMPDIFF(SECOND, started_at, COALESCE(finished_at, NOW())) AS duration_s"""


def _uae(dt):
    return dt.strftime('%b %d, %Y %I:%M:%S %p')


def _row_out(r, now=None):
    """A run row for the admin page. Times are shown in UAE time, worked out from how long ago
    the run started, so they're right whatever time zone the database server uses."""
    if not r:
        return None
    now = now or datetime.now(UAE_TZ)
    out = dict(r)
    started = now - timedelta(seconds=int(r.get('started_ago_s') or 0))
    out['started_at'] = _uae(started)
    out['finished_at'] = _uae(started + timedelta(seconds=int(r.get('duration_s') or 0))) if r.get('finished_at') else None
    try:
        out['details'] = json.loads(r.get('details') or '{}')
    except ValueError:
        out['details'] = {}
    out['dry_run'] = bool(r.get('dry_run'))
    out['method'] = 'Dry run' if out['dry_run'] else ('Auto' if r.get('trigger_type') == 'auto' else 'Manual')
    out['name'] = SYNC_NAME
    out['has_log'] = bool(r.get('log_file')) and os.path.isfile(os.path.join(LOG_DIR, r['log_file']))
    return out


def recent_runs(limit=20):
    ensure_table()
    rows = _exec(f"SELECT {_RUN_COLUMNS} FROM product_sync_runs ORDER BY id DESC LIMIT %s", [int(limit)], fetch='all') or []
    now = datetime.now(UAE_TZ)
    return [_row_out(r, now) for r in rows]


def _day_start(value, days_after=0):
    """'YYYY-MM-DD' (a UAE date) -> that midnight in UAE time, or None."""
    try:
        d = datetime.strptime(str(value), '%Y-%m-%d')
    except (TypeError, ValueError):
        return None
    return datetime(d.year, d.month, d.day, tzinfo=UAE_TZ) + timedelta(days=days_after)


def list_runs(filters=None, page=1, per_page=20, sort='desc'):
    """Run log for the admin table. filters: id_from, id_to, date_from, date_to (UAE dates),
    status, method ('auto' | 'manual' | 'dry')."""
    ensure_table()
    f = filters or {}
    where, params = [], []
    for key, op in (('id_from', '>='), ('id_to', '<=')):
        if str(f.get(key) or '').strip().isdigit():
            where.append(f'id {op} %s')
            params.append(int(f[key]))
    # Dates are compared as "seconds before now", so the database's own time zone doesn't matter.
    now = datetime.now(UAE_TZ)
    start, end = _day_start(f.get('date_from')), _day_start(f.get('date_to'), days_after=1)
    if start:
        where.append('started_at >= NOW() - INTERVAL %s SECOND')
        params.append(int((now - start).total_seconds()))
    if end:
        where.append('started_at < NOW() - INTERVAL %s SECOND')
        params.append(int((now - end).total_seconds()))
    if f.get('status') in RUN_STATUSES:
        where.append('status = %s')
        params.append(f['status'])
    method = f.get('method')
    if method == 'dry':
        where.append('dry_run = 1')
    elif method in ('auto', 'manual'):
        where.append('dry_run = 0 AND trigger_type = %s')
        params.append(method)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    per_page = max(1, min(int(per_page or 20), 200))
    total = (_exec(f'SELECT COUNT(*) AS n FROM product_sync_runs {where_sql}', params, fetch='one') or {}).get('n', 0)
    pages = max(1, -(-total // per_page))
    page = max(1, min(int(page or 1), pages))
    order = 'ASC' if sort == 'asc' else 'DESC'
    rows = _exec(f'SELECT {_RUN_COLUMNS} FROM product_sync_runs {where_sql} ORDER BY id {order} LIMIT %s OFFSET %s',
                 params + [per_page, (page - 1) * per_page], fetch='all') or []
    return {'runs': [_row_out(r, now) for r in rows], 'total': total, 'page': page, 'pages': pages, 'per_page': per_page}


def log_path(run_id):
    """Full path of a run's CSV log, or None."""
    ensure_table()
    r = _exec('SELECT log_file FROM product_sync_runs WHERE id = %s', [int(run_id)], fetch='one')
    name = (r or {}).get('log_file') or ''
    if not _LOG_NAME_RE.match(name):
        return None
    path = os.path.join(LOG_DIR, name)
    return path if os.path.isfile(path) else None


def _prune_logs():
    """Keep LOG_KEEP_DAYS of logs, and at most LOG_KEEP_FILES files."""
    try:
        files = sorted((os.path.join(LOG_DIR, n) for n in os.listdir(LOG_DIR) if _LOG_NAME_RE.match(n)),
                       key=os.path.getmtime, reverse=True)
    except OSError:
        return
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    for i, path in enumerate(files):
        if i >= LOG_KEEP_FILES or os.path.getmtime(path) < cutoff:
            try:
                os.remove(path)
            except OSError:
                pass


def seconds_since_last_start():
    ensure_table()
    r = _exec("SELECT TIMESTAMPDIFF(SECOND, MAX(started_at), NOW()) AS s FROM product_sync_runs WHERE dry_run = 0",
              fetch='one')
    return None if not r or r['s'] is None else int(r['s'])


def is_running():
    r = _exec("SELECT IS_USED_LOCK(%s) AS holder", [LOCK_NAME], fetch='one')
    return bool(r and r['holder'])


def _daily_slots(now, times):
    """Scheduled datetimes (UAE) from yesterday to tomorrow for the given HH:MM times."""
    slots = []
    for day in (-1, 0, 1):
        base = (now + timedelta(days=day)).date()
        for t in times:
            h, m = (int(x) for x in t.split(':'))
            slots.append(datetime(base.year, base.month, base.day, h, m, tzinfo=UAE_TZ))
    return sorted(slots)


def due_and_next(settings, since=None, now=None):
    """(is a run due now, seconds until the next scheduled run). `since` = seconds since the
    last real run started (None if never)."""
    if settings['schedule'] != 'daily':
        wait = 0 if since is None else max(0, settings['interval_minutes'] * 60 - since)
        return wait <= 5, wait
    now = now or datetime.now(UAE_TZ)
    last_start = None if since is None else now - timedelta(seconds=since)
    slots = _daily_slots(now, settings['daily_times'])
    past = [t for t in slots if t <= now]
    latest = past[-1] if past else None
    due = (latest is not None and now - latest <= timedelta(hours=CATCH_UP_HOURS)
           and (last_start is None or last_start < latest))
    upcoming = [t for t in slots if t > now]
    return due, (0 if due else int((upcoming[0] - now).total_seconds()))


def status():
    settings = get_settings()
    runs = recent_runs()
    running = is_running()
    since = seconds_since_last_start()
    next_in = None
    if settings['enabled'] and not running:
        next_in = due_and_next(settings, since)[1]
    return {'settings': settings, 'running': running, 'next_run_in_s': next_in, 'runs': runs,
            'current': runs[0] if running and runs and runs[0]['status'] == 'running' else None}


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------

class _Run:
    """Counts, warnings and progress for one run, written to its product_sync_runs row."""

    def __init__(self, trigger, user_id, dry_run):
        self.trigger, self.user_id, self.dry_run = trigger, user_id, dry_run
        self.counts = dict(fetched=0, created=0, updated=0, deleted=0, skipped=0, failed=0)
        self.details = {'categories': {}, 'warnings': [], 'failures': []}
        self.log = []
        self.started = datetime.now(UAE_TZ)
        self.id = _exec("""INSERT INTO product_sync_runs (trigger_type, status, dry_run, user_id, started_at, message)
                           VALUES (%s, 'running', %s, %s, NOW(), 'Starting')""",
                        [trigger, int(dry_run), user_id])

    def progress(self, message):
        _exec("UPDATE product_sync_runs SET message = %s, fetched = %s, created = %s, updated = %s, deleted = %s, "
              "skipped = %s, failed = %s WHERE id = %s",
              [message[:500], *[self.counts[k] for k in ('fetched', 'created', 'updated', 'deleted', 'skipped', 'failed')],
               self.id])

    def warn(self, text):
        logger.warning('Auto product sync: %s', text)
        self.details['warnings'].append(text)

    def fail(self, sku, error):
        self.counts['failed'] += 1
        if len(self.details['failures']) < MAX_LISTED_FAILURES:
            self.details['failures'].append({'sku': sku, 'error': str(error)[:300]})

    def add(self, sku, item_code, name, category, old, new, status, message):
        """One CSV row. old / new: (price, stock, enabled) tuples, or None for "N/A"."""
        o, n = old or ('N/A',) * 3, new or ('N/A',) * 3
        self.log.append([sku, item_code or '', name or '', category, o[0], n[0], o[1], n[1], o[2], n[2], status, message])

    def write_log(self):
        """Write the CSV; returns its file name, or None when it couldn't be written."""
        name = f"Product_Sync_{self.started.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            if os.path.exists(os.path.join(LOG_DIR, name)):
                name = name.replace('.csv', f'_{self.id}.csv')
            with open(os.path.join(LOG_DIR, name), 'w', encoding='utf-8-sig', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(LOG_COLUMNS)
                w.writerows(self.log)
        except OSError as e:
            logger.warning('Product sync log could not be written: %s', e)
            return None
        _prune_logs()
        return name

    def finish(self, status, message):
        log_file = self.write_log()
        success = sum(1 for row in self.log if row[10] in SUCCESS_STATUSES)
        failed = sum(1 for row in self.log if row[10] == 'Failed')
        _exec("""UPDATE product_sync_runs SET status = %s, finished_at = NOW(), message = %s, details = %s,
                 fetched = %s, created = %s, updated = %s, deleted = %s, skipped = %s, failed = %s,
                 total_records = %s, success_records = %s, failed_records = %s, log_file = %s WHERE id = %s""",
              [status, message[:500], json.dumps(self.details, default=str),
               *[self.counts[k] for k in ('fetched', 'created', 'updated', 'deleted', 'skipped', 'failed')],
               len(self.log), success, failed, log_file, self.id])


def _fetch_all(key, run):
    items, page, total, pages = [], 1, 0, 1
    label = ps.category_label(key)
    while True:
        run.progress(f'{label}: fetching page {page} of {pages}')
        data = ps.fetch_page(page, category=key)
        items += data['items']
        total = data['total_count']
        pages = int((data.get('page_info') or {}).get('total_pages') or 1)
        if page >= pages:
            return items, total
        page += 1


def _price(v):
    if v in (None, ''):
        return ''
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(v)) if v == int(v) else f'{v:.2f}'


def _stock(v):
    return {'in_stock': 'In stock', 'out_of_stock': 'Out of stock'}.get(v, v or '')


def _enabled(v):
    return {'active': 'Yes', 'inactive': 'No'}.get(v, v or '')


def _values(rec):
    return (_price(rec.get('price')), _stock(rec.get('stock_status')), _enabled(rec.get('status')))


def _old_values(rec, changes):
    """Local values before the sync: the old side of a change, else the same as Tyrescart's."""
    def pick(field, fmt):
        return fmt(changes[field][0]) if field in changes else fmt(rec.get(field))
    return (pick('price', _price), pick('stock_status', _stock), pick('status', _enabled))


def _labels(fields):
    return ', '.join(FIELD_LABELS.get(f, f) for f in fields)


def _sync_category(key, settings, run):
    label = ps.category_label(key)
    cat = {'fetched': 0, 'new': 0, 'changed': 0, 'missing': 0, 'created': 0, 'updated': 0, 'deleted': 0}
    run.details['categories'][label] = cat

    items, total = _fetch_all(key, run)
    cat['fetched'] = len(items)
    run.counts['fetched'] += len(items)
    complete = total > 0 and len(items) == total
    by_sku = {it['sku']: it for it in items}

    new, update = [], []
    for i in range(0, len(items), COMPARE_CHUNK):
        part = ps.compare(items[i:i + COMPARE_CHUNK])
        new += part['new']
        update += part['update']
    new_skus = {n['sku'] for n in new}
    updates = {u['sku']: u for u in update}

    def log(sku, status, message, old=None, new_vals=None):
        rec = by_sku.get(sku) or {}
        run.add(sku, rec.get('item_code'), rec.get('name') or rec.get('display_name'), label,
                old, new_vals if new_vals is not None else _values(rec), status, message)

    # Decide per product what to send, and log the ones that won't be sent.
    rows, sent_fields = [], {}
    chosen = set(settings['fields'])
    for sku, rec in by_sku.items():
        if sku in new_skus:
            if settings['add_new']:
                rows.append({'sku': sku})
            else:
                log(sku, 'Skipped', 'New on Tyrescart; adding new products is turned off')
            continue
        u = updates.get(sku)
        if not u:
            log(sku, 'Skipped', 'Same as Tyrescart', old=_values(rec))
            continue
        old = _old_values(rec, u['changes'])
        if u.get('in_trash'):
            run.counts['skipped'] += 1  # trashed here on purpose: an automatic run never restores it
            log(sku, 'Skipped', 'In Trash here; automatic sync does not restore it', old=old)
            continue
        if not settings['update_changed']:
            log(sku, 'Skipped', f"Changed on Tyrescart ({_labels(u['changes'])}); updating is turned off", old=old)
            continue
        fields = [f for f in u['changes'] if f in chosen]
        if not fields:
            log(sku, 'Skipped', f"Only fields that aren't ticked differ ({_labels(u['changes'])})", old=old)
            continue
        rows.append({'sku': sku, 'fields': fields})
        sent_fields[sku] = (fields, old)
    cat['new'] = sum(1 for r in rows if r.get('fields') is None)
    cat['changed'] = len(rows) - cat['new']

    for i in range(0, len(rows), IMPORT_CHUNK):
        chunk = rows[i:i + IMPORT_CHUNK]
        run.progress(f'{label}: saving products {i + 1}-{i + len(chunk)} of {len(rows)}')
        if run.dry_run:
            outcomes = {r['sku']: ('created' if r.get('fields') is None else 'updated') for r in chunk}
            errors = {}
        else:
            try:
                res = ps.import_rows(chunk, user_id=run.user_id)
            except ps.SyncError as e:
                res = {'created': 0, 'updated': 0, 'skipped': 0, 'outcomes': {},
                       'failed': [{'sku': r['sku'], 'error': str(e)} for r in chunk]}
            outcomes = res.get('outcomes') or {}
            errors = {f.get('sku'): f.get('error') for f in res['failed']}
            run.counts['skipped'] += res['skipped']
            for f in res['failed']:
                run.fail(f.get('sku'), f.get('error'))
        prefix = 'Dry run: would be ' if run.dry_run else ''
        for r in chunk:
            sku = r['sku']
            outcome = 'failed' if sku in errors else outcomes.get(sku, 'skipped')
            fields, old = sent_fields.get(sku, (None, None))
            if outcome == 'created':
                cat['created'] += 1
                run.counts['created'] += 1
                log(sku, 'New', prefix + 'added' if run.dry_run else 'Added from Tyrescart')
            elif outcome == 'updated':
                cat['updated'] += 1
                run.counts['updated'] += 1
                log(sku, 'Updated', (prefix + 'updated: ' if run.dry_run else '') + f'{_labels(fields)} changed', old=old)
            elif outcome == 'failed':
                log(sku, 'Failed', errors.get(sku) or 'Could not be saved', old=old)
            else:
                log(sku, 'Skipped', 'Already up to date', old=old)

    if not settings['delete_missing']:
        return
    if not complete:
        if total == 0:
            run.warn(f'{label}: Tyrescart returned no products, so nothing was disabled.')
        else:
            run.warn(f'{label}: only {len(items)} of {total} products came back from Tyrescart, so nothing was disabled.')
        return
    # Products already disabled here have nothing left to do; only the enabled ones are disabled.
    missing = [m for m in ps.find_missing(key, [it['sku'] for it in items])['items'] if m.get('status') == 'active']
    cat['missing'] = len(missing)
    if not missing:
        return

    def log_missing(m, status, message):
        old = (_price(m.get('price')), _stock(m.get('stock_status')), _enabled(m.get('status')))
        run.add(m['sku'], '', m.get('name'), label, old, None, status, message)

    if len(missing) > settings['delete_limit']:
        run.warn(f'{label}: {len(missing)} products are no longer on Tyrescart. That is more than the limit '
                 f'of {settings["delete_limit"]}, so none were disabled. Review them in Catalog > Products > Product Sync.')
        for m in missing:
            log_missing(m, 'Skipped', f"No longer on Tyrescart; not disabled (more than the limit of {settings['delete_limit']})")
        return
    for i in range(0, len(missing), DELETE_CHUNK):
        chunk = missing[i:i + DELETE_CHUNK]
        run.progress(f'{label}: disabling products {i + 1}-{i + len(chunk)} of {len(missing)}')
        if run.dry_run:
            cat['deleted'] += len(chunk)
            run.counts['deleted'] += len(chunk)
            for m in chunk:
                log_missing(m, 'Disabled', 'Dry run: would be disabled (no longer on Tyrescart)')
            continue
        # Disabled, never deleted: the product and its order history stay (counted in the 'deleted' column).
        res = ps.disable_products([m['id'] for m in chunk], user_id=run.user_id)
        disabled, on_tc = set(res['disabled']), set(res['kept_on_tyrescart'])
        cat['deleted'] += len(disabled)
        run.counts['deleted'] += len(disabled)
        run.counts['skipped'] += len(on_tc)
        for m in chunk:
            if m['sku'] in disabled:
                log_missing(m, 'Disabled', 'No longer on Tyrescart; disabled (not deleted)')
            elif m['sku'] in on_tc:
                log_missing(m, 'Skipped', 'Listed on Tyrescart again; kept')
            else:
                log_missing(m, 'Skipped', 'Already disabled or not found here any more')


def run_sync(trigger='auto', user_id=None, dry_run=False):
    """One full sync with the saved settings. Returns the run id, or None when another run holds the lock."""
    ensure_table()
    lock_conn = get_connection()
    try:
        with lock_conn.cursor() as cur:
            cur.execute('SELECT GET_LOCK(%s, 0) AS got', [LOCK_NAME])
            if not (cur.fetchone() or {}).get('got'):
                return None
        # Holding the lock, any row still marked running belongs to a run that was cut off.
        _exec("""UPDATE product_sync_runs SET status = 'interrupted', finished_at = NOW(),
                 message = 'Stopped before it finished (the server restarted).' WHERE status = 'running'""")
        settings = get_settings()
        run = _Run(trigger, user_id, dry_run)
        try:
            for key in settings['categories']:
                _sync_category(key, settings, run)
        except ps.SyncError as e:
            run.finish('failed', str(e))
            return run.id
        except Exception as e:
            logger.exception('Auto product sync failed')
            run.finish('failed', f'Sync stopped: {e}')
            return run.id
        c = run.counts
        summary = (f"{'Dry run: would add' if dry_run else 'Added'} {c['created']}, updated {c['updated']}, "
                   f"disabled {c['deleted']} of {c['fetched']} products fetched.")
        status = 'partial' if (c['failed'] or run.details['warnings']) else 'success'
        run.finish(status, summary)
        return run.id
    finally:
        try:
            with lock_conn.cursor() as cur:
                cur.execute('SELECT RELEASE_LOCK(%s)', [LOCK_NAME])
        except Exception:
            pass
        lock_conn.close()


def start_background_run(user_id=None, dry_run=False):
    """Run now, from the admin page. False when a run is already going."""
    if is_running():
        return False
    threading.Thread(target=_safe_run, args=('manual', user_id, dry_run), name='product-sync-manual', daemon=True).start()
    return True


def _safe_run(trigger, user_id=None, dry_run=False):
    try:
        run_sync(trigger, user_id=user_id, dry_run=dry_run)
    except Exception:
        logger.exception('Product sync run (%s) crashed', trigger)


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

_scheduler_started = False
_scheduler_guard = threading.Lock()


def start_scheduler():
    global _scheduler_started
    if os.getenv('PRODUCT_AUTO_SYNC_SCHEDULER', '1') == '0':
        return
    with _scheduler_guard:
        if _scheduler_started:
            return
        _scheduler_started = True
    threading.Thread(target=_scheduler_loop, name='product-auto-sync', daemon=True).start()


def _scheduler_loop():
    time.sleep(60)  # let the app finish starting first
    while True:
        try:
            settings = get_settings()
            if settings['enabled'] and not is_running():
                if due_and_next(settings, seconds_since_last_start())[0]:
                    run_sync('auto')
        except Exception:
            logger.exception('Auto product sync scheduler check failed')
        time.sleep(CHECK_EVERY)
