"""
app/models/customer.py - Storefront customer accounts (separate from admin_users).

Tables (created on first use):
  customers                     one row per account; password_hash is NULL for Google-only accounts
  customer_password_resets      single-use reset tokens, stored as SHA-256 hashes, 30 minute TTL
  customer_addresses            the address book; customers.default_billing_id / default_shipping_id point into it
                                (the default billing address is also copied onto the customers row)
Logins are recorded in the existing customer_login_log table.
"""
import hashlib
import secrets
from datetime import datetime, timedelta

import bcrypt

from db import get_connection

RESET_TTL_MINUTES = 30

_CUSTOMERS_SQL = """
CREATE TABLE IF NOT EXISTS `customers` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `email` VARCHAR(255) NOT NULL,
  `password_hash` VARCHAR(255) NULL,
  `first_name` VARCHAR(100) NOT NULL DEFAULT '',
  `last_name` VARCHAR(100) NOT NULL DEFAULT '',
  `phone` VARCHAR(30) NULL,
  `street` VARCHAR(255) NULL,
  `city` VARCHAR(60) NULL,
  `state` VARCHAR(100) NULL,
  `country` VARCHAR(2) NULL,
  `newsletter` TINYINT(1) NOT NULL DEFAULT 0,
  `google_sub` VARCHAR(64) NULL,
  `is_active` TINYINT(1) NOT NULL DEFAULT 1,
  `last_login_at` DATETIME NULL,
  `created_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_customers_email` (`email`),
  UNIQUE KEY `uq_customers_google_sub` (`google_sub`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
_RESETS_SQL = """
CREATE TABLE IF NOT EXISTS `customer_password_resets` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `customer_id` BIGINT UNSIGNED NOT NULL,
  `token_hash` CHAR(64) NOT NULL,
  `expires_at` DATETIME NOT NULL,
  `used_at` DATETIME NULL,
  `created_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_customer_password_resets_token` (`token_hash`),
  KEY `idx_customer_password_resets_customer` (`customer_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
_ADDRESSES_SQL = """
CREATE TABLE IF NOT EXISTS `customer_addresses` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  `customer_id` BIGINT UNSIGNED NOT NULL,
  `first_name` VARCHAR(100) NOT NULL DEFAULT '',
  `last_name` VARCHAR(100) NOT NULL DEFAULT '',
  `company` VARCHAR(255) NULL,
  `phone` VARCHAR(30) NOT NULL DEFAULT '',
  `street` VARCHAR(255) NOT NULL DEFAULT '',
  `city` VARCHAR(60) NOT NULL DEFAULT '',
  `state` VARCHAR(100) NOT NULL DEFAULT '',
  `country` VARCHAR(2) NOT NULL DEFAULT 'AE',
  `created_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY `idx_customer_addresses_customer` (`customer_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""
ADDRESS_FIELDS = ('first_name', 'last_name', 'company', 'phone', 'street', 'city', 'state', 'country')
MAX_ADDRESSES = 50
_ready = False
PUBLIC_FIELDS = ('id', 'email', 'first_name', 'last_name', 'phone', 'street', 'city', 'state', 'country')
# Columns added after the table first shipped: created on existing tables too.
_ADDED_COLUMNS = (('street', "VARCHAR(255) NULL AFTER `phone`"), ('state', "VARCHAR(100) NULL AFTER `city`"),
                  ('country', "VARCHAR(2) NULL AFTER `state`"), ('newsletter', "TINYINT(1) NOT NULL DEFAULT 0 AFTER `country`"),
                  ('default_billing_id', "BIGINT UNSIGNED NULL AFTER `newsletter`"),
                  ('default_shipping_id', "BIGINT UNSIGNED NULL AFTER `default_billing_id`"))


def _ensure():
    global _ready
    if _ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(_CUSTOMERS_SQL)
            cur.execute(_RESETS_SQL)
            cur.execute(_ADDRESSES_SQL)
            cur.execute("""SELECT COLUMN_NAME AS c FROM information_schema.COLUMNS
                           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'customers'""")
            have = {r['c'] for r in cur.fetchall()}
            for col, ddl in _ADDED_COLUMNS:
                if col not in have:
                    cur.execute(f'ALTER TABLE customers ADD COLUMN `{col}` {ddl}')
        conn.commit()
        _ready = True
    finally:
        conn.close()


def _run(sql, params=None, fetch=None):
    _ensure()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params or [])
            out = cur.fetchone() if fetch == 'one' else cur.fetchall() if fetch == 'all' else cur.lastrowid
        conn.commit()
        return out
    finally:
        conn.close()


def norm_email(email):
    return str(email or '').strip().lower()


def hash_password(plain):
    return bcrypt.hashpw(plain.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def check_password(plain, hashed):
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode('utf-8'), hashed.encode('utf-8'))
    except ValueError:
        return False


def public(row):
    """What the storefront may see about a customer (never the password hash)."""
    if not row:
        return None
    out = {k: row.get(k) or '' for k in PUBLIC_FIELDS}
    out['id'] = row['id']
    out['has_password'] = bool(row.get('password_hash'))
    out['google'] = bool(row.get('google_sub'))
    out['newsletter'] = bool(row.get('newsletter'))
    return out


def get(customer_id):
    return _run('SELECT * FROM customers WHERE id = %s AND is_active = 1', [int(customer_id)], fetch='one')


def get_by_email(email):
    return _run('SELECT * FROM customers WHERE email = %s', [norm_email(email)], fetch='one')


def get_by_google(sub):
    return _run('SELECT * FROM customers WHERE google_sub = %s', [str(sub)], fetch='one')


def create(email, password=None, first_name='', last_name='', phone=None, city=None, google_sub=None,
           street=None, state=None, country=None, newsletter=False):
    new_id = _run("""INSERT INTO customers (email, password_hash, first_name, last_name, phone, street, city, state,
                                            country, newsletter, google_sub)
                     VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                  [norm_email(email), hash_password(password) if password else None, first_name.strip(),
                   last_name.strip(), phone or None, street or None, city or None, state or None,
                   country or None, int(bool(newsletter)), google_sub])
    return get(new_id)


def link_google(customer_id, sub):
    _run('UPDATE customers SET google_sub = %s WHERE id = %s', [str(sub), int(customer_id)])


def save_profile(customer_id, **fields):
    """Set any of first_name, last_name, phone, street, city, state, country, newsletter (empty values allowed)."""
    allowed = ('first_name', 'last_name', 'phone', 'street', 'city', 'state', 'country', 'newsletter')
    vals = {k: (int(bool(v)) if k == 'newsletter' else (str(v).strip() if v is not None else None))
            for k, v in fields.items() if k in allowed}
    if not vals:
        return
    sets = ', '.join(f'`{k}` = %s' for k in vals)
    _run(f'UPDATE customers SET {sets} WHERE id = %s', list(vals.values()) + [int(customer_id)])


def update_profile(customer_id, **fields):
    """Fill in name / phone / city (e.g. from the checkout form); only the given non-empty fields."""
    allowed = {k: str(v).strip() for k, v in fields.items() if k in ('first_name', 'last_name', 'phone', 'city') and v}
    if not allowed:
        return
    sets = ', '.join(f'{k} = %s' for k in allowed)
    _run(f'UPDATE customers SET {sets} WHERE id = %s', list(allowed.values()) + [int(customer_id)])


def record_login(customer_id, ip=None, user_agent=None):
    _run('UPDATE customers SET last_login_at = NOW() WHERE id = %s', [int(customer_id)])
    try:
        _run("""INSERT INTO customer_login_log (user_id, ip_address, user_agent, logged_in_at, created_at)
                VALUES (%s, %s, %s, NOW(), NOW())""", [int(customer_id), (ip or '')[:45], (user_agent or '')[:500]])
    except Exception:
        pass  # the log is best-effort


def set_email(customer_id, email):
    _run('UPDATE customers SET email = %s WHERE id = %s', [norm_email(email), int(customer_id)])


def set_password(customer_id, password):
    _run('UPDATE customers SET password_hash = %s WHERE id = %s', [hash_password(password), int(customer_id)])


def create_reset_token(customer_id):
    """A single-use reset token; only its SHA-256 hash is stored. Older unused tokens are retired."""
    token = secrets.token_urlsafe(32)
    _run('UPDATE customer_password_resets SET used_at = NOW() WHERE customer_id = %s AND used_at IS NULL', [int(customer_id)])
    _run('INSERT INTO customer_password_resets (customer_id, token_hash, expires_at) VALUES (%s, %s, %s)',
         [int(customer_id), hashlib.sha256(token.encode()).hexdigest(),
          datetime.now() + timedelta(minutes=RESET_TTL_MINUTES)])
    return token


def customer_for_reset_token(token):
    row = _run("""SELECT customer_id FROM customer_password_resets
                  WHERE token_hash = %s AND used_at IS NULL AND expires_at > %s""",
               [hashlib.sha256(str(token or '').encode()).hexdigest(), datetime.now()], fetch='one')
    return get(row['customer_id']) if row else None


def consume_reset_token(token):
    _run('UPDATE customer_password_resets SET used_at = NOW() WHERE token_hash = %s',
         [hashlib.sha256(str(token or '').encode()).hexdigest()])


# ---------------------------------------------------------------------------- address book

def _address_row(a, row):
    out = {k: a.get(k) or '' for k in ADDRESS_FIELDS}
    out['id'] = a['id']
    out['default_billing'] = a['id'] == row.get('default_billing_id')
    out['default_shipping'] = a['id'] == row.get('default_shipping_id')
    return out


def addresses(customer_id):
    """All addresses of a customer, defaults flagged. An address saved on the account before the address book
    existed (registration form) becomes the first entry, default for billing and shipping."""
    row = get(customer_id)
    if not row:
        return []
    rows = _run('SELECT * FROM customer_addresses WHERE customer_id = %s ORDER BY id DESC', [row['id']], fetch='all')
    if not rows and row.get('street'):
        new_id = _run("""INSERT INTO customer_addresses (customer_id, first_name, last_name, phone, street, city, state, country)
                         VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                      [row['id'], row['first_name'], row['last_name'], row.get('phone') or '', row['street'],
                       row.get('city') or '', row.get('state') or '', row.get('country') or 'AE'])
        _run('UPDATE customers SET default_billing_id = %s, default_shipping_id = %s WHERE id = %s', [new_id, new_id, row['id']])
        return addresses(customer_id)
    return [_address_row(a, row) for a in rows]


def get_address(customer_id, address_id):
    return _run('SELECT * FROM customer_addresses WHERE id = %s AND customer_id = %s',
                [int(address_id), int(customer_id)], fetch='one')


def count_addresses(customer_id):
    return _run('SELECT COUNT(*) AS n FROM customer_addresses WHERE customer_id = %s', [int(customer_id)], fetch='one')['n']


def _sync_billing(customer_id):
    """Keep the customers row's phone / street / city / state / country equal to the default billing address."""
    row = get(customer_id)
    a = get_address(customer_id, row['default_billing_id']) if row and row.get('default_billing_id') else None
    if a:
        save_profile(customer_id, phone=a['phone'], street=a['street'], city=a['city'], state=a['state'], country=a['country'])


def save_address(customer_id, fields, address_id=None, default_billing=False, default_shipping=False):
    """Add (address_id None) or update an address; returns its id. The first address becomes both defaults."""
    vals = {k: str(fields.get(k) or '').strip() for k in ADDRESS_FIELDS}
    vals['company'] = vals['company'] or None
    if address_id:
        sets = ', '.join(f'`{k}` = %s' for k in vals)
        _run(f'UPDATE customer_addresses SET {sets} WHERE id = %s AND customer_id = %s',
             list(vals.values()) + [int(address_id), int(customer_id)])
    else:
        address_id = _run(f"INSERT INTO customer_addresses (customer_id, {', '.join(vals)}) VALUES (%s{', %s' * len(vals)})",
                          [int(customer_id)] + list(vals.values()))
    row = get(customer_id)
    if default_billing or not row.get('default_billing_id'):
        _run('UPDATE customers SET default_billing_id = %s WHERE id = %s', [int(address_id), int(customer_id)])
    if default_shipping or not row.get('default_shipping_id'):
        _run('UPDATE customers SET default_shipping_id = %s WHERE id = %s', [int(address_id), int(customer_id)])
    _sync_billing(customer_id)
    return int(address_id)


def delete_address(customer_id, address_id):
    _run('DELETE FROM customer_addresses WHERE id = %s AND customer_id = %s', [int(address_id), int(customer_id)])
