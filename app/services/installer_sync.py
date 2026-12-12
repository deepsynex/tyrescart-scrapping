"""Installer Sync: Tyrescart's fitting centres (Magento Stores > Store Locator) -> our storelocator table.

Source: the `kleverFittingCentres` GraphQL query (installer.md, module Klever_StoreLocatorGraphql), read-only.
Same shape as Product Sync: fetch -> compare with our rows (New / Needs update / Missing on Tyrescart / Same) ->
the admin ticks what to import in Store Locator > Sync from Tyrescart -> import (the server fetches again, the
browser only sends Tyrescart ids, never the data).

Match: storelocator.tyrescart_id (Tyrescart's Store Locator id, which Magento stores on an order as the fitting
centre). A row of ours not linked yet is matched once by url_key or name, then linked.
Synced fields: SYNC_FIELDS below. Never touched: our own content (description, intro, extra images, Google map,
services, meta, store views, category). A centre Tyrescart no longer returns is disabled (status 0), never deleted.
Rows we created ourselves (no tyrescart_id) are left alone.

Opening hours: Tyrescart's per-day slots go in schedule_json ({"sunday": [{"start": "09:00", "end": "18:00"}]}),
which fitting_schedule.py uses for a synced centre's dates / slots; opening_hours_one / _two get a readable summary.

Settings (.env, read again whenever the file changes):
    INSTALLER_SYNC_GRAPHQL_URL=https://qa.tyrescart.ae/graphql   (default: TYRESCART_ORDER_GRAPHQL_URL)
    INSTALLER_SYNC_API_KEY=...                                    X-Klever-Api-Key, given by Kleverup
    INSTALLER_SYNC_GRAPHQL_STORE=tyresvision                      Store header
    INSTALLER_SYNC_GRAPHQL_USER= / _PASSWORD=                     basic auth, only if the endpoint needs it

Command line:
    venv\\Scripts\\python.exe app/services/installer_sync.py            preview (what would change)
    venv\\Scripts\\python.exe app/services/installer_sync.py --import   import everything (new, updates, disable)
"""

import json
import logging
import os
import sys
import time
from datetime import datetime

import requests

if __name__ == '__main__':   # run as a script: import the app's modules the way app.py does
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import get_connection
from services.tyrescart_orders import _env

logger = logging.getLogger(__name__)

TIMEOUT = 60
RETRY_DELAYS = (2, 5)
LAST_SYNC_KEY = 'installer_sync_last'

QUERY = """query ($f: KleverFittingCentreFilterInput) {
  kleverFittingCentres(filter: $f) {
    id type service_type
    name name_ar address address_ar city city_ar region country postcode
    phone email latitude longitude url_key image_url external_link
    is_active coming_soon allow_checkout
    shipping_amount courier_charge sort_order skip_days skip_hours cutoff_time
    opening_hours { day slots { from to } }
    store_view_ids created_at updated_at
  }
}"""

# Columns this sync adds to storelocator (once, on first use).
_ADDED_COLUMNS = [
    ('tyrescart_id', 'INT NULL AFTER `id`'),
    ('fitting_type', "VARCHAR(20) NULL AFTER `is_mobile_van`"),        # outlet / mobile_van / delivery / pickup
    ('service_type', "VARCHAR(100) NULL AFTER `fitting_type`"),        # Install at Outlet / Mobile Van Service / ...
    ('allow_checkout', 'TINYINT(1) NOT NULL DEFAULT 1 AFTER `coming_soon`'),
    ('tyrescart_updated_at', 'DATETIME NULL'),
    ('tyrescart_synced_at', 'DATETIME NULL'),
]
_ready = False

# (our column, label shown in the review)
SYNC_FIELDS = [
    ('name', 'Name'), ('name_ar', 'Name (Arabic)'), ('fitting_type', 'Type'), ('is_mobile_van', 'Mobile van'),
    ('service_type', 'Service type'), ('address', 'Address'), ('address_ar', 'Address (Arabic)'), ('city', 'City'),
    ('city_ar', 'City (Arabic)'), ('region', 'Region'), ('country', 'Country'), ('postcode', 'Postcode'),
    ('phone', 'Phone'), ('email', 'Email'), ('latitude', 'Latitude'), ('longitude', 'Longitude'),
    ('external_link', 'External link'), ('image', 'Image'), ('status', 'Enabled'), ('coming_soon', 'Coming soon'),
    ('allow_checkout', 'In checkout'), ('shipping_amount', 'Fee (AED)'), ('installer_sort_order', 'Sort order'),
    ('skip_days', 'Skip days'), ('skip_hours', 'Skip hours'), ('cutoff_time', 'Cut-off time'),
    ('opening_hours_one', 'Opening hours 1'), ('opening_hours_two', 'Opening hours 2'), ('schedule_json', 'Schedule'),
]
FIELD_LABELS = dict(SYNC_FIELDS)

