"""Auto Installer Sync: runs Installer Sync (services/installer_sync.py) on a timer, plus "Run now".

Klever Settings > Auto Installer Sync shows whether the cron is running:
  - the scheduler thread writes a heartbeat (settings `installer_sync_heartbeat`) every CHECK_EVERY seconds,
    so the page can tell "alive" from "not running" (app stopped, or INSTALLER_AUTO_SYNC_SCHEDULER=0);
  - on / off and the schedule (every N minutes, or every day at fixed UAE times), the next run;
  - whether a run is going right now, and every run in installer_sync_runs: when, Auto / Run now / Store
    Locator review, status, fetched / created / updated / disabled, which centres changed, and errors.

One run: fetch Tyrescart's fitting centres once, compare with storelocator, then (per the settings) create new
centres, update changed ones and disable the ones Tyrescart no longer returns. One run at a time across all
processes / workers (MySQL GET_LOCK). The scheduler is a daemon thread started with the app (app.py).
"""

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta

from db import get_connection
from models.setting import Setting
from services import installer_sync
from services.product_auto_sync import UAE_TZ, _TIME_RE, due_and_next

logger = logging.getLogger(__name__)

SETTINGS_KEY = 'installer_auto_sync'
HEARTBEAT_KEY = 'installer_sync_heartbeat'
LOCK_NAME = 'tyresvision_installer_auto_sync'
CHECK_EVERY = 30
ALIVE_WITHIN = 3 * CHECK_EVERY       # no heartbeat for longer = the cron is not running
MIN_INTERVAL, MAX_INTERVAL = 5, 24 * 60
MAX_DAILY_TIMES = 12
METHODS = {'auto': 'Automatic', 'manual': 'Run now', 'review': 'Store Locator review'}


def _default_settings():
    return {'enabled': False, 'schedule': 'daily', 'interval_minutes': 60, 'daily_times': ['06:00'],
            'add_new': True, 'update_changed': True, 'disable_missing': True}


def clean_settings(data):
    base, data = _default_settings(), data or {}
    out = {k: bool(data.get(k, base[k])) for k in ('enabled', 'add_new', 'update_changed', 'disable_missing')}
    out['schedule'] = 'interval' if data.get('schedule') == 'interval' else 'daily'
    try:
        out['interval_minutes'] = int(data.get('interval_minutes', base['interval_minutes']))
    except (TypeError, ValueError):
        raise ValueError('Run every: enter a number of minutes.')
    if not MIN_INTERVAL <= out['interval_minutes'] <= MAX_INTERVAL:
        raise ValueError(f'Run every: choose between {MIN_INTERVAL} and {MAX_INTERVAL} minutes.')
    times = []
    for raw in data.get('daily_times', base['daily_times']) or []:
        m = _TIME_RE.match(str(raw).strip())
        if not m:
            raise ValueError(f'Every day at: "{raw}" is not a time like 06:00.')
        t = f'{int(m.group(1)):02d}:{m.group(2)}'
        if t not in times:
            times.append(t)
    out['daily_times'] = sorted(times)[:MAX_DAILY_TIMES]
    if out['schedule'] == 'daily' and not out['daily_times']:
        raise ValueError('Every day at: add at least one time.')
    return out


def get_settings():
    saved = Setting.get(SETTINGS_KEY, None)
    try:
        return clean_settings({**_default_settings(), **saved}) if isinstance(saved, dict) else _default_settings()
    except ValueError:
        return _default_settings()


def save_settings(data):
    clean = clean_settings(data)
    Setting.set(SETTINGS_KEY, clean, group='installer_sync')
    return clean


# ---------------------------------------------------------------------------- run history

