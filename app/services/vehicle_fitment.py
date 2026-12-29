"""Which cars use a tyre size: the product page's Fitment Guide.

The Wheel-API (wheel-api.klever.ae, the same one the site's vehicle search uses) only answers car -> sizes
(search/by_model needs make + model + year + modification), never size -> cars. So a background job walks it --
every make in the UAE region, each model's latest year and the one GENERATION_STEP before, up to
MODS_PER_MODEL engine versions -- and keeps the
reverse index in instance/vehicle_fitment.json. The index rebuilds itself when it is missing or older than
REFRESH_DAYS, in a daemon thread, guarded by a lock file so only one process (gunicorn worker) builds at a time.
Popular makes are read first and a first build is published as it goes ("complete": false), so cars show within
a minute or two. A size with no known car -> for_size() returns [] and the guide shows no car list.
"""

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INDEX_PATH = os.path.join(_PROJECT_ROOT, 'instance', 'vehicle_fitment.json')
LOCK_PATH = INDEX_PATH + '.lock'

REFRESH_DAYS = 7
LOCK_STALE_SECONDS = 180     # the builder touches the lock as it goes; untouched this long = it was killed (reload)
SAVE_SECONDS = 30            # during a first build, publish what has been found so far this often
RETRY_SECONDS = 3600         # after a build ends (or fails), wait this long before trying again
MIN_MODEL_YEAR = 2010        # skip models that ended before this
MODS_PER_MODEL = 2           # engine versions checked per model year (sizes rarely differ beyond the first two)
GENERATION_STEP = 5          # also check the model's latest year minus this (previous generation)
WORKERS = 4                  # parallel API requests while building
REGION = 'medm'              # Middle East market, as in the site's vehicle search
MAX_MAKES = 9                # shown on the page
MAX_MODELS = 5               # per make

# Most common makes on UAE roads first; the rest follow alphabetically.
_POPULAR = ['toyota', 'nissan', 'hyundai', 'kia', 'mitsubishi', 'honda', 'lexus', 'chevrolet', 'ford', 'gmc',
            'mazda', 'suzuki', 'mercedes-benz', 'bmw', 'audi', 'volkswagen', 'land-rover', 'jeep', 'dodge',
            'infiniti', 'porsche', 'renault', 'peugeot', 'mg', 'chery', 'geely', 'changan', 'haval', 'jetour']

_SIZE_RE = re.compile(r'(\d{3})\s*/\s*(\d{2,3})\s*(?:Z?R|-|\s)\s*F?\s*(\d{2})', re.I)

_mem = {'mtime': None, 'data': None}
_build_started = False
_next_try = 0.0
_guard = threading.Lock()


def size_key(text):
    """'185/55 R15', '185/55R15', '185/55ZR15' -> '185-55-15'; None if it is not a metric size."""
    m = _SIZE_RE.search(str(text or ''))
    return f'{m.group(1)}-{m.group(2)}-{m.group(3)}' if m else None


# ---------------------------------------------------------------- reading

def _load():
    try:
        mtime = os.path.getmtime(INDEX_PATH)
    except OSError:
        return None
    if _mem['mtime'] != mtime:
        with open(INDEX_PATH, encoding='utf-8') as f:
            _mem['data'] = json.load(f)
        _mem['mtime'] = mtime
    return _mem['data']


