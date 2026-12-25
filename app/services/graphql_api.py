"""
app/services/graphql_api.py - Read-only GraphQL API for partners (POST /graphql, route in siteapp/graphql_routes.py).

First user: the AI Robot of crm.tyresvision.com, which used the Tyrescart (Magento) GraphQL before. Query, argument
and field names follow that API so the robot needs few changes:
    products(search, filter, sort, pageSize, currentPage)        -> the products table (active, visible)
    kleverVehicleMakes / Models / Years / Modifications          -> the vehicle source of the site's own car search

Login (.env): GRAPHQL_API_USER + GRAPHQL_API_PASSWORD (HTTP Basic) and / or GRAPHQL_API_KEY (X-Klever-Api-Key header).
Either one is enough; with none set the API is off. Guide for partners: tyresvision_graphql_api.md
"""
import base64
import binascii
import hmac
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

from graphql import GraphQLError, build_schema, execute_sync, parse, validate
from graphql.error import GraphQLSyntaxError

from db import get_connection
from services import seo_builder

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200
MAX_TOKENS = 2000            # of one query; the robot's queries are well under 200
VEHICLE_CACHE_SECONDS = 24 * 3600
VEHICLE_TIMEOUT = 7          # seconds; the robot itself gives up after 10

SCHEMA = build_schema('''
"""Values are compared without upper / lower case."""
input FilterEqualTypeInput { eq: String, in: [String] }
input FilterRangeTypeInput { from: String, to: String }

input ProductAttributeFilterInput {
  "Tyre width, e.g. 245"
  width: FilterEqualTypeInput
  "Aspect ratio (profile), e.g. 40"
  height: FilterEqualTypeInput
  "Rim size, e.g. 18"
  rim: FilterEqualTypeInput
  "Brand name, e.g. Michelin"
  brand: FilterEqualTypeInput
  "Budget, Quality or Premium"
  tyres_category: FilterEqualTypeInput
  "Production year, e.g. 2026"
  year: FilterEqualTypeInput
  sku: FilterEqualTypeInput
  url_key: FilterEqualTypeInput
  "Price per tyre in AED"
  price: FilterRangeTypeInput
}

enum SortEnum { ASC DESC }
input ProductAttributeSortInput { price: SortEnum, name: SortEnum }

enum ProductStockStatus { IN_STOCK OUT_OF_STOCK }

type Money { value: Float, currency: String }
type ProductDiscount { amount_off: Float, percent_off: Float }
type ProductPrice { regular_price: Money!, final_price: Money!, discount: ProductDiscount }
type PriceRange { minimum_price: ProductPrice! }

type Product {
  id: Int
  sku: String
  name: String
  url_key: String
  "Full link of the product page on the live site"
  url: String
  stock_status: ProductStockStatus
  "Prices are per tyre in AED, fully fitted: VAT and fitting included"
  price_range: PriceRange!
  brand: String
  "e.g. 245/40 R18"
  tyre_size: String
  tyres_category: String
  year: Int
  "Promotion on this tyre, e.g. Buy 3 Get 1 Free; not taken off final_price"
  offer: String
}

type SearchResultPageInfo { current_page: Int, page_size: Int, total_pages: Int }
type Products { items: [Product], total_count: Int, page_info: SearchResultPageInfo }

type KleverVehicleOption { name: String, slug: String }
type KleverVehicleOptions { data: [KleverVehicleOption] }
type KleverWheel {
  "Size with load / speed index, e.g. 235/45R18 94V; empty for the rear when it is the same as the front"
  tire_full: String
  "Size only, e.g. 235/45R18"
  tire: String
}
"One row for each wheel size of each engine variant; factory sizes (is_stock) come first"
type KleverVehicleModification {
  name: String
  trim: String
  slug: String
  is_stock: Boolean
  front_wheel: KleverWheel
  rear_wheel: KleverWheel
}
type KleverVehicleModifications { data: [KleverVehicleModification] }

type Query {
  products(search: String, filter: ProductAttributeFilterInput, sort: ProductAttributeSortInput,
           pageSize: Int = 20, currentPage: Int = 1): Products
  kleverVehicleMakes: KleverVehicleOptions
  kleverVehicleModels(make: String!): KleverVehicleOptions
  kleverVehicleYears(make: String!, model: String!): KleverVehicleOptions
  kleverVehicleModifications(make: String!, model: String!, year: Int!): KleverVehicleModifications
}
''')