_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `installer_sync_runs` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `trigger_type` VARCHAR(10) NOT NULL,
  `status` VARCHAR(12) NOT NULL,
  `user_id` INT NULL,
  `started_at` DATETIME NOT NULL,
  `finished_at` DATETIME NULL,
  `fetched` INT NOT NULL DEFAULT 0,
  `created` INT NOT NULL DEFAULT 0,
  `updated` INT NOT NULL DEFAULT 0,
  `disabled` INT NOT NULL DEFAULT 0,
  `unchanged` INT NOT NULL DEFAULT 0,
  `message` VARCHAR(500) NULL,
  `details` LONGTEXT NULL,
  KEY `idx_installer_sync_runs_started` (`started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
_table_ready = False


def ensure_table():
    global _table_ready
    if not _table_ready:
        _exec(_TABLE_SQL)
        _table_ready = True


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


def _uae(dt):
    return dt.strftime('%d %b %Y, %I:%M %p')


def _ago(seconds):
    if seconds is None:
        return ''
    s = int(seconds)
    if s < 60:
        return f'{s}s ago'
    if s < 3600:
        return f'{s // 60} min ago'
    if s < 86400:
        return f'{s // 3600} h {s % 3600 // 60} min ago'
    return f'{s // 86400} days ago'


def _in(seconds):
    s = int(seconds or 0)
    if s < 60:
        return 'in under a minute'
    if s < 3600:
        return f'in {s // 60} min'
    return f'in {s // 3600} h {s % 3600 // 60} min'


def recent_runs(limit=30):
    """Times in UAE time, worked out from how long ago each run started (right whatever the DB time zone)."""
    ensure_table()
    rows = _exec("""SELECT *, TIMESTAMPDIFF(SECOND, started_at, NOW()) AS ago_s,
                           TIMESTAMPDIFF(SECOND, started_at, COALESCE(finished_at, NOW())) AS duration_s
                    FROM installer_sync_runs ORDER BY id DESC LIMIT %s""", [int(limit)], fetch='all') or []
    now = datetime.now(UAE_TZ)
    out = []
    for r in rows:
        started = now - timedelta(seconds=int(r['ago_s'] or 0))
        try:
            details = json.loads(r.get('details') or '{}')
        except ValueError:
            details = {}
        out.append({'id': r['id'], 'method': METHODS.get(r['trigger_type'], r['trigger_type']), 'trigger': r['trigger_type'],
                    'status': r['status'], 'started_at': _uae(started), 'ago': _ago(r['ago_s']),
                    'duration_s': int(r['duration_s'] or 0), 'message': r.get('message') or '',
                    **{k: r[k] for k in ('fetched', 'created', 'updated', 'disabled', 'unchanged')},
                    'items': details.get('items') or [], 'errors': details.get('errors') or []})
    return out


def _since_last_start():
    ensure_table()
    r = _exec("""SELECT TIMESTAMPDIFF(SECOND, MAX(started_at), NOW()) AS s FROM installer_sync_runs
                 WHERE trigger_type IN ('auto', 'manual')""", fetch='one')
    return None if not r or r['s'] is None else int(r['s'])


def is_running():
    r = _exec('SELECT IS_USED_LOCK(%s) AS holder', [LOCK_NAME], fetch='one')
    return bool(r and r['holder'])


def heartbeat():
    """-> seconds since the scheduler last checked in (None = never)."""
    beat = Setting.get(HEARTBEAT_KEY, None)
    try:
        return max(0, int(time.time() - float(beat['at']))) if isinstance(beat, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def status():
    settings, runs, running = get_settings(), recent_runs(), is_running()
    beat = heartbeat()
    alive = beat is not None and beat <= ALIVE_WITHIN
    next_in = None
    if settings['enabled'] and not running:
        next_in = due_and_next(settings, _since_last_start())[1]
    if not alive:
        cron = {'state': 'stopped', 'label': 'Cron not running',
                'text': ('The scheduler has never checked in: the app was started with INSTALLER_AUTO_SYNC_SCHEDULER=0, '
                         'or it has not started yet.') if beat is None else
                        f'The scheduler last checked in {_ago(beat)}. The app may be stopped or restarting.'}
    elif running:
        cron = {'state': 'running', 'label': 'Syncing now', 'text': 'A sync is running right now.'}
    elif settings['enabled']:
        cron = {'state': 'on', 'label': 'Cron running',
                'text': f'Checked {_ago(beat)}. Next sync {_in(next_in)}.' if next_in is not None else f'Checked {_ago(beat)}.'}
    else:
        cron = {'state': 'off', 'label': 'Cron running, automatic sync off',
                'text': f'Checked {_ago(beat)}. Turn on Automatic sync below to sync on a timer.'}
    return {'settings': settings, 'running': running, 'cron': cron, 'heartbeat_s': beat, 'next_run_in_s': next_in,
            'configured': installer_sync.configured(), 'runs': runs, 'synced_count': _synced_count()}


def _synced_count():
    installer_sync.ensure_columns()
    r = _exec("""SELECT COUNT(*) AS total, SUM(status = 1) AS active FROM storelocator
                 WHERE tyrescart_id IS NOT NULL AND is_deleted = 0""", fetch='one') or {}
    return {'total': int(r.get('total') or 0), 'active': int(r.get('active') or 0)}


# ---------------------------------------------------------------------------- one run

def _locked(fn):
    """Run fn(run_id) holding the lock -> its result, or None when another run holds it."""
    ensure_table()
    lock_conn = get_connection()
    try:
        with lock_conn.cursor() as cur:
            cur.execute('SELECT GET_LOCK(%s, 0) AS got', [LOCK_NAME])
            if not (cur.fetchone() or {}).get('got'):
                return None
        # holding the lock, a row still marked running was cut off (server restarted)
        _exec("""UPDATE installer_sync_runs SET status = 'interrupted', finished_at = NOW(),
                 message = 'Stopped before it finished (the server restarted).' WHERE status = 'running'""")
        return fn()
    finally:
        try:
            with lock_conn.cursor() as cur:
                cur.execute('SELECT RELEASE_LOCK(%s)', [LOCK_NAME])
        except Exception:
            pass
        lock_conn.close()


def _start_row(trigger, user_id):
    return _exec("""INSERT INTO installer_sync_runs (trigger_type, status, user_id, started_at, message)
                    VALUES (%s, 'running', %s, NOW(), 'Fetching from Tyrescart')""", [trigger, user_id])


def _finish_row(run_id, status, message, result=None, fetched=0, errors=None):
    result = result or {}
    _exec("""UPDATE installer_sync_runs SET status = %s, finished_at = NOW(), message = %s, details = %s, fetched = %s,
             created = %s, updated = %s, disabled = %s, unchanged = %s WHERE id = %s""",
          [status, message[:500], json.dumps({'items': result.get('items') or [], 'errors': errors or []}, default=str),
           fetched, *[int(result.get(k) or 0) for k in ('created', 'updated', 'disabled', 'unchanged')], run_id])


def _summary(result, fetched):
    return (f"Fetched {fetched}: created {result.get('created', 0)}, updated {result.get('updated', 0)}, "
            f"disabled {result.get('disabled', 0)}, {result.get('unchanged', 0)} already in step.")


def run_sync(trigger='auto', user_id=None):
    """One full sync with the saved settings -> run id, or None when a run is already going."""
    def work():
        settings = get_settings()
        run_id = _start_row(trigger, user_id)
        try:
            remote = installer_sync.fetch()
            diff = installer_sync.compare(remote)
            ids = ([r['tyrescart_id'] for r in diff['new']] if settings['add_new'] else []) + \
                  ([r['tyrescart_id'] for r in diff['update']] if settings['update_changed'] else [])
            disable = [r['id'] for r in diff['missing']] if settings['disable_missing'] else []
            if ids or disable:
                result = installer_sync.import_rows(ids, disable, remote=remote)
            else:
                result = {'created': 0, 'updated': 0, 'disabled': 0, 'items': []}
            result['unchanged'] = diff['same']
            skipped = []
            if diff['new'] and not settings['add_new']:
                skipped.append(f"{len(diff['new'])} new centres not added (Add new is off)")
            if diff['update'] and not settings['update_changed']:
                skipped.append(f"{len(diff['update'])} changed centres not updated (Update changed is off)")
            if diff['missing'] and not settings['disable_missing']:
                skipped.append(f"{len(diff['missing'])} centres missing on Tyrescart left enabled (Disable missing is off)")
            _finish_row(run_id, 'partial' if skipped else 'success', _summary(result, len(remote)), result, len(remote), skipped)
            installer_sync._save_last_sync(result)
        except installer_sync.SyncError as e:
            _finish_row(run_id, 'failed', str(e))
        except Exception as e:
            logger.exception('Installer sync run failed')
            _finish_row(run_id, 'failed', f'Sync stopped: {e}')
        return run_id
    return _locked(work)


def run_import(tyrescart_ids, disable_ids, user_id=None):
    """The Store Locator review's Import, recorded as a run -> import result, or None when a run is going."""
    def work():
        run_id = _start_row('review', user_id)
        try:
            remote = installer_sync.fetch()
            result = installer_sync.import_rows(tyrescart_ids, disable_ids, remote=remote)
        except Exception as e:
            _finish_row(run_id, 'failed', str(e) if isinstance(e, installer_sync.SyncError) else f'Import stopped: {e}')
            raise
        _finish_row(run_id, 'success', _summary(result, len(remote)), result, len(remote), result.get('skipped'))
        return result
    return _locked(work)


def start_background_run(user_id=None):
    if is_running():
        return False
    threading.Thread(target=_safe_run, args=('manual', user_id), name='installer-sync-manual', daemon=True).start()
    return True


def _safe_run(trigger, user_id=None):
    try:
        run_sync(trigger, user_id=user_id)
    except Exception:
        logger.exception('Installer sync run (%s) crashed', trigger)


# ---------------------------------------------------------------------------- scheduler (the cron)

_started = False
_guard = threading.Lock()


def start_scheduler():
    global _started
    if os.getenv('INSTALLER_AUTO_SYNC_SCHEDULER', '1') == '0':
        return
    with _guard:
        if _started:
            return
        _started = True
    threading.Thread(target=_scheduler_loop, name='installer-auto-sync', daemon=True).start()


def _scheduler_loop():
    time.sleep(20)  # let the app finish starting first
    while True:
        try:
            Setting.set(HEARTBEAT_KEY, {'at': time.time(), 'pid': os.getpid()}, group='installer_sync')
            settings = get_settings()
            if settings['enabled'] and installer_sync.configured() and not is_running():
                if due_and_next(settings, _since_last_start())[0]:
                    run_sync('auto')
        except Exception:
            logger.exception('Auto installer sync scheduler check failed')
        time.sleep(CHECK_EVERY)