_DAYS = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday']   # Tyrescart's order
_SHORT = {d: d[:3].title() for d in _DAYS}
_CATEGORY = {'outlet': 'Standard Installer', 'mobile_van': 'Mobile Van', 'delivery': 'Delivery', 'pickup': 'Pickup'}


class SyncError(Exception):
    pass


def configured():
    return bool(_url() and _env('INSTALLER_SYNC_API_KEY'))


def _url():
    return _env('INSTALLER_SYNC_GRAPHQL_URL') or _env('TYRESCART_ORDER_GRAPHQL_URL')


def ensure_columns():
    global _ready
    if _ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT COLUMN_NAME AS c FROM information_schema.COLUMNS
                           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'storelocator'""")
            have = {r['c'] for r in cur.fetchall()}
            for col, ddl in _ADDED_COLUMNS:
                if col not in have:
                    cur.execute(f'ALTER TABLE `storelocator` ADD COLUMN `{col}` {ddl}')
            cur.execute("""SELECT 1 FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE()
                           AND TABLE_NAME = 'storelocator' AND INDEX_NAME = 'uq_storelocator_tyrescart_id'""")
            if not cur.fetchone():
                cur.execute('ALTER TABLE storelocator ADD UNIQUE INDEX uq_storelocator_tyrescart_id (tyrescart_id)')
        conn.commit()
        _ready = True
    finally:
        conn.close()


# ---------------------------------------------------------------------------- fetch

def fetch(updated_after=None):
    """Every Tyres Vision fitting centre on Tyrescart, inactive ones included. Raises SyncError."""
    url, key = _url(), _env('INSTALLER_SYNC_API_KEY')
    if not url:
        raise SyncError('INSTALLER_SYNC_GRAPHQL_URL is not set in .env.')
    if not key:
        raise SyncError('INSTALLER_SYNC_API_KEY is not set in .env (the X-Klever-Api-Key from Kleverup).')
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
               'Store': _env('INSTALLER_SYNC_GRAPHQL_STORE', 'tyresvision'), 'X-Klever-Api-Key': key}
    user = _env('INSTALLER_SYNC_GRAPHQL_USER')
    auth = (user, _env('INSTALLER_SYNC_GRAPHQL_PASSWORD')) if user else None
    f = {'include_inactive': True}
    if updated_after:
        f['updated_after'] = updated_after
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            resp = requests.post(url, json={'query': QUERY, 'variables': {'f': f}}, headers=headers, auth=auth, timeout=TIMEOUT)
            if resp.status_code < 500:
                break
            reason = f'HTTP {resp.status_code}'
        except requests.RequestException as e:
            reason = type(e).__name__
        if attempt == len(RETRY_DELAYS):
            raise SyncError(f'Tyrescart did not answer ({reason}). Try again in a few minutes.')
        time.sleep(RETRY_DELAYS[attempt])
    try:
        payload = resp.json()
    except ValueError:
        raise SyncError(f'Tyrescart GraphQL returned HTTP {resp.status_code} with a non-JSON response.')
    if payload.get('errors'):
        raise SyncError('Tyrescart: ' + '; '.join(str(e.get('message', e)) for e in payload['errors'][:3]))
    if resp.status_code != 200:
        raise SyncError(f'Tyrescart GraphQL returned HTTP {resp.status_code}.')
    rows = (payload.get('data') or {}).get('kleverFittingCentres')
    if not isinstance(rows, list):
        raise SyncError('Tyrescart returned no fitting centre list.')
    return [r for r in rows if r and r.get('id') is not None]


# ---------------------------------------------------------------------------- Tyrescart row -> our columns

def _s(value, size=None):
    text = '' if value is None else str(value).strip()
    return text[:size] if size else text


def _day_name(day):
    if isinstance(day, int) or str(day).strip().isdigit():
        return _DAYS[int(day) % 7]
    d = str(day or '').strip().lower()[:3]
    return next((x for x in _DAYS if x.startswith(d)), None) if d else None


def _schedule(hours):
    """opening_hours [{day, slots: [{from, to}]}] -> {"sunday": [{"start", "end"}], ...} (no slots = closed)."""
    out = {}
    for h in hours or []:
        name = _day_name((h or {}).get('day'))
        if not name:
            continue
        out[name] = [{'start': _s(s.get('from')), 'end': _s(s.get('to'))}
                     for s in (h.get('slots') or []) if s and s.get('from') and s.get('to')]
    return out


def _ampm(hhmm):
    try:
        return datetime.strptime(hhmm, '%H:%M').strftime('%I:%M %p')
    except ValueError:
        return hhmm


def _hours_summary(schedule):
    """{"sunday": [...]} -> ('Sun-Thu: 09:00 AM - 06:00 PM', 'Fri: 09:00 AM - 01:00 PM, 04:00 PM - 08:00 PM | Sat: Closed')."""
    if not schedule:
        return None, None
    groups = []   # [first day, last day, text]
    for day in _DAYS:
        spans = []   # back-to-back slots (11:00-14:00, 14:00-17:00) read as one opening period
        for s in sorted(schedule.get(day) or [], key=lambda s: s['start']):
            if spans and s['start'] <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], s['end'])
            else:
                spans.append([s['start'], s['end']])
        text = ', '.join(f'{_ampm(a)} - {_ampm(b)}' for a, b in spans) or 'Closed'
        if groups and groups[-1][2] == text:
            groups[-1][1] = day
        else:
            groups.append([day, day, text])
    lines = [f"{_SHORT[a]}{'-' + _SHORT[b] if b != a else ''}: {t}" for a, b, t in groups]
    return lines[0][:255], (' | '.join(lines[1:])[:255] or None)


def to_local(c):
    """One kleverFittingCentres row -> our storelocator values (SYNC_FIELDS)."""
    kind = _s(c.get('type')).lower() or 'outlet'
    schedule = _schedule(c.get('opening_hours'))
    one, two = _hours_summary(schedule)
    return {
        'name': _s(c.get('name'), 255) or f"Fitting centre {c['id']}",
        'name_ar': _s(c.get('name_ar'), 255) or None,
        'fitting_type': kind[:20],
        'is_mobile_van': 1 if kind == 'mobile_van' else 0,
        'service_type': _s(c.get('service_type'), 100) or None,
        'address': _s(c.get('address'), 500) or None,
        'address_ar': _s(c.get('address_ar'), 500) or None,
        'city': _s(c.get('city'), 255) or None,
        'city_ar': _s(c.get('city_ar'), 255) or None,
        'region': _s(c.get('region'), 255) or None,
        'country': _s(c.get('country'), 100) or 'AE',
        'postcode': _s(c.get('postcode'), 50) or None,
        'phone': _s(c.get('phone'), 100) or None,
        'email': _s(c.get('email'), 255) or None,
        'latitude': _s(c.get('latitude'), 50),
        'longitude': _s(c.get('longitude'), 50),
        'external_link': _s(c.get('external_link'), 500) or None,
        'image': _s(c.get('image_url'), 500) or None,
        'status': 1 if c.get('is_active') else 0,
        'coming_soon': 1 if c.get('coming_soon') else 0,
        'allow_checkout': 0 if c.get('allow_checkout') is False else 1,
        'shipping_amount': round(float(c.get('shipping_amount') or 0), 2),
        'installer_sort_order': int(float(c.get('sort_order') or 0)),
        'skip_days': int(float(c.get('skip_days') or 0)),
        'skip_hours': _s(c.get('skip_hours'), 50) or None,
        'cutoff_time': _s(c.get('cutoff_time'), 50) or None,
        'opening_hours_one': one,
        'opening_hours_two': two,
        'schedule_json': schedule or None,
    }


def _norm(col, value):
    """A value as it compares: numbers as numbers, JSON parsed, empty = ''."""
    if col == 'schedule_json':
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return value
        return json.dumps(value or {}, sort_keys=True)
    if col in ('shipping_amount',):
        return f'{float(value or 0):.2f}'
    if col in ('status', 'coming_soon', 'allow_checkout', 'is_mobile_van', 'installer_sort_order', 'skip_days'):
        try:
            return str(int(float(value or 0)))
        except (TypeError, ValueError):
            return '0'
    return '' if value is None else str(value).strip()


def _show(col, value):
    if col == 'schedule_json':
        return '' if not value else (value if isinstance(value, str) else json.dumps(value))
    if col == 'shipping_amount':
        return f'{float(value or 0):.2f}'
    return '' if value is None else str(value)


# ---------------------------------------------------------------------------- compare

def _local_rows(cur):
    cur.execute(f"""SELECT id, tyrescart_id, url_key, is_deleted, {', '.join(c for c, _ in SYNC_FIELDS)}
                    FROM storelocator""")
    return cur.fetchall()


def _match(remote, locals_):
    """remote centres -> {tyrescart id: local row or None}; unlinked rows of ours matched once by url_key / name."""
    by_tc = {int(r['tyrescart_id']): r for r in locals_ if r.get('tyrescart_id') is not None}
    free = [r for r in locals_ if r.get('tyrescart_id') is None and not r.get('is_deleted')]
    out = {}
    for c in remote:
        tid = int(c['id'])
        row = by_tc.get(tid)
        if row is None:
            key, name = _s(c.get('url_key')).lower(), _s(c.get('name')).lower()
            row = next((r for r in free if key and (r.get('url_key') or '').lower() == key), None) \
                or next((r for r in free if name and (r.get('name') or '').strip().lower() == name), None)
            if row is not None:
                free.remove(row)
        out[tid] = row
    return out


def compare(remote=None):
    """-> {'new': [...], 'update': [...], 'missing': [...], 'same': n, 'fetched': n, 'last_sync': ...}."""
    ensure_columns()
    remote = fetch() if remote is None else remote
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            locals_ = _local_rows(cur)
    finally:
        conn.close()
    matched = _match(remote, locals_)
    result = {'new': [], 'update': [], 'missing': [], 'same': 0, 'fetched': len(remote)}
    for c in remote:
        tid, want = int(c['id']), to_local(c)
        row = matched[tid]
        base = {'tyrescart_id': tid, 'name': want['name'], 'type': want['fitting_type'],
                'service_type': want['service_type'] or '', 'city': want['city'] or '', 'active': bool(want['status'])}
        if row is None:
            result['new'].append(base)
            continue
        changes = [{'field': col, 'label': FIELD_LABELS[col], 'from': _show(col, row.get(col)), 'to': _show(col, want[col])}
                   for col, _ in SYNC_FIELDS if _norm(col, row.get(col)) != _norm(col, want[col])]
        if row.get('tyrescart_id') is None:
            changes.insert(0, {'field': 'tyrescart_id', 'label': 'Link to Tyrescart', 'from': '', 'to': str(tid)})
        if row.get('is_deleted'):
            changes.insert(0, {'field': 'is_deleted', 'label': 'Restore from trash', 'from': 'in trash', 'to': 'restored'})
        if changes:
            result['update'].append({**base, 'id': row['id'], 'changes': changes})
        else:
            result['same'] += 1
    seen = {r['id'] for r in matched.values() if r is not None}
    for r in locals_:
        if r.get('tyrescart_id') is not None and r['id'] not in seen and r.get('status') and not r.get('is_deleted'):
            result['missing'].append({'id': r['id'], 'tyrescart_id': int(r['tyrescart_id']), 'name': r['name'],
                                      'type': r.get('fitting_type') or '', 'city': r.get('city') or ''})
    result['last_sync'] = last_sync()
    return result


# ---------------------------------------------------------------------------- import

def _insert(cur, values, tid):
    cols = [c for c, _ in SYNC_FIELDS]
    data = {**values, 'schedule_json': json.dumps(values['schedule_json']) if values['schedule_json'] else None}
    from models.storelocator import StoreLocator
    url_key = StoreLocator.slugify(values['name']) or f'fitting-centre-{tid}'
    cur.execute('SELECT COUNT(*) AS n FROM storelocator WHERE url_key = %s', [url_key])
    if cur.fetchone()['n']:
        url_key = f'{url_key}-{tid}'
    cur.execute(f"""INSERT INTO storelocator ({', '.join(cols)}, tyrescart_id, url_key, category, store_views,
                        tyrescart_synced_at, is_deleted, created_at, updated_at)
                    VALUES ({', '.join(['%s'] * len(cols))}, %s, %s, %s, %s, NOW(), 0, NOW(), NOW())""",
                [data[c] for c in cols] + [tid, url_key, _CATEGORY.get(values['fitting_type'], 'Standard Installer'),
                                           json.dumps(['all'])])
    return cur.lastrowid


def _update(cur, local_id, values, tid):
    cols = [c for c, _ in SYNC_FIELDS]
    data = {**values, 'schedule_json': json.dumps(values['schedule_json']) if values['schedule_json'] else None}
    cur.execute(f"""UPDATE storelocator SET {', '.join(f'{c} = %s' for c in cols)}, tyrescart_id = %s,
                        tyrescart_synced_at = NOW(), is_deleted = 0, deleted_at = NULL WHERE id = %s""",
                [data[c] for c in cols] + [tid, local_id])


def import_rows(tyrescart_ids=None, disable_ids=None, remote=None):
    """Create / update the given Tyrescart ids (None = all new + updates) and disable the given local ids of
    centres Tyrescart no longer returns (None = all of them). Data is fetched from Tyrescart again here.
    `remote`: rows already fetched in this run (Auto Installer Sync); else fetched here.
    -> {'created': n, 'updated': n, 'disabled': n, 'unchanged': n, 'skipped': [...], 'items': [{action, name, ...}]}"""
    ensure_columns()
    remote = fetch() if remote is None else remote
    by_id = {int(c['id']): c for c in remote}
    wanted = set(by_id) if tyrescart_ids is None else {int(i) for i in tyrescart_ids}
    out = {'created': 0, 'updated': 0, 'disabled': 0, 'unchanged': 0, 'skipped': [], 'items': []}
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            locals_ = _local_rows(cur)
            matched = _match(remote, locals_)
            for tid in sorted(wanted):
                c = by_id.get(tid)
                if c is None:
                    out['skipped'].append(f'{tid}: not on Tyrescart any more')
                    continue
                values, row = to_local(c), matched.get(tid)
                if row is None:
                    _insert(cur, values, tid)
                    out['created'] += 1
                    out['items'].append({'action': 'created', 'tyrescart_id': tid, 'name': values['name']})
                elif row.get('tyrescart_id') is None or row.get('is_deleted') or any(
                        _norm(col, row.get(col)) != _norm(col, values[col]) for col, _ in SYNC_FIELDS):
                    changed = [FIELD_LABELS[col] for col, _ in SYNC_FIELDS if _norm(col, row.get(col)) != _norm(col, values[col])]
                    _update(cur, row['id'], values, tid)
                    out['updated'] += 1
                    out['items'].append({'action': 'updated', 'tyrescart_id': tid, 'name': values['name'], 'fields': changed})
                else:
                    out['unchanged'] += 1
                cur.execute('UPDATE storelocator SET tyrescart_updated_at = %s WHERE tyrescart_id = %s',
                            [_s(c.get('updated_at')) or None, tid])
            linked = [tid for tid in wanted if tid in by_id]
            if linked:
                cur.execute(f"UPDATE storelocator SET tyrescart_synced_at = NOW() WHERE tyrescart_id IN ({', '.join(['%s'] * len(linked))})", linked)
            seen = {r['id'] for r in matched.values() if r is not None}
            missing = [r['id'] for r in locals_ if r.get('tyrescart_id') is not None and r['id'] not in seen
                       and r.get('status') and not r.get('is_deleted')]
            for local_id in (missing if disable_ids is None else [i for i in map(int, disable_ids) if i in missing]):
                cur.execute('UPDATE storelocator SET status = 0, tyrescart_synced_at = NOW() WHERE id = %s', [local_id])
                out['disabled'] += 1
                out['items'].append({'action': 'disabled', 'id': local_id,
                                     'name': next((r['name'] for r in locals_ if r['id'] == local_id), '')})
        conn.commit()
    finally:
        conn.close()
    _save_last_sync(out)
    return out


def _save_last_sync(out):
    try:
        from models.setting import Setting
        Setting.set(LAST_SYNC_KEY, {'at': datetime.now().strftime('%d %b %Y, %I:%M %p'),
                                    **{k: out[k] for k in ('created', 'updated', 'disabled')}}, group='sync')
    except Exception:
        logger.exception('Could not save the installer sync time')


def last_sync():
    try:
        from models.setting import Setting
        return Setting.get(LAST_SYNC_KEY) or None
    except Exception:
        return None


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='Sync fitting centres from Tyrescart into storelocator.')
    ap.add_argument('--import', dest='do_import', action='store_true', help='write: create, update and disable')
    args = ap.parse_args()
    try:
        if args.do_import:
            print(import_rows())
        else:
            r = compare()
            print(f"fetched {r['fetched']}: {len(r['new'])} new, {len(r['update'])} to update, "
                  f"{len(r['missing'])} to disable, {r['same']} the same")
            for x in r['new']:
                print('  NEW     ', x['tyrescart_id'], x['type'], x['name'], '|', x['city'])
            for x in r['update']:
                print('  UPDATE  ', x['tyrescart_id'], x['name'], '->', ', '.join(ch['label'] for ch in x['changes']))
            for x in r['missing']:
                print('  DISABLE ', x['id'], x['name'])
    except SyncError as e:
        sys.exit(str(e))