# ── Login ────────────────────────────────────────────────────────────────────
def _env(name):
    return (os.environ.get(name) or '').strip()


def is_configured():
    return bool(_env('GRAPHQL_API_KEY') or (_env('GRAPHQL_API_USER') and _env('GRAPHQL_API_PASSWORD')))


def _same(given, expected):
    return bool(expected) and hmac.compare_digest((given or '').encode('utf-8'), expected.encode('utf-8'))


def is_authorized(headers):
    if _same(headers.get('X-Klever-Api-Key'), _env('GRAPHQL_API_KEY')):
        return True
    scheme, _, value = (headers.get('Authorization') or '').partition(' ')
    user, password = _env('GRAPHQL_API_USER'), _env('GRAPHQL_API_PASSWORD')
    if scheme.lower() != 'basic' or not user or not password:
        return False
    try:
        given = base64.b64decode(value.strip(), validate=True).decode('utf-8')
    except (binascii.Error, UnicodeDecodeError):
        return False
    return _same(given, f'{user}:{password}')


# ── Products ─────────────────────────────────────────────────────────────────
# Width / height / rim from tire_size_label: '245/40 R18', '235/65 R16C', '195 R14C', '35X/12.5 R20'
_LABEL = "UPPER(TRIM(p.tire_size_label))"
_SIZE_SQL = {
    'width': f"TRIM(TRAILING 'X' FROM SUBSTRING_INDEX(SUBSTRING_INDEX({_LABEL}, '/', 1), ' ', 1))",
    'height': f"IF({_LABEL} LIKE '%%/%%', SUBSTRING_INDEX(SUBSTRING_INDEX({_LABEL}, '/', -1), ' ', 1), '')",
    'rim': f"TRIM(TRAILING 'C' FROM SUBSTRING_INDEX({_LABEL}, 'R', -1))",
}
_FILTER_SQL = {
    **_SIZE_SQL,
    'brand': 'b.name',
    'tyres_category': 'p.tyres_category',
    'year': 'CAST(p.year AS CHAR)',
    'sku': 'p.sku',
    'url_key': 'p.slug',
}
# A size inside the search text: 245/40 R18, 245/40R18, 245/40ZR18, 245-40-18, 195 R14C
_SEARCH_SIZE = re.compile(
    r'(?<![\w.])(\d{2,3})X?\s*[/-]\s*(\d{2,3}(?:\.\d+)?)\s*(?:Z?R\s*|[\s/-]\s*)(\d{2}(?:\.\d+)?)C?(?![\w.])', re.IGNORECASE)
_SEARCH_SIZE_NO_HEIGHT = re.compile(r'(?<![\w./-])(\d{3})\s*R\s*(\d{2})C?(?![\w.])', re.IGNORECASE)


def _clean_value(field, value):
    value = str(value).strip()
    if field in ('width', 'rim'):
        value = value.upper().strip('RXC ')
    return value


def _like(text):
    return '%' + text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def _search_clauses(search):
    """A tyre size in the text must match exactly; every other word must be in the product name (or be its SKU)."""
    where, args = [], []
    text = (search or '').strip()
    m = _SEARCH_SIZE.search(text)
    if m:
        size = {'width': m.group(1), 'height': m.group(2), 'rim': m.group(3)}
    else:
        m = _SEARCH_SIZE_NO_HEIGHT.search(text)
        size = {'width': m.group(1), 'height': '', 'rim': m.group(2)} if m else {}
    for field, value in size.items():
        where.append(f'{_SIZE_SQL[field]} = %s')
        args.append(value)
    if m:
        text = text[:m.start()] + ' ' + text[m.end():]
    for word in text.split()[:12]:
        where.append('(p.display_name LIKE %s OR p.sku = %s)')
        args += [_like(word), word]
    return where, args


def _filter_clauses(filters):
    where, args = [], []
    for field, cond in (filters or {}).items():
        if not cond:
            continue
        if field == 'price':
            for key, op in (('from', '>='), ('to', '<=')):
                if cond.get(key) not in (None, ''):
                    try:
                        amount = float(cond[key])
                    except ValueError:
                        raise GraphQLError(f'price.{key} must be a number.')
                    where.append(f'p.price {op} %s')
                    args.append(amount)
            continue
        for values in ([cond['eq']] if cond.get('eq') is not None else None, cond.get('in')):
            if values is None:
                continue
            values = [_clean_value(field, v) for v in values if v is not None]
            if not values:
                where.append('1 = 0')
                continue
            where.append(f"{_FILTER_SQL[field]} IN ({', '.join(['%s'] * len(values))})")
            args += values
    return where, args


