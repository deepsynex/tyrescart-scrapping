"""
app/services/payment_config.py - Klever Settings > Payment Gateways storage, in the
`payment_gateway_config` table (Magento core_config_data style: one row per setting).

  path          payment/<gateway>/<group>/<field>     e.g. payment/tabby/tabby_api/secret_key
  scope         'default' (with scope_id 0) for now; the columns are there for website / store view values
  value         TEXT; secret fields are Fernet-encrypted (is_encrypted = 1)

Fields, defaults and validation come from services/payment_gateway_schema.py. Secret fields are
returned masked; reveal() gives one saved key to an Admin who clicks its eye button. Logos are stored as files in static/uploads/payment_logos/.
The encryption key is PAYMENT_CONFIG_KEY from the environment, or instance/payment_config.key
(created on first use, kept out of git). Losing it means the saved keys must be entered again.

This is the store checkout only; the Quick Order Payment pages keep reading .env.quickpay.

  admin_values()               {group_id: {field: value | {'set', 'masked'} for secrets}}
  save(values, clear, user_id) validate, store, return (admin_values, changed paths)
  reveal(group, field)         (path, saved key) of one secret field, for the admin page's eye button
  get(gateway, group, field)   one plain value (decrypted), with the schema default
  credentials(gateway)         {'mode': 'test'|'live', key: value} - the API keys of the chosen API Mode
  public_methods(total, fitting, city, skus)   enabled checkout methods for the cart, no keys
"""
import base64
import hashlib
import os
import re
import threading
import time
import uuid
from decimal import Decimal, InvalidOperation

from cryptography.fernet import Fernet, InvalidToken