def for_size(tire_size):
    """[{'make': 'Toyota', 'models': ['Corolla', 'Yaris']}, ...] -- cars whose factory size is this one
    (optional sizes only when no car has it as factory size). [] when unknown. Also starts a rebuild when due."""
    try:
        _ensure_fresh()
        key = size_key(tire_size)
        data = _load()
        if not key or not data:
            return []
        entry = data.get('sizes', {}).get(key) or {}
        rows = entry.get('stock') or entry.get('optional') or []
        names = data.get('makes', {})
        order = {slug: i for i, slug in enumerate(_POPULAR)}
        by_make = {}
        for make_slug, model_name in rows:
            by_make.setdefault(make_slug, [])
            if model_name not in by_make[make_slug]:
                by_make[make_slug].append(model_name)
        makes = sorted(by_make, key=lambda s: (order.get(s, len(order)), names.get(s, s)))
        return [{'make': names.get(s, s.replace('-', ' ').title()), 'models': sorted(by_make[s])[:MAX_MODELS]}
                for s in makes[:MAX_MAKES]]
    except Exception:
        log.exception('vehicle fitment lookup failed for %r', tire_size)
        return []


def stock_cars(tire_size, limit=5):
    """['Toyota RAV4', 'Nissan X-Trail', ...]: cars with this factory size, popular makes first, one model per make.
    Optional sizes are not included. [] when unknown."""
    try:
        data = _load() or {}
        rows = (data.get('sizes', {}).get(size_key(tire_size)) or {}).get('stock') or []
        names, order, found = data.get('makes', {}), {slug: i for i, slug in enumerate(_POPULAR)}, {}
        for make_slug, model in rows:
            found.setdefault(make_slug, model)
        picked = sorted(found, key=lambda s: (order.get(s, len(order)), names.get(s, s)))[:limit]
        makes = {s: names.get(s, s.replace('-', ' ').title()) for s in picked}
        return [found[s] if found[s].lower().startswith(makes[s].lower()) else f'{makes[s]} {found[s]}' for s in picked]
    except Exception:
        log.exception('vehicle fitment lookup failed for %r', tire_size)
        return []


# ---------------------------------------------------------------- building

def _ensure_fresh():
    global _build_started
    try:
        age = time.time() - os.path.getmtime(INDEX_PATH)
    except OSError:
        age = None
    if age is not None and age < REFRESH_DAYS * 86400 and (_load() or {}).get('complete'):
        return
    with _guard:
        if _build_started or time.time() < _next_try:
            return
        _build_started = True
    threading.Thread(target=_build_guarded, name='vehicle-fitment-build', daemon=True).start()


def _build_guarded():
    global _build_started, _next_try
    wait = RETRY_SECONDS
    try:
        try:
            if time.time() - os.path.getmtime(LOCK_PATH) > LOCK_STALE_SECONDS:
                os.remove(LOCK_PATH)
        except OSError:
            pass
        os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            wait = LOCK_STALE_SECONDS   # another process is building; look again soon in case it was killed
            return
        try:
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            build_index()
        finally:
            try:
                os.remove(LOCK_PATH)
            except OSError:
                pass
    except Exception:
        log.exception('vehicle fitment build failed')
    finally:
        _next_try = time.time() + wait     # a failed build is retried on a later page view, not on every one
        _build_started = False