def _order_by(sort):
    parts = [f"{ {'price': 'p.price', 'name': 'p.display_name'}[k]} {v}" for k, v in (sort or {}).items() if v]
    return ', '.join(parts or ['p.price ASC']) + ', p.id ASC'


def _offer(attrs):
    try:
        attrs = json.loads(attrs) if isinstance(attrs, str) else (attrs or {})
    except ValueError:
        attrs = {}
    text = str(attrs.get('offers') or attrs.get('promotion') or attrs.get('badge') or '').strip()
    return None if text.lower() in ('', 'none', '0', 'null', 'no') else text


def _product(row):
    final = float(row['price'] or 0)
    # The site charges `price`; list_price is only the crossed-out price when it is higher.
    regular = float(row['list_price'] or 0)
    regular = regular if regular > final else final
    currency = row['currency'] or 'AED'
    off = round(regular - final, 2)
    return {
        'id': row['id'], 'sku': row['sku'], 'name': row['display_name'], 'url_key': row['slug'],
        'url': f"{seo_builder.SITE_URL}/tyres/{row['slug']}",
        'stock_status': 'IN_STOCK' if row['stock_status'] == 'in_stock' else 'OUT_OF_STOCK',
        'price_range': {'minimum_price': {
            'regular_price': {'value': round(regular, 2), 'currency': currency},
            'final_price': {'value': round(final, 2), 'currency': currency},
            'discount': {'amount_off': off, 'percent_off': round(off * 100 / regular, 2) if regular else 0},
        }},
        'brand': row['brand_name'], 'tyre_size': row['tire_size_label'], 'tyres_category': row['tyres_category'],
        'year': int(row['year']) if row['year'] else None, 'offer': _offer(row['attributes_json']),
    }


