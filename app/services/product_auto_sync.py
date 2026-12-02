"""
app/services/product_auto_sync.py - Runs Product Sync on its own, on a timer, and on demand.

Same steps as the manual Product Sync page (static/visionadmin/product_sync.js), done on the
server with the choices saved in Klever Settings > Auto Product Sync:
  1. fetch every page of each chosen parts category from Tyrescart
  2. compare with the local catalog
  3. import new products and update changed ones (only the chosen fields), via
     product_sync.import_rows, which re-fetches each SKU from Tyrescart before writing
  4. delete products Tyrescart no longer lists, via product_sync.delete_products, which
     re-checks every SKU on Tyrescart and keeps products used in orders

Safety:
  - One run at a time across processes (MySQL GET_LOCK), so runs never overlap.
  - Deletes are skipped for a category when its fetch was incomplete or empty, or when more
    products would be deleted than the configured limit; the run then reports a warning and
    the admin reviews them in the manual Product Sync.
  - Products in Trash locally are never restored by an automatic run.

Every run is recorded in product_sync_runs (trigger, status, counts, warnings, failures).
The scheduler is a daemon thread started with the app (start_scheduler); it checks every 30s
whether a run is due. Set PRODUCT_AUTO_SYNC_SCHEDULER=0 to keep it from starting.

Schedules: 'interval' runs every N minutes (counted from the last run's start); 'daily' runs
at fixed times of day in UAE time (e.g. 13:00), with a catch-up of up to CATCH_UP_HOURS
when the server was down at that moment.
"""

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
DELETE_CHUNK = 100
COMPARE_CHUNK = 2000
MAX_LISTED_FAILURES = 50
# The UAE has no daylight saving, so a fixed +04:00 is exact (and needs no tz database).
UAE_TZ = timezone(timedelta(hours=4), 'UAE')
CATCH_UP_HOURS = 3
MAX_DAILY_TIMES = 12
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


def _row_out(r):
    if not r:
        return None
    out = dict(r)
    for k in ('started_at', 'finished_at'):
        out[k] = r[k].strftime('%d %b %Y, %I:%M %p') if r.get(k) else None
    try:
        out['details'] = json.loads(r.get('details') or '{}')
    except ValueError:
        out['details'] = {}
    out['dry_run'] = bool(r.get('dry_run'))
    return out


def recent_runs(limit=20):
    ensure_table()
    rows = _exec("""SELECT *, TIMESTAMPDIFF(SECOND, started_at, NOW()) AS started_ago_s,
                           TIMESTAMPDIFF(SECOND, started_at, COALESCE(finished_at, NOW())) AS duration_s
                    FROM product_sync_runs ORDER BY id DESC LIMIT %s""", [int(limit)], fetch='all') or []
    return [_row_out(r) for r in rows]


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

    def finish(self, status, message):
        _exec("""UPDATE product_sync_runs SET status = %s, finished_at = NOW(), message = %s, details = %s,
                 fetched = %s, created = %s, updated = %s, deleted = %s, skipped = %s, failed = %s WHERE id = %s""",
              [status, message[:500], json.dumps(self.details, default=str),
               *[self.counts[k] for k in ('fetched', 'created', 'updated', 'deleted', 'skipped', 'failed')], self.id])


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


def _sync_category(key, settings, run):
    label = ps.category_label(key)
    cat = {'fetched': 0, 'new': 0, 'changed': 0, 'missing': 0, 'created': 0, 'updated': 0, 'deleted': 0}
    run.details['categories'][label] = cat

    items, total = _fetch_all(key, run)
    cat['fetched'] = len(items)
    run.counts['fetched'] += len(items)
    complete = total > 0 and len(items) == total

    new, update = [], []
    for i in range(0, len(items), COMPARE_CHUNK):
        part = ps.compare(items[i:i + COMPARE_CHUNK])
        new += part['new']
        update += part['update']

    rows = []
    if settings['add_new']:
        rows += [{'sku': n['sku']} for n in new]
        cat['new'] = len(new)
    if settings['update_changed']:
        chosen = set(settings['fields'])
        for u in update:
            if u.get('in_trash'):
                run.counts['skipped'] += 1  # trashed here on purpose: an automatic run never restores it
                continue
            fields = [f for f in u['changes'] if f in chosen]
            if fields:
                rows.append({'sku': u['sku'], 'fields': fields})
        cat['changed'] = sum(1 for r in rows if r.get('fields') is not None)

    for i in range(0, len(rows), IMPORT_CHUNK):
        chunk = rows[i:i + IMPORT_CHUNK]
        run.progress(f'{label}: saving products {i + 1}-{i + len(chunk)} of {len(rows)}')
        if run.dry_run:
            made = sum(1 for r in chunk if r.get('fields') is None)
            cat['created'] += made
            cat['updated'] += len(chunk) - made
            run.counts['created'] += made
            run.counts['updated'] += len(chunk) - made
            continue
        try:
            res = ps.import_rows(chunk, user_id=run.user_id)
        except ps.SyncError as e:
            for r in chunk:
                run.fail(r['sku'], e)
            continue
        cat['created'] += res['created']
        cat['updated'] += res['updated']
        run.counts['created'] += res['created']
        run.counts['updated'] += res['updated']
        run.counts['skipped'] += res['skipped']
        for f in res['failed']:
            run.fail(f.get('sku'), f.get('error'))

    if not settings['delete_missing']:
        return
    if not complete:
        if total == 0:
            run.warn(f'{label}: Tyrescart returned no products, so nothing was deleted.')
        else:
            run.warn(f'{label}: only {len(items)} of {total} products came back from Tyrescart, so nothing was deleted.')
        return
    missing = ps.find_missing(key, [it['sku'] for it in items])['items']
    cat['missing'] = len(missing)
    if not missing:
        return
    if len(missing) > settings['delete_limit']:
        run.warn(f'{label}: {len(missing)} products are no longer on Tyrescart. That is more than the delete limit '
                 f'of {settings["delete_limit"]}, so none were deleted. Review them in Catalog > Products > Product Sync.')
        return
    ids = [m['id'] for m in missing]
    for i in range(0, len(ids), DELETE_CHUNK):
        run.progress(f'{label}: deleting products {i + 1}-{min(i + DELETE_CHUNK, len(ids))} of {len(ids)}')
        if run.dry_run:
            cat['deleted'] += len(ids[i:i + DELETE_CHUNK])
            run.counts['deleted'] += len(ids[i:i + DELETE_CHUNK])
            continue
        res = ps.delete_products(ids[i:i + DELETE_CHUNK], user_id=run.user_id)
        cat['deleted'] += len(res['deleted'])
        run.counts['deleted'] += len(res['deleted'])
        kept = len(res['kept_on_tyrescart']) + len(res['kept_in_orders'])
        run.counts['skipped'] += kept
        if res['kept_in_orders']:
            run.warn(f'{label}: kept {len(res["kept_in_orders"])} products that appear in orders: '
                     + ', '.join(res['kept_in_orders'][:10]))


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
                   f"deleted {c['deleted']} of {c['fetched']} products fetched.")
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