def _api(path, params):
    from siteapp.clientroute import _WHEEL_API_BASE, _WHEEL_API_KEY   # same key/base as the vehicle search
    qs = urllib.parse.urlencode({**params, 'user_key': _WHEEL_API_KEY, 'limit': 500})
    req = urllib.request.Request(f'{_WHEEL_API_BASE}/{path}?{qs}', headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'X-Client-Domain': 'localhost', 'Origin': 'http://localhost'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return {}
            time.sleep(2 * (attempt + 1))
        except Exception:
            time.sleep(2 * (attempt + 1))
    return {}


def _check_years(model):
    """The model's latest year and the year GENERATION_STEP before it (usually the previous generation, often
    on different sizes), both within its year ranges, not before MIN_MODEL_YEAR and not in the future."""
    ranges = []
    for rng in model.get('year_ranges') or []:
        parts = [int(x) for x in re.findall(r'\d{4}', str(rng))]
        if parts:
            ranges.append((min(parts), max(parts)))
    if not ranges:
        return []
    this_year = time.localtime().tm_year
    latest = min(max(hi for _, hi in ranges), this_year)
    years = []
    for y in (latest, latest - GENERATION_STEP):
        if y >= MIN_MODEL_YEAR and any(lo <= y <= hi for lo, hi in ranges) and y not in years:
            years.append(y)
    return years


def _model_sizes(make_slug, model):
    """-> (model_name, {(size_key, is_stock), ...}) over the years _check_years picks."""
    name = model.get('name_en') or model.get('name') or model.get('slug')
    found = set()
    for year in _check_years(model):
        mods = _api('modifications.php', {'make': make_slug, 'model': model['slug'], 'year': year}).get('data') or []
        for mod in [m for m in mods if m.get('slug')][:MODS_PER_MODEL]:
            raw = _api('search/by_model/', {'make': make_slug, 'model': model['slug'], 'year': year,
                                            'modification': mod['slug']})
            for item in raw.get('data') or []:
                for wheel in item.get('wheels') or []:
                    stock = bool(wheel.get('is_stock'))
                    for side in ('front', 'rear'):
                        t = wheel.get(side) or {}
                        w, h, rim = t.get('tire_width'), t.get('tire_aspect_ratio'), t.get('rim_diameter')
                        key = f'{w}-{h}-{int(float(rim))}' if (w and h and rim) else size_key(t.get('tire'))
                        if key:
                            found.add((key, stock))
    return name, found


def _touch_lock():
    try:
        os.utime(LOCK_PATH)
    except OSError:
        pass


def _save(target, data):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, target)


def build_index(only_makes=None, index_path=None):
    """only_makes / index_path: for a quick trial build of a few makes into another file."""
    started = last_save = time.time()
    target = index_path or INDEX_PATH
    before, had_complete = 0, False
    try:
        with open(target, encoding='utf-8') as f:
            old = json.load(f)
        before, had_complete = len(old.get('sizes') or {}), bool(old.get('complete'))
    except (OSError, ValueError):
        pass
    makes = _api('makes.php', {'region': REGION}).get('data') or []
    if only_makes:
        makes = [m for m in makes if m.get('slug') in only_makes]
    make_names = {m['slug']: (m.get('name_en') or m.get('name') or m['slug']) for m in makes if m.get('slug')}
    order = {slug: i for i, slug in enumerate(_POPULAR)}
    sizes, models = {}, 0

    def snapshot(complete):
        return {'built_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'complete': complete, 'region': REGION,
                'models': models, 'makes': make_names, 'sizes': sizes}

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for make_slug in sorted(make_names, key=lambda x: (order.get(x, len(order)), x)):
            _touch_lock()
            found_models = [m for m in _api('models.php', {'make': make_slug, 'region': REGION}).get('data') or []
                            if m.get('slug')]
            for name, found in pool.map(lambda m: _model_sizes(make_slug, m), found_models):
                _touch_lock()
                models += 1
                for key, stock in found:
                    bucket = sizes.setdefault(key, {'stock': [], 'optional': []})['stock' if stock else 'optional']
                    if [make_slug, name] not in bucket:
                        bucket.append([make_slug, name])
                if not had_complete and len(sizes) > before and time.time() - last_save > SAVE_SECONDS:
                    _save(target, snapshot(False))
                    last_save = time.time()
    if not sizes:
        raise RuntimeError('Wheel-API returned no sizes; keeping the previous index')
    if had_complete and not only_makes and len(sizes) < before / 2:      # the API failed for much of the walk
        raise RuntimeError(f'only {len(sizes)} sizes (was {before}); keeping the previous index')
    _save(target, snapshot(True))
    log.info('vehicle fitment index built: %d models, %d sizes in %.0fs', models, len(sizes), time.time() - started)


if __name__ == '__main__':          # manual rebuild: venv/bin/python app/services/vehicle_fitment.py
    import sys
    sys.path.insert(0, os.path.join(_PROJECT_ROOT, 'app'))
    logging.basicConfig(level=logging.INFO)
    _build_guarded()