from db import get_connection
from services.payment_gateway_schema import GATEWAYS

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KEY_FILE = os.path.join(PROJECT_ROOT, 'instance', 'payment_config.key')
LOGO_DIR = os.path.join(PROJECT_ROOT, 'static', 'uploads', 'payment_logos')
LOGO_URL = '/static/uploads/payment_logos/'
MASK = '••••'
SCOPE, SCOPE_ID = 'default', 0
CACHE_SECONDS = 30

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `payment_gateway_config` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `path` VARCHAR(255) NOT NULL,
  `scope` VARCHAR(16) NOT NULL DEFAULT 'default',
  `scope_id` INT UNSIGNED NOT NULL DEFAULT 0,
  `value` TEXT NULL,
  `is_encrypted` TINYINT(1) NOT NULL DEFAULT 0,
  `updated_by` INT NULL,
  `created_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_payment_gateway_config_path_scope` (`path`, `scope`, `scope_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

# Checkout group of each gateway, and the keys it needs before it can be enabled.
CHECKOUT_GROUP = {'cod': 'cod_checkout', 'stripe': 'stripe_checkout', 'totalpay': 'totalpay_checkout',
                  'tabby': 'tabby_split4', 'tamara': 'tamara_checkout'}
# First title of each method, added to the table once when it has none. Checkout reads the table only.
INITIAL_TITLES = {'cod': 'Cash on Delivery', 'stripe': 'Credit/Debit Card - Online Payment',
                  'totalpay': 'Credit/Debit Card - Online Payment', 'tabby': 'Tabby - Pay in installments',
                  'tamara': 'Tamara - Pay in 4 installments'}
BADGE = {'stripe': 'card', 'totalpay': 'card', 'tabby': 'tabby', 'tamara': 'tamara'}

_key_lock = threading.Lock()
_ready = False
_cache = {'at': 0.0, 'rows': None}


# --------------------------------------------------------------------------- schema helpers

def _groups():
    for g in GATEWAYS:
        for grp in g['groups']:
            yield g, grp


def _field_index():
    """{group_id: (gateway_id, {field_key: field})}"""
    return {grp['id']: (g['id'], {f['key']: f for f in grp['fields']}) for g, grp in _groups()}


def _path(gid, group_id, key):
    return f'payment/{gid}/{group_id}/{key}'


# The API group (with API Mode) of each online gateway, and the keys it needs before it can be enabled.
API_GROUP = {'stripe': 'stripe_api', 'totalpay': 'totalpay_api', 'tabby': 'tabby_api', 'tamara': 'tamara_api'}
REQUIRED = {'stripe': [('secret_key', 'Secret Key')],
            'totalpay': [('merchant_key', 'Merchant Key'), ('password', 'Merchant Password')],
            'tabby': [('secret_key', 'Merchant Secret Key'), ('merchant_code', 'Merchant Code')],
            'tamara': [('merchant_token', 'Merchant Token')]}


def _mode(gid, values):
    grp = API_GROUP.get(gid)
    return 'live' if grp and values.get(grp, {}).get('mode') == 'live' else 'test'


def required_keys(gid, values):
    """[(group_id, field_key, label)] the gateway needs before it can be enabled: the keys of its chosen API Mode."""
    if gid not in REQUIRED:
        return []
    mode = _mode(gid, values)
    return [(API_GROUP[gid], f'{mode}_{key}', f'{mode.title()} {label}') for key, label in REQUIRED[gid]]


# --------------------------------------------------------------------------- encryption

def _fernet():
    env_key = os.getenv('PAYMENT_CONFIG_KEY', '').strip()
    if env_key:
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(env_key.encode()).digest()))
    with _key_lock:
        if not os.path.isfile(KEY_FILE):
            os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
            fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as fh:
                fh.write(Fernet.generate_key().decode())
        with open(KEY_FILE, encoding='utf-8') as fh:
            return Fernet(fh.read().strip().encode())


def _decrypt(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ''   # encrypted with another key: treat as not set


def _mask(plain):
    return '' if not plain else MASK + plain[-4:] if len(plain) > 8 else MASK


# --------------------------------------------------------------------------- table

def ensure_table():
    global _ready
    if _ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_TABLE_SQL)
            cur.executemany('INSERT IGNORE INTO payment_gateway_config (path, scope, scope_id, value) VALUES (%s, %s, %s, %s)',
                            [(_path(gid, CHECKOUT_GROUP[gid], 'title'), SCOPE, SCOPE_ID, title)
                             for gid, title in INITIAL_TITLES.items()])
        conn.commit()
        _ready = True
    finally:
        conn.close()


def _rows():
    """{path: (value, is_encrypted)} for the default scope, cached briefly."""
    if _cache['rows'] is not None and time.time() - _cache['at'] < CACHE_SECONDS:
        return _cache['rows']
    ensure_table()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT path, value, is_encrypted FROM payment_gateway_config WHERE scope = %s AND scope_id = %s',
                        [SCOPE, SCOPE_ID])
            rows = {r['path']: (r['value'], bool(r['is_encrypted'])) for r in cur.fetchall()}
    finally:
        conn.close()
    _cache.update(at=time.time(), rows=rows)
    return rows


def _plain_values():
    """{group_id: {field: plain value}} with schema defaults for anything not saved."""
    rows = _rows()
    out = {}
    for g, grp in _groups():
        out[grp['id']] = {}
        for f in grp['fields']:
            stored = rows.get(_path(g['id'], grp['id'], f['key']))
            if stored is None:
                out[grp['id']][f['key']] = f['default']
            else:
                value, enc = stored
                out[grp['id']][f['key']] = _decrypt(value) if enc and value else (value or '')
    return out


def get(gid, group_id, key):
    return _plain_values().get(group_id, {}).get(key, '')


def title(gid):
    """The method's saved title (Payment Gateways > Title), or '' for an unknown method."""
    if gid not in CHECKOUT_GROUP:
        return ''
    return (_rows().get(_path(gid, CHECKOUT_GROUP[gid], 'title')) or ('', False))[0] or ''


def credentials(gid):
    """The API keys a gateway should use now: {'mode': 'test' | 'live', 'secret_key': ..., ...} (decrypted)."""
    vals = _plain_values()
    grp = API_GROUP.get(gid)
    if not grp:
        return {}
    mode = _mode(gid, vals)
    prefix = mode + '_'
    out = {k[len(prefix):]: v for k, v in vals[grp].items() if k.startswith(prefix)}
    out['mode'] = mode
    return out


# --------------------------------------------------------------------------- admin

def admin_values():
    plain = _plain_values()
    index = _field_index()
    out = {}
    for group_id, vals in plain.items():
        fields = index[group_id][1]
        out[group_id] = {k: ({'set': bool(v), 'masked': _mask(v)} if fields[k]['type'] == 'secret' else v)
                         for k, v in vals.items()}
    return out


def reveal(group_id, key):
    """(setting path, saved key) of one secret field. ValueError when it isn't a secret field or nothing is saved."""
    gid, fields = _field_index().get(str(group_id), (None, {}))
    f = fields.get(str(key))
    if not f or f['type'] != 'secret':
        raise ValueError('Unknown key.')
    value = get(gid, group_id, key)
    if not value:
        raise ValueError(f"{f['label']}: no key is saved.")
    return _path(gid, group_id, key), value


_SVG_BAD = re.compile(r'<script|javascript:|\son\w+\s*=|<foreignObject|<iframe|<embed|<object', re.I)
_IMAGE_SIGS = {'png': b'\x89PNG\r\n\x1a\n', 'jpeg': b'\xff\xd8\xff', 'webp': b'RIFF'}


def _logo_bytes(data_url, max_kb):
    """A data: URL from the admin page -> (bytes, file extension). Raises ValueError for bad images."""
    m = re.match(r'^data:image/(png|jpeg|webp|svg\+xml);base64,([A-Za-z0-9+/=\s]+)$', data_url or '')
    if not m:
        raise ValueError('Payment Logo: use a PNG, JPG, WebP or SVG image.')
    kind = m.group(1)
    raw = base64.b64decode(m.group(2))
    if len(raw) > max_kb * 1024:
        raise ValueError(f'Payment Logo: the image must be {max_kb // 1024} MB or less.')
    if kind == 'svg+xml':
        text = raw.decode('utf-8', errors='ignore')
        if '<svg' not in text or _SVG_BAD.search(text):
            raise ValueError('Payment Logo: this SVG contains scripts or is not an SVG image. Use a PNG instead.')
        ext = 'svg'
    else:
        if not raw.startswith(_IMAGE_SIGS[kind]) or (kind == 'webp' and raw[8:12] != b'WEBP'):
            raise ValueError('Payment Logo: the file is not a valid image.')
        ext = 'jpg' if kind == 'jpeg' else kind
    return raw, ext


def _store_logo(gid, data_url, max_kb):
    """Save a validated logo and return its URL."""
    raw, ext = _logo_bytes(data_url, max_kb)
    os.makedirs(LOGO_DIR, exist_ok=True)
    name = f'{gid}_{uuid.uuid4().hex[:12]}.{ext}'
    with open(os.path.join(LOGO_DIR, name), 'wb') as fh:
        fh.write(raw)
    return LOGO_URL + name


def _clean(f, value, gateway_name):
    """Validated string value for one field (raises ValueError)."""
    label = f"{gateway_name} > {f['label']}"
    value = '' if value is None else str(value).strip()
    t = f['type']
    if f.get('required') and not value:
        raise ValueError(f'{label}: this cannot be empty.')
    if t == 'select':
        if value not in [o[0] for o in f['options']]:
            raise ValueError(f'{label}: choose one of the options.')
    elif t == 'number':
        if value == '':
            if f['default'] != '':
                raise ValueError(f'{label}: enter a number.')
            return ''
        try:
            n = Decimal(value)
        except InvalidOperation:
            raise ValueError(f'{label}: enter a number.')
        if f.get('min') is not None and n < f['min']:
            raise ValueError(f"{label}: must be {f['min']} or more.")
        if f.get('max') is not None and n > f['max']:
            raise ValueError(f"{label}: must be {f['max']} or less.")
        value = str(n.normalize()) if n == n.to_integral() else str(n)
    elif t in ('text', 'secret') and len(value) > 1000:
        raise ValueError(f'{label}: too long.')
    elif t == 'textarea' and len(value) > 5000:
        raise ValueError(f'{label}: too long.')
    return value


def save(values, clear=None, user_id=None):
    """values: {group_id: {field: value}} (secrets: '' keeps the saved key; logos: data: URL for a new
    image, the saved URL to keep it, '' to remove). clear: {group_id: {field: true}} removes a saved secret."""
    values, clear = values or {}, clear or {}
    index = _field_index()
    names = {g['id']: g['name'] for g in GATEWAYS}
    current = _plain_values()
    new_plain = {gid: dict(v) for gid, v in current.items()}
    writes = []   # (path, value or None to delete, encrypted)
    changed = []
    new_logos = []  # (index in writes, gateway, data URL, max kb): written to disk only once every check passed

    # "Remove the saved key" ticks, applied whether or not the group's values were sent too.
    for group_id, keys in clear.items():
        if group_id not in index or not isinstance(keys, dict):
            continue
        gid, fields = index[group_id]
        for key, on in keys.items():
            f = fields.get(key)
            if on and f and f['type'] == 'secret' and current[group_id][key]:
                path = _path(gid, group_id, key)
                writes.append((path, None, False)); new_plain[group_id][key] = ''; changed.append(path)

    for group_id, sent in values.items():
        if group_id not in index or not isinstance(sent, dict):
            continue
        gid, fields = index[group_id]
        for key, raw in sent.items():
            f = fields.get(key)
            if not f:
                continue
            path = _path(gid, group_id, key)
            if f['type'] == 'secret':
                if (clear.get(group_id) or {}).get(key):
                    continue   # removed above
                v = _clean(f, raw, names[gid])
                if v and v != current[group_id][key]:
                    writes.append((path, _fernet().encrypt(v.encode()).decode(), True))
                    new_plain[group_id][key] = v; changed.append(path)
                continue
            if f['type'] == 'image':
                v = '' if raw is None else str(raw).strip()
                if v.startswith('data:'):
                    _logo_bytes(v, f.get('max_kb', 1024))   # validate now, write later
                    new_logos.append((len(writes), gid, v, f.get('max_kb', 1024)))
                    writes.append((path, None, False)); new_plain[group_id][key] = 'pending'; changed.append(path)
                    continue
                if v and not v.startswith(LOGO_URL):
                    raise ValueError(f"{names[gid]} > {f['label']}: upload the image again.")
            else:
                v = _clean(f, raw, names[gid])
            if v != current[group_id][key]:
                writes.append((path, v, False)); new_plain[group_id][key] = v; changed.append(path)

    # Cross-field checks on the result.
    for g in GATEWAYS:
        gid = g['id']
        checkout = new_plain[CHECKOUT_GROUP[gid]]
        lo, hi = checkout.get('min_total', ''), checkout.get('max_total', '')
        if lo and hi and Decimal(lo) > Decimal(hi):
            raise ValueError(f'{g["name"]}: the Minimum Order Total is more than the Maximum Order Total.')
        if checkout.get('enabled') == '1':
            missing = [label for grp_id, key, label in required_keys(gid, new_plain) if not new_plain[grp_id][key]]
            if missing:
                raise ValueError(f'{g["name"]}: add the {", ".join(missing)} before enabling it, or set Enabled to No.')
    cod = new_plain['cod_charges']
    if cod['fee_type'] != 'none' and cod['fee_min'] and cod['fee_max'] and Decimal(cod['fee_min']) > Decimal(cod['fee_max']):
        raise ValueError('Cash on Delivery: the Minimum Fee is more than the Maximum Fee.')

    for i, gid, data_url, max_kb in new_logos:
        writes[i] = (writes[i][0], _store_logo(gid, data_url, max_kb), False)
    if writes:
        ensure_table()
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                for path, value, enc in writes:
                    if value is None:
                        cur.execute('DELETE FROM payment_gateway_config WHERE path = %s AND scope = %s AND scope_id = %s',
                                    [path, SCOPE, SCOPE_ID])
                    else:
                        cur.execute("""INSERT INTO payment_gateway_config (path, scope, scope_id, value, is_encrypted, updated_by)
                                       VALUES (%s, %s, %s, %s, %s, %s)
                                       ON DUPLICATE KEY UPDATE value = VALUES(value), is_encrypted = VALUES(is_encrypted),
                                                               updated_by = VALUES(updated_by)""",
                                    [path, SCOPE, SCOPE_ID, value, int(enc), user_id])
            conn.commit()
        finally:
            conn.close()
        _cache.update(at=0.0, rows=None)
    return admin_values(), changed


# --------------------------------------------------------------------------- storefront

def _num(v):
    try:
        return Decimal(str(v)) if str(v).strip() != '' else None
    except InvalidOperation:
        return None


def cod_fee(total, charges=None):
    """The Cash on Delivery fee (AED, 2 decimals) for an order total, from COD Charges. 0 when there is none."""
    ch = charges or _plain_values()['cod_charges']
    kind = ch.get('fee_type')
    amount = _num(ch.get('fee_amount')) or Decimal('0')
    if kind == 'fixed':
        fee = amount
    elif kind == 'percent' and total is not None:
        fee = Decimal(str(total)) * amount / 100
        lo, hi = _num(ch.get('fee_min')), _num(ch.get('fee_max'))
        if lo is not None:
            fee = max(fee, lo)
        if hi is not None:
            fee = min(fee, hi)
    else:
        return Decimal('0')
    return max(fee, Decimal('0')).quantize(Decimal('0.01'))


def public_methods(total=None, fitting=None, city=None, skus=None):
    """Enabled payment methods for the cart (no keys), best first. Filters by order total (min / max),
    and for Cash on Delivery by the fitting option ('outlet' | 'van' | 'shipping'), city and the cart's SKUs
    (COD Availability > Disable for SKUs). Pay-in-4 methods get 'note': the instalment line under the method."""
    vals = _plain_values()
    cart_skus = {str(x).strip().lower() for x in (skus or []) if str(x).strip()}
    amount = _num(total) if total not in (None, '') else None
    out = []
    for g in GATEWAYS:
        gid = g['id']
        c = vals[CHECKOUT_GROUP[gid]]
        if c.get('enabled') != '1':
            continue
        if any(not vals[grp][key] for grp, key, _ in required_keys(gid, vals)):
            continue
        # The store sells in the UAE only: 'Specific Countries' must include AE.
        if c.get('allow_countries') == 'specific':
            allowed = {x.strip().upper() for x in (c.get('specific_countries') or '').replace(',', '\n').splitlines() if x.strip()}
            if 'AE' not in allowed:
                continue
        lo, hi = _num(c.get('min_total')), _num(c.get('max_total'))
        if amount is not None and ((lo is not None and amount < lo) or (hi is not None and amount > hi)):
            continue
        if gid == 'cod':
            av = vals['cod_availability']
            if fitting in ('outlet', 'van', 'shipping') and av.get(f'for_{fitting}') != '1':
                continue
            if city and av.get('cities') == 'specific':
                allowed = {x.strip().lower() for x in av.get('specific_cities', '').splitlines() if x.strip()}
                if city.strip().lower() not in allowed:
                    continue
            blocked = {x.strip().lower() for x in av.get('disable_skus', '').splitlines() if x.strip()}
            if cart_skus & blocked:
                continue
        method = {'id': gid, 'label': c.get('title') or g['name'], 'badge': BADGE.get(gid, ''),
                  'logo': c.get('logo', ''), 'sort': int(_num(c.get('sort_order')) or 0),
                  'instructions': c.get('instructions', '') if gid == 'cod' else '', 'fee': 0.0, 'fee_label': '',
                  'note': ''}
        if gid in ('tabby', 'tamara') and amount:
            quarter = (amount / 4).quantize(Decimal('0.01'))
            method['note'] = f'4 interest-free payments of AED {quarter:,.2f}. No fees.'
            if gid == 'tabby':
                method['description'] = c.get('description_type') or 'promocard'   # promocard | text | none
                method['theme'] = 'default' if c.get('checkout_bg') == '1' else 'black'
                if method['description'] == 'none':
                    method['note'] = ''
        if gid == 'cod':
            fee = cod_fee(amount, vals['cod_charges'])
            if fee:
                method.update(fee=float(fee), fee_label=vals['cod_charges'].get('fee_label') or 'COD fee')
        out.append(method)
    out.sort(key=lambda m: (m['sort'], m['id']))
    return out
