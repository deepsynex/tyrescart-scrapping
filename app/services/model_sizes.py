"""Every tyre size of one car model with the years it was fitted: the size cards on /tyres/cars/<make>/<model>.

The Wheel-API answers one make + model + year + engine version at a time, so a model takes many calls. The result is
kept in memory only (no file, no table): the first visit after a restart collects it (the page asks for the cards
after it has loaded, /api/vehicle-search/model-sizes), later visits get the cards with the page.
cards() keeps the ones in stock now, read live, and turns them into what the template shows.
"""

import logging
import re
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

from services.vehicle_fitment import size_key

log = logging.getLogger(__name__)

WORKERS = 6                                  # parallel Wheel-API requests for one model
_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,79}$')
_builds = threading.BoundedSemaphore(2)      # models collected at the same time
_locks, _guard = {}, threading.Lock()
_sizes = {}                                  # (make, model) -> sizes


def cached(make, model):
    """The sizes in memory, or None when this model has not been collected since the last restart."""
    return _sizes.get((make, model))


def get(make, model):
    """The model's sizes, collected from the Wheel-API when not in memory. Raises when the API fails."""
    key = (make, model)
    if not (_SLUG_RE.match(make or '') and _SLUG_RE.match(model or '')):
        return []
    if key in _sizes:
        return _sizes[key]
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if key not in _sizes:                # another visitor may have just collected it
            with _builds:
                sizes = _collect(make, model)
            if not sizes:
                return []
            _sizes[key] = sizes
        return _sizes[key]


def _api(path, params):
    from siteapp.clientroute import _vs_wheel_get
    for attempt in range(3):
        try:
            return _vs_wheel_get(path, params, timeout=15).get('data') or []
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return []
            if attempt == 2:
                raise
        except Exception:
            if attempt == 2:
                raise
        time.sleep(1 + attempt)


def _side(tyre):
    tyre = tyre or {}
    w, h, rim = tyre.get('tire_width'), tyre.get('tire_aspect_ratio'), tyre.get('rim_diameter')
    return f'{w}-{h}-{int(float(rim))}' if (w and h and rim) else size_key(tyre.get('tire'))


def _engine_text(mod):
    eng = mod.get('engine') or {}
    hp = (eng.get('power') or {}).get('hp')
    return ' '.join(x for x in (f"{eng['capacity']}L" if eng.get('capacity') else '', eng.get('type') or '',
                                f'{hp} hp' if hp else '') if x)


def _collect(make, model):
    """[{'front': '245-60-18', 'rear': None, 'stock': True, 'years': [2017, ...],
         'engines': [{'name': '3.5i', 'engine': '3.5L V6 290 hp', 'years': [...]}]}, ...]"""
    car = {'make': make, 'model': model}
    years = [y for y in (str(r.get('slug') or r.get('name') or '') for r in _api('years.php', car)) if y.isdigit()]
    with ThreadPoolExecutor(WORKERS) as pool:
        mods = pool.map(lambda y: [(y, m) for m in _api('modifications.php', {**car, 'year': y}) if m.get('slug')], years)
        jobs = [job for group in mods for job in group]
        found = list(pool.map(
            lambda j: _api('search/by_model/', {**car, 'year': j[0], 'modification': j[1]['slug']}), jobs))

    sizes = {}
    for (year, mod), items in zip(jobs, found):
        engine = ((mod.get('trim') or mod.get('name') or '').strip(), _engine_text(mod))
        for wheel in (w for item in items for w in item.get('wheels') or []):
            front, rear = _side(wheel.get('front')), _side(wheel.get('rear'))
            if not front:
                continue
            rear = rear if rear != front else None
            kind = 'stock' if wheel.get('is_stock') else 'optional'
            entry = sizes.setdefault((front, rear), {'stock': {}, 'optional': {}})
            entry[kind].setdefault(engine, set()).add(int(year))

    result = []
    for (front, rear), entry in sizes.items():
        # A size that is factory-fitted on any version is shown as OE, with the years of those versions only.
        engines = entry['stock'] or entry['optional']
        result.append({
            'front': front, 'rear': rear, 'stock': bool(entry['stock']),
            'years': sorted(set().union(*engines.values())),
            'engines': [{'name': n, 'engine': e, 'years': sorted(y)} for (n, e), y in
                        sorted(engines.items(), key=lambda kv: (-max(kv[1]), kv[0]))],
        })
    result.sort(key=lambda s: (not s['stock'], -s['years'][-1], int(s['front'].split('-')[2]), s['front'], s['rear'] or ''))
    return result


def year_text(years):
    """[2017, 2018, 2019, 2021] -> '2017–2019, 2021'"""
    runs = []
    for y in sorted(years):
        if runs and y == runs[-1][1] + 1:
            runs[-1][1] = y
        else:
            runs.append([y, y])
    return ', '.join(str(a) if a == b else f'{a}–{b}' for a, b in runs)


def _stock(keys):
    """{size: {(brand id, pattern), ...}} of the tyres in stock in these sizes."""
    import db
    from siteapp.clientroute import _listed_sql
    prefixes = sorted({'{}/{}%'.format(*k.split('-')) for k in keys})
    found = {}
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            # _listed_sql() holds literal values only; its % signs are doubled because parameters are used.
            cur.execute(
                "SELECT DISTINCT p.tire_size_label AS label, p.brand_id, p.tire_pattern FROM products p "
                "WHERE p.deleted_at IS NULL AND p.status = 'active' AND p.stock_status = 'in_stock' "
                f"AND {_listed_sql().replace('%', '%%')} "
                f"AND ({' OR '.join(['p.tire_size_label LIKE %s'] * len(prefixes))})", prefixes)
            for r in cur.fetchall():
                key = size_key(r['label'])
                if key in keys:
                    found.setdefault(key, set()).add((r['brand_id'], (r['tire_pattern'] or '').strip().lower()))
    finally:
        conn.close()
    return found


def _available(sizes):
    """The sizes that can be bought now. A front + rear size needs a set: the same brand and pattern in both, a missing
    pattern matching any (the rule of the /tyres/<front>/<rear> listing). All sizes when the stock cannot be read."""
    if not sizes:
        return []
    try:
        stock = _stock({k for s in sizes for k in (s['front'], s['rear']) if k})
    except Exception as e:
        log.warning('stock of model sizes not read: %s', e)
        return sizes

    def has_set(front, rear):
        return any(b1 == b2 and (p1 == p2 or not p1 or not p2)
                   for b1, p1 in stock.get(front, ()) for b2, p2 in stock.get(rear, ()))
    return [s for s in sizes if (has_set(s['front'], s['rear']) if s['rear'] else s['front'] in stock)]


def cards(sizes):
    """The available sizes ready for the template: labels, year texts and the link of the card's button."""
    def tyre(key):
        w, h, rim = key.split('-')
        return {'base': f'{w}/{h}', 'rim': f'R{rim}', 'label': f'{w}/{h} R{rim}'}

    return [{
        'stock': s['stock'], 'front': tyre(s['front']), 'rear': tyre(s['rear']) if s['rear'] else None,
        # Different front and rear tyres open the listing of front + rear sets.
        'url': (f"/tyres/{s['front']}/{s['rear']}" if s['rear']
                else '/tyres/size/{}-{}-r{}'.format(*s['front'].split('-'))),
        'years': year_text(s['years']),
        'engines': [{**e, 'years': year_text(e['years'])} for e in s['engines']],
    } for s in _available(sizes)]