def _resolve_products(_root, _info, search=None, filter=None, sort=None, pageSize=DEFAULT_PAGE_SIZE, currentPage=1):
    if not (search or '').strip() and not filter:
        raise GraphQLError("'search' or 'filter' input argument is required.")      # as Magento does
    if (pageSize or 0) < 1:
        raise GraphQLError('pageSize value must be greater than 0.')
    if (currentPage or 0) < 1:
        raise GraphQLError('currentPage value must be greater than 0.')
    size = min(pageSize, MAX_PAGE_SIZE)

    where = ['p.deleted_at IS NULL', "p.status = 'active'", "p.visibility = 'visible'", 'p.website_id = 1']
    args = []
    for clauses, values in (_search_clauses(search), _filter_clauses(filter)):
        where += clauses
        args += values
    source = f"FROM products p LEFT JOIN brands b ON b.id = p.brand_id WHERE {' AND '.join(where)}"
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # always with args (also an empty tuple): the %% in _SIZE_SQL becomes % only then
            cur.execute(f'SELECT COUNT(*) AS n {source}', tuple(args))
            total = cur.fetchone()['n']
            cur.execute(f"""SELECT p.id, p.sku, p.display_name, p.slug, p.price, p.list_price, p.currency, p.stock_status,
                                   p.tire_size_label, p.tyres_category, p.year, p.attributes_json, b.name AS brand_name
                            {source} ORDER BY {_order_by(sort)} LIMIT %s OFFSET %s""",
                        tuple(args) + (size, (currentPage - 1) * size))
            rows = cur.fetchall()
    finally:
        conn.close()
    return {'items': [_product(r) for r in rows], 'total_count': total,
            'page_info': {'current_page': currentPage, 'page_size': size, 'total_pages': -(-total // size)}}


# ── Vehicles (same source as the site's car search, siteapp/clientroute.py) ──
_vehicle_cache = {}
_vehicle_lock = threading.Lock()


def _vehicle_get(path, **params):
    """The rows of one vehicle request, cached for a day. An unknown car gives []; a source that is down gives an error."""
    from siteapp.clientroute import _WHEEL_API_BASE, _WHEEL_API_KEY
    cache_key = (path, tuple(sorted(params.items())))
    hit = _vehicle_cache.get(cache_key)
    if hit and time.time() - hit[0] < VEHICLE_CACHE_SECONDS:
        return hit[1]
    query = urllib.parse.urlencode({**params, 'user_key': _WHEEL_API_KEY, 'limit': 500})
    req = urllib.request.Request(f'{_WHEEL_API_BASE}/{path}?{query}', headers={
        'User-Agent': 'Mozilla/5.0', 'X-Client-Domain': 'localhost', 'Origin': 'http://localhost'})
    try:
        with urllib.request.urlopen(req, timeout=VEHICLE_TIMEOUT) as resp:
            rows = json.loads(resp.read().decode('utf-8')).get('data') or []
    except urllib.error.HTTPError as e:
        if e.code not in (400, 404):
            logger.warning('graphql vehicle source %s: HTTP %s', path, e.code)
            raise GraphQLError('Vehicle data is temporarily unavailable. Please try again.')
        rows = []
    except (OSError, ValueError) as e:
        logger.warning('graphql vehicle source %s: %s', path, type(e).__name__)
        raise GraphQLError('Vehicle data is temporarily unavailable. Please try again.')
    with _vehicle_lock:
        if len(_vehicle_cache) > 5000:
            _vehicle_cache.clear()
        _vehicle_cache[cache_key] = (time.time(), rows)
    return rows


def _slug(value):
    return (value or '').strip().lower()


def _options(rows):
    return {'data': [{'name': str(r.get('name_en') or r.get('name') or r.get('slug')), 'slug': str(r.get('slug'))}
                     for r in rows if r.get('slug')]}


def _resolve_makes(_root, _info):
    return _options(_vehicle_get('makes.php', region='medm'))


def _resolve_models(_root, _info, make):
    return _options(_vehicle_get('models.php', make=_slug(make), region='medm'))


def _resolve_years(_root, _info, make, model):
    return _options(_vehicle_get('years.php', make=_slug(make), model=_slug(model)))


def _wheel(side):
    side = side or {}
    return {'tire_full': side.get('tire_full') or side.get('tire') or '', 'tire': side.get('tire') or ''}


def _resolve_modifications(_root, _info, make, model, year):
    car = {'make': _slug(make), 'model': _slug(model), 'year': year}
    variants = [v for v in _vehicle_get('modifications.php', **car) if v.get('slug')]
    if not variants:
        return {'data': []}
    with ThreadPoolExecutor(max_workers=6) as pool:
        found = list(pool.map(lambda v: _vehicle_get('search/by_model/', modification=v['slug'], **car), variants))
    rows = []
    for variant, items in zip(variants, found):
        for item in items:
            for wheel in item.get('wheels') or []:
                front = _wheel(wheel.get('front'))
                if front['tire_full']:
                    rows.append({'name': variant.get('name'), 'trim': variant.get('trim') or variant.get('name'),
                                 'slug': variant['slug'], 'is_stock': bool(wheel.get('is_stock')),
                                 'front_wheel': front, 'rear_wheel': _wheel(wheel.get('rear'))})
    rows.sort(key=lambda r: not r['is_stock'])
    return {'data': rows}


for _name, _resolver in {
    'products': _resolve_products,
    'kleverVehicleMakes': _resolve_makes,
    'kleverVehicleModels': _resolve_models,
    'kleverVehicleYears': _resolve_years,
    'kleverVehicleModifications': _resolve_modifications,
}.items():
    SCHEMA.query_type.fields[_name].resolve = _resolver


# ── Execution ────────────────────────────────────────────────────────────────
def _public_error(error):
    """Our own messages go out; an unexpected error is logged and hidden."""
    original = error.original_error
    if original is not None and not isinstance(original, GraphQLError):
        logger.error('graphql: %s', original, exc_info=original)
        return {'message': 'Internal server error', 'path': error.path}
    return error.formatted


def run(query, variables=None, operation_name=None):
    """-> the response body {'data': ..., 'errors': [...]}"""
    try:
        document = parse(query, max_tokens=MAX_TOKENS)
    except GraphQLSyntaxError as e:
        return {'errors': [e.formatted]}
    errors = validate(SCHEMA, document)
    if errors:
        return {'errors': [e.formatted for e in errors]}
    result = execute_sync(SCHEMA, document, variable_values=variables, operation_name=operation_name)
    body = {'data': result.data}
    if result.errors:
        body['errors'] = [_public_error(e) for e in result.errors]
    return body
