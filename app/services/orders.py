"""
app/services/orders.py - Storefront orders: placing an order from the cart, and reading orders back for
My Account, the order success page and VisionAdmin > Sales > Orders.

Tables (they already existed, empty, from the original schema; columns this feature needs are added on
first use, see _ADDED_COLUMNS):
  orders                one row per order. user_id is the storefront customer (customers.id), NULL for a guest;
                        guest_email / guest_phone always hold the checkout contact details.
  order_items           one row per cart line: unit price, qty, line subtotal after the product's offer.
  order_status_history  the order's status changes, with comments.

Prices are never taken from the browser: every line is priced from the products table (price + the offer in
attributes_json, the same rule as client.js calculateSetPrice / clientroute._format_product_for_client).
Prices already include 5% VAT; tax_amount = total - total / 1.05.
Payment: Cash on Delivery, or an online gateway (Tamara, Tabby, Stripe, TotalPay: services/online_payments.py).
An online order is saved unpaid (payment_status 'pending') and only becomes a real order once the gateway
confirms the payment (mark_paid); a cancelled / declined payment cancels it (mark_payment_failed).
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

import pymysql

from db import get_connection
from services import payment_config, shipping_methods

logger = logging.getLogger(__name__)

UAE_TZ = timezone(timedelta(hours=4))
CENT = Decimal('0.01')
MAX_QTY = 20
MAX_LINES = 20
VAT_RATE = Decimal('1.05')
CITIES = ['Abu Dhabi', 'Dubai', 'Sharjah', 'Ajman', 'Umm Al Quwain', 'Ras Al Khaimah', 'Fujairah', 'Al Ain']
# Fitting time slots offered in the cart (also served by /api/store-locator).
from services import fitting_schedule
TIME_SLOTS = fitting_schedule.TIME_SLOTS   # the dates / slots each outlet / van offers: services/fitting_schedule.py
STATUSES = ['pending', 'confirmed', 'processing', 'shipped', 'delivered', 'cancelled', 'refunded']
STATUS_LABELS = {'pending': 'Pending', 'confirmed': 'Confirmed', 'processing': 'Processing', 'shipped': 'Shipped',
                 'delivered': 'Delivered', 'cancelled': 'Cancelled', 'refunded': 'Refunded'}
GATEWAY_NAMES = {'cod': 'Cash on Delivery', 'tamara': 'Tamara', 'tabby': 'Tabby', 'stripe': 'Stripe', 'totalpay': 'TotalPay'}
ONLINE = {'tamara', 'tabby', 'stripe', 'totalpay'}   # online gateways (services/online_payments.py)
INSTALMENT_METHODS = {'tamara', 'tabby'}
FITTING_LABELS = {'outlet': 'Install at Outlet', 'van': 'Mobile Van Service', 'shipping': 'Delivery - Without Fitment'}

_ADDED_COLUMNS = {
    'orders': (
        ('fitting_type', "VARCHAR(20) NULL AFTER `delivery_type`"),
        # Magento's shipping code / title for the fitting choice (services/shipping_methods.py), as on Tyrescart
        ('shipping_method', "VARCHAR(100) NULL AFTER `fitting_type`"),
        ('shipping_description', "VARCHAR(255) NULL AFTER `shipping_method`"),
        ('fitting_partner_json', "JSON NULL AFTER `pickup_store_id`"),
        ('vehicle_json', "JSON NULL AFTER `shipping_address_json`"),
        ('payment_fee', "DECIMAL(10,3) NOT NULL DEFAULT 0.000 AFTER `shipping_amount`"),
        ('payment_fee_label', "VARCHAR(100) NULL AFTER `payment_fee`"),
        ('request_key', "VARCHAR(64) NULL AFTER `order_number`"),
        ('placed_ip', "VARCHAR(45) NULL AFTER `notes`"),
        ('payment_reference', "VARCHAR(100) NULL AFTER `payment_method`"),   # the gateway's order id
        ('payment_url', "VARCHAR(500) NULL AFTER `payment_reference`"),      # where the customer pays
        # Sent to Tyrescart's GraphQL (services/tyrescart_orders.py): sending / sent / failed, its order number
        ('tyrescart_status', "VARCHAR(20) NULL AFTER `payment_url`"),
        ('tyrescart_order_number', "VARCHAR(40) NULL AFTER `tyrescart_status`"),
        ('tyrescart_error', "VARCHAR(1000) NULL AFTER `tyrescart_order_number`"),
        ('tyrescart_synced_at', "DATETIME NULL AFTER `tyrescart_error`"),
    ),
    'order_items': (
        ('offer_label', "VARCHAR(100) NULL AFTER `subtotal`"),
        ('discount_amount', "DECIMAL(10,3) NOT NULL DEFAULT 0.000 AFTER `offer_label`"),
    ),
}
_ready = False


class OrderError(Exception):
    """A problem the customer can fix. field: the checkout field; code: e.g. 'cart_changed'; extra: more JSON."""

    def __init__(self, message, field=None, code=None, status=400, **extra):
        super().__init__(message)
        self.message, self.field, self.code, self.status, self.extra = message, field, code, status, extra


def _ensure():
    global _ready
    if _ready:
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            for table, cols in _ADDED_COLUMNS.items():
                cur.execute("""SELECT COLUMN_NAME AS c FROM information_schema.COLUMNS
                               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s""", [table])
                have = {r['c'] for r in cur.fetchall()}
                for col, ddl in cols:
                    if col not in have:
                        cur.execute(f'ALTER TABLE `{table}` ADD COLUMN `{col}` {ddl}')
            # Unique, so two Place order requests with the same key can never both be saved (NULLs don't clash).
            cur.execute("""SELECT NON_UNIQUE AS nu FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE()
                           AND TABLE_NAME = 'orders' AND INDEX_NAME = 'idx_orders_request_key'""")
            idx = cur.fetchone()
            if idx and idx['nu']:
                cur.execute('ALTER TABLE orders DROP INDEX idx_orders_request_key')
                idx = None
            if not idx:
                cur.execute('ALTER TABLE orders ADD UNIQUE INDEX idx_orders_request_key (request_key)')
            # orders placed before the shipping config: their shipping code / title from their fitting choice
            for fitting, row in shipping_methods.get_all().items():
                cur.execute("""UPDATE orders SET shipping_method = %s, shipping_description = %s
                               WHERE shipping_method IS NULL AND fitting_type = %s""",
                            [row['shipping_method'], row['shipping_description'], fitting])
        conn.commit()
        _ready = True
    finally:
        conn.close()


def money(v):
    return Decimal(str(v or 0)).quantize(CENT, ROUND_HALF_UP)


# ---------------------------------------------------------------------------- pricing

def offer_of(attributes):
    """The product's promotion banner text, upper case ('' when none)."""
    attr = attributes
    if isinstance(attr, (str, bytes)):
        try:
            attr = json.loads(attr)
        except ValueError:
            attr = {}
    if not isinstance(attr, dict):
        attr = {}
    raw = str(attr.get('offers') or attr.get('promotion') or attr.get('badge') or '').strip()
    return '' if raw.lower() in ('', 'none', '0', 'null') else raw.upper()


def paid_qty(qty, offer):
    """Tyres paid for: Buy 3 Get 1 Free pays 3 of every 4, Buy 2 Get 2 Free pays 2 of every 4."""
    sets, rest = divmod(qty, 4)
    if 'BUY 3 GET 1' in offer:
        return sets * 3 + (3 if rest >= 3 else rest)
    if 'BUY 2 GET 2' in offer:
        return sets * 2 + min(rest, 2)
    return qty


def price_cart(items):
    """[{sku, qty, price}] from the browser -> priced lines from the products table.
    Raises OrderError for unknown / unavailable products; code 'cart_changed' when a price or offer differs
    from what the customer saw (extra['items'] has the current prices so the cart can update)."""
    if not isinstance(items, list) or not items:
        raise OrderError('Your cart is empty.')
    if len(items) > MAX_LINES:
        raise OrderError(f'An order can have up to {MAX_LINES} different tyres.')
    wanted = []
    for it in items:
        sku = str((it or {}).get('sku') or '').strip()
        try:
            qty = int((it or {}).get('qty'))
        except (TypeError, ValueError):
            qty = 0
        if not sku or not 1 <= qty <= MAX_QTY:
            raise OrderError('Check the tyres and quantities in your cart.')
        wanted.append((sku, qty, it.get('price'), str(it.get('offer') or '').strip().upper()))
    skus = sorted({w[0] for w in wanted})
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT id, sku, display_name, price, stock_qty, stock_status, manage_stock, status, deleted_at,
                                   attributes_json, image_path, small_image, tire_size_label, year
                            FROM products WHERE sku IN ({', '.join(['%s'] * len(skus))})""", skus)
            rows = {r['sku']: r for r in cur.fetchall()}
    finally:
        conn.close()

    lines, current, changed = [], [], False
    for sku, qty, seen_price, seen_offer in wanted:
        p = rows.get(sku)
        if not p or p['deleted_at'] or p['status'] != 'active' or not p['price'] or Decimal(p['price']) <= 0:
            raise OrderError('A tyre in your cart is no longer available. Remove it and try again.',
                             code='unavailable', sku=sku)
        if p['stock_status'] == 'out_of_stock' or (p['manage_stock'] and p['stock_qty'] is not None and p['stock_qty'] < qty):
            left = max(int(p['stock_qty'] or 0), 0) if p['stock_status'] != 'out_of_stock' else 0
            raise OrderError((f'Only {left} left of {p["display_name"]}. Lower the quantity and try again.' if left
                              else f'{p["display_name"]} is out of stock. Remove it and try again.'),
                             code='unavailable', sku=sku)
        unit = money(p['price'])
        offer = offer_of(p['attributes_json'])
        line_total = money(unit * paid_qty(qty, offer))
        current.append({'sku': sku, 'price': float(unit), 'offer': offer})
        try:
            if seen_price is None or money(seen_price) != unit or seen_offer != offer:
                changed = True
        except Exception:
            changed = True
        lines.append({'product_id': p['id'], 'sku': sku, 'name': p['display_name'] or sku, 'qty': qty, 'price': unit,
                      'subtotal': line_total, 'discount': money(unit * qty - line_total), 'offer': offer,
                      'image': p['image_path'] or p['small_image'] or '', 'size': p['tire_size_label'] or ''})
    if changed:
        raise OrderError('Some prices or offers in your cart have changed. Check the new total and place the order again.',
                         code='cart_changed', status=409, items=current)
    return lines


# ---------------------------------------------------------------------------- checkout details

def _phone(v):
    digits = re.sub(r'\D', '', str(v or ''))
    digits = digits[3:] if digits.startswith('971') else digits.lstrip('0')
    return f'+971 {digits}' if re.fullmatch(r'5\d{8}', digits) else ''


def _partner(fitting):
    """An outlet / van chosen in the cart -> its storelocator row (looked up, never trusted from the browser)."""
    m = re.fullmatch(r'sl-(\d+)', str(fitting.get('id') or ''))
    if not m:
        return None
    from services import installer_sync
    installer_sync.ensure_columns()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # a fitting partner only: not a delivery / pickup row synced from Tyrescart, not hidden from checkout
            cur.execute("""SELECT id, name, city, region, address, phone, is_mobile_van, shipping_amount,
                                  skip_days, cutoff_time, skip_hours, opening_hours_one, opening_hours_two,
                                  tyrescart_id, schedule_json FROM storelocator
                           WHERE id = %s AND status = 1 AND is_deleted = 0 AND coming_soon = 0 AND allow_checkout = 1
                             AND (fitting_type IS NULL OR fitting_type IN ('outlet', 'mobile_van'))""", [int(m.group(1))])
            row = cur.fetchone()
    finally:
        conn.close()
    if not row or bool(row['is_mobile_van']) != (fitting.get('mode') == 'van'):
        return None
    return {'id': row['id'], 'name': row['name'] or '', 'city': (row['city'] or row['region'] or '').strip(),
            'address': row['address'] or '', 'phone': row['phone'] or '',
            'fee': float(money(row.get('shipping_amount') or 0)),   # its price (e.g. the mobile van charge)
            '_hours': {k: row.get(k) for k in ('skip_days', 'cutoff_time', 'skip_hours',
                                                'opening_hours_one', 'opening_hours_two', 'tyrescart_id', 'schedule_json')}}


def _details(contact, fitting):
    """The Contact and Fitting steps, checked again on the server -> cleaned dict. Raises OrderError(field=...)."""
    c = contact if isinstance(contact, dict) else {}
    f = fitting if isinstance(fitting, dict) else {}
    s = lambda k, n=255: str(c.get(k) or '').strip()[:n]
    email = s('email').lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]{2,}', email):
        raise OrderError('Enter a valid email address.', field='email')
    if not s('firstName'):
        raise OrderError('Enter your first name.', field='firstName')
    if not s('lastName'):
        raise OrderError('Enter your last name.', field='lastName')
    phone = _phone(c.get('phone'))
    if not phone:
        raise OrderError('Enter a UAE mobile number, e.g. 5XXXXXXXX.', field='phone')
    city = s('city')
    if city not in CITIES:
        raise OrderError('Select your city.', field='city')
    company = bool(c.get('company'))
    company_name, trn = (s('companyName'), re.sub(r'\D', '', s('trn'))) if company else ('', '')
    if company and not company_name:
        raise OrderError('Enter the company name.', field='companyName')
    if company and trn and len(trn) != 15:
        raise OrderError('A TRN has 15 digits.', field='trn')

    mode = f.get('mode')
    if mode not in FITTING_LABELS:
        raise OrderError('Choose how you want your tyres fitted.', field='fitting')
    address = s('address', 500)
    if mode != 'outlet' and len(address) < 5:
        raise OrderError('Enter the address where the van should come.' if mode == 'van' else 'Enter your delivery address.',
                         field='address')
    partner, date, slot = None, None, ''
    if mode != 'shipping':
        partner = _partner(f)
        if not partner:
            raise OrderError('The fitting partner you chose is no longer available. Choose another one.', field='fitting')
        hours = partner.pop('_hours')
        try:
            date = datetime.strptime(s('date', 10), '%Y-%m-%d').date()
        except ValueError:
            raise OrderError('Choose a fitting date.', field='date')
        offered = fitting_schedule.slots_for(hours, date)   # its opening hours, skip days, cutoff, skip hours
        if not offered:
            raise OrderError(f"{partner['name']} isn't available on that date any more. Choose another date.", field='date')
        slot = s('slot', 50)
        if slot not in offered:
            raise OrderError('That time slot is no longer available. Choose another time.', field='slot')

    # Mobile van: the point picked on the Pickup Location map (cart.js tvPickup), when it is inside the UAE.
    pickup = None
    if mode == 'van':
        try:
            lat, lng = float(c.get('pickupLat')), float(c.get('pickupLng'))
            if 22.5 <= lat <= 26.5 and 51.0 <= lng <= 56.5:
                pickup = {'lat': round(lat, 6), 'lng': round(lng, 6)}
        except (TypeError, ValueError):
            pass

    vehicle = {k: s(k, 100) for k in ('make', 'model', 'year', 'plate') if s(k, 100)}
    return {'pickup': pickup, 'email': email, 'first_name': s('firstName', 100), 'last_name': s('lastName', 100), 'phone': phone,
            'city': city, 'company_name': company_name, 'trn': trn, 'address': address, 'mode': mode,
            'partner': partner, 'date': date, 'slot': slot, 'vehicle': vehicle, 'notes': s('notes', 2000),
            'payment': s('payment', 30)}


# ---------------------------------------------------------------------------- place

def place(payload, customer_id=None, ip=None):
    """Create an order from the cart -> the order (see get()). Raises OrderError.
    Cash on Delivery orders are final; an online order waits for its payment (payment_status 'pending')."""
    _ensure()
    payload = payload if isinstance(payload, dict) else {}
    key = re.sub(r'[^A-Za-z0-9_-]', '', str(payload.get('request_key') or ''))[:64]
    if key:
        existing = _scalar('SELECT id FROM orders WHERE request_key = %s', [key])
        if existing:
            return get(existing)   # the same Place order click arrived twice

    if not payload.get('terms'):
        raise OrderError('Please read and agree to the T&Cs to place your order.', field='terms')
    lines = price_cart(payload.get('items'))
    d = _details(payload.get('contact'), payload.get('fitting'))
    subtotal = sum((l['price'] * l['qty'] for l in lines), Decimal('0'))
    discount = sum((l['discount'] for l in lines), Decimal('0'))
    goods = money(subtotal - discount)

    pay = d['payment']
    if pay != 'cod' and pay not in ONLINE:
        raise OrderError('This payment method is not available yet. Choose another one to place your order.', field='payment')
    methods = {m['id']: m for m in payment_config.public_methods(goods, d['mode'], d['city'], [l['sku'] for l in lines])}
    method = methods.get(pay)
    if not method:
        name = payment_config.title(pay) or 'This payment method'
        raise OrderError(f'{name} is not available for this order. Choose another payment method, or contact us on WhatsApp.',
                         field='payment')
    if pay in ONLINE:
        from services import online_payments
        if not online_payments.configured(pay):
            raise OrderError(f'{method["label"]} is not available right now. Please choose another payment method.',
                             field='payment')
    fee = money(method.get('fee') or 0)
    # Outlet / mobile van price from storelocator.shipping_amount (looked up in _partner, VAT-inclusive);
    # Free Shipping costs nothing.
    shipping_fee = money((d['partner'] or {}).get('fee') or 0)
    total = money(goods + shipping_fee + fee)
    tax = money(total - (total / VAT_RATE).quantize(CENT, ROUND_HALF_UP))
    if pay == 'cod':
        status = payment_config.get('cod', 'cod_checkout', 'order_status') or 'pending'
        status = status if status in STATUSES else 'pending'
        placed_note = f'Order placed. Payment: {method["label"]}.'
    else:   # the configured status is set once the payment goes through (mark_paid)
        status, placed_note = 'pending', f'Order placed. Waiting for the {method["label"]} payment.'

    billing = {'first_name': d['first_name'], 'last_name': d['last_name'], 'email': d['email'], 'phone': d['phone'],
               'city': d['city'], 'address': d['address'], 'company_name': d['company_name'], 'trn': d['trn'],
               'country': 'AE'}
    if d['mode'] == 'outlet':
        shipping = {'name': d['partner']['name'], 'address': d['partner']['address'], 'city': d['partner']['city']}
    else:
        shipping = {'name': f"{d['first_name']} {d['last_name']}", 'address': d['address'], 'city': d['city'],
                    'phone': d['phone']}
        if d['pickup']:
            shipping.update(d['pickup'])   # lat / lng of the van's pickup point

    ship_row = shipping_methods.for_fitting(d['mode'])   # Magento shipping code / title (Shipping Config)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO orders (order_number, request_key, user_id, guest_email, guest_phone, subtotal,
                               discount_amount, shipping_amount, payment_fee, payment_fee_label, tax_amount, total, currency,
                               status, payment_status, payment_method, delivery_type, fitting_type, shipping_method,
                               shipping_description, delivery_date, time_slot,
                               pickup_store_id, fitting_partner_json, billing_address_json, shipping_address_json,
                               vehicle_json, notes, placed_ip, created_at, updated_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'AED', %s, 'pending', %s, %s, %s, %s, %s,
                                   %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())""",
                        ['PENDING', key or None, customer_id, d['email'], d['phone'], subtotal, discount, shipping_fee, fee,
                         (method.get('fee_label') or 'COD fee') if fee else None, tax, total, status, pay,
                         'pickup' if d['mode'] == 'outlet' else 'delivery', d['mode'],
                         ship_row['shipping_method'], ship_row['shipping_description'], d['date'], d['slot'] or None,
                         d['partner']['id'] if d['mode'] == 'outlet' else None,
                         json.dumps(d['partner']) if d['partner'] else None, json.dumps(billing), json.dumps(shipping),
                         json.dumps(d['vehicle']) if d['vehicle'] else None, d['notes'] or None, (ip or '')[:45] or None])
            order_id = cur.lastrowid
            number = f'TV{100000 + order_id}'
            cur.execute('UPDATE orders SET order_number = %s WHERE id = %s', [number, order_id])
            for l in lines:
                cur.execute("""INSERT INTO order_items (order_id, product_id, sku, name_en, image, price, qty, subtotal,
                                   offer_label, discount_amount, tire_size_label, created_at, updated_at)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())""",
                            [order_id, l['product_id'], l['sku'], l['name'][:255], l['image'][:255] or None, l['price'],
                             l['qty'], l['subtotal'], l['offer'][:100] or None, l['discount'], l['size'][:255] or None])
            cur.execute("""INSERT INTO order_status_history (order_id, status, comment, is_customer_visible, created_at)
                           VALUES (%s, %s, %s, 1, NOW())""", [order_id, status, placed_note])
        conn.commit()
    except pymysql.err.IntegrityError as e:
        conn.rollback()
        if key and e.args and e.args[0] == 1062:   # the same request was saved a moment ago
            existing = _scalar('SELECT id FROM orders WHERE request_key = %s', [key])
            if existing:
                return get(existing)
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get(order_id)


# ---------------------------------------------------------------------------- read

def _scalar(sql, params):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return next(iter(row.values())) if row else None
    finally:
        conn.close()


def _json(v):
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v) if v else {}
    except ValueError:
        return {}


def _serialize(o, items, history):
    f = lambda v: float(money(v))
    total = money(o['total'])
    # Every amount shown excl. tax adds up exactly: goods (excl. tax) + fee (excl. tax) + VAT = total.
    tax = total - (total / VAT_RATE).quantize(CENT, ROUND_HALF_UP)
    fee_ex_tax = (money(o.get('payment_fee') or 0) / VAT_RATE).quantize(CENT, ROUND_HALF_UP)
    shipping_ex_tax = (money(o.get('shipping_amount') or 0) / VAT_RATE).quantize(CENT, ROUND_HALF_UP)
    ex_tax = total - tax - fee_ex_tax - shipping_ex_tax
    created = o['created_at']
    return {
        'id': o['id'], 'number': o['order_number'], 'status': o['status'],
        'status_label': STATUS_LABELS.get(o['status'], o['status'].title()),
        'payment_status': o['payment_status'], 'payment_method': o['payment_method'],
        'payment_label': payment_config.title(o['payment_method']) or (o['payment_method'] or '').title(),
        'payment_reference': o.get('payment_reference') or '', 'payment_url': o.get('payment_url') or '',
        'online': o['payment_method'] in ONLINE, 'gateway_name': GATEWAY_NAMES.get(o['payment_method'], ''),
        'instalments': o['payment_method'] in INSTALMENT_METHODS,
        'created': created.strftime('%d %b %Y, %I:%M %p') if created else '',
        'created_date': created.strftime('%d/%m/%Y') if created else '',
        'created_long': f'{created:%B} {created.day}, {created.year}' if created else '',   # December 3, 2026
        'created_raw': created.isoformat() if created else '',
        'customer_id': o['user_id'], 'email': o['guest_email'], 'phone': o['guest_phone'],
        'subtotal': f(o['subtotal']), 'discount': f(o['discount_amount']), 'fee': f(o.get('payment_fee')),
        'fee_label': o.get('payment_fee_label') or '', 'tax': f(o['tax_amount']), 'total': f(total),
        'subtotal_ex_tax': float(ex_tax), 'fee_ex_tax': float(fee_ex_tax),
        'shipping_fee': f(o.get('shipping_amount') or 0), 'shipping_fee_ex_tax': float(shipping_ex_tax),
        # VAT without the shipping fee's VAT, for totals that show the shipping fee incl. VAT
        'tax_ex_shipping': float(tax - (money(o.get('shipping_amount') or 0) - shipping_ex_tax)),
        'shipping_fee_label': FITTING_LABELS.get(o.get('fitting_type'), 'Delivery'),
        'fitting_type': o.get('fitting_type') or '', 'fitting_label': FITTING_LABELS.get(o.get('fitting_type'), ''),
        'shipping_method': o.get('shipping_method') or '', 'shipping_description': o.get('shipping_description') or '',
        # sent to Tyrescart (services/tyrescart_orders.py): sending / sent / failed, its order number, why it failed
        'tyrescart_status': o.get('tyrescart_status') or '', 'tyrescart_order_number': o.get('tyrescart_order_number') or '',
        'tyrescart_error': o.get('tyrescart_error') or '',
        'tyrescart_synced_at': o['tyrescart_synced_at'].strftime('%d %b %Y, %I:%M %p') if o.get('tyrescart_synced_at') else '',
        'partner': _json(o.get('fitting_partner_json')) or None,
        'date': o['delivery_date'].strftime('%a %d %b %Y') if o.get('delivery_date') else '',
        'slot': o.get('time_slot') or '',
        'billing': _json(o['billing_address_json']), 'shipping': _json(o.get('shipping_address_json')),
        'vehicle': _json(o.get('vehicle_json')), 'notes': o.get('notes') or '',
        'items': [{'sku': i['sku'], 'name': i['name_en'], 'size': i['tire_size_label'] or '', 'qty': i['qty'],
                   'price': f(i['price']), 'subtotal': f(i['subtotal']), 'offer': i.get('offer_label') or '',
                   'discount': f(i.get('discount_amount')), 'image': i['image'] or ''} for i in items],
        'history': [{'status': h['status'], 'label': STATUS_LABELS.get(h['status'], h['status'].title()),
                     'comment': h['comment'] or '', 'customer_visible': bool(h['is_customer_visible']),
                     'at': h['created_at'].strftime('%d %b %Y, %I:%M %p') if h['created_at'] else '',
                     'day': f"{h['created_at']:%b} {h['created_at'].day}, {h['created_at'].year}" if h['created_at'] else ''}
                    for h in history],
    }


def _load(where, params, limit=None, offset=0, with_lines=True):
    _ensure()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            sql = f'SELECT * FROM orders WHERE deleted_at IS NULL AND {where} ORDER BY id DESC'
            if limit:
                sql += f' LIMIT {int(limit)} OFFSET {int(offset)}'
            cur.execute(sql, params)
            orders = cur.fetchall()
            items, history = {}, {}
            if orders and with_lines:
                ids = [o['id'] for o in orders]
                ph = ', '.join(['%s'] * len(ids))
                cur.execute(f'SELECT * FROM order_items WHERE order_id IN ({ph}) ORDER BY id', ids)
                for i in cur.fetchall():
                    items.setdefault(i['order_id'], []).append(i)
                cur.execute(f'SELECT * FROM order_status_history WHERE order_id IN ({ph}) ORDER BY id', ids)
                for h in cur.fetchall():
                    history.setdefault(h['order_id'], []).append(h)
    finally:
        conn.close()
    return [_serialize(o, items.get(o['id'], []), history.get(o['id'], [])) for o in orders]


def get(order_id):
    rows = _load('id = %s', [int(order_id)])
    return rows[0] if rows else None


def get_by_number(number):
    rows = _load('order_number = %s', [str(number or '')[:50]])
    return rows[0] if rows else None


def for_customer(customer_id, limit=50):
    """A customer's orders, newest first; the customer only sees history entries meant for them."""
    # An online order the customer never paid for (Tamara cancelled / abandoned) is not shown to them.
    out = _load("user_id = %s AND (payment_method = 'cod' OR payment_status = 'paid')", [int(customer_id)], limit=limit)
    for o in out:
        o['history'] = [h for h in o['history'] if h['customer_visible']]
    return out


def admin_list(search='', status='', page=1, per_page=25):
    """VisionAdmin > Sales > Orders: (orders without item rows, total count)."""
    where, params = ['1=1'], []
    if status in STATUSES:
        where.append('status = %s'); params.append(status)
    q = str(search or '').strip()
    if q:
        like = f'%{q}%'
        where.append("""(order_number LIKE %s OR guest_email LIKE %s OR guest_phone LIKE %s
                         OR JSON_UNQUOTE(JSON_EXTRACT(billing_address_json, '$.first_name')) LIKE %s
                         OR JSON_UNQUOTE(JSON_EXTRACT(billing_address_json, '$.last_name')) LIKE %s)""")
        params += [like] * 5
    cond = ' AND '.join(where)
    _ensure()
    total = _scalar(f'SELECT COUNT(*) FROM orders WHERE deleted_at IS NULL AND {cond}', params)
    page = max(1, int(page or 1))
    per_page = min(max(int(per_page or 25), 10), 100)
    return _load(cond, params, limit=per_page, offset=(page - 1) * per_page, with_lines=False), int(total or 0)


def set_status(order_id, status, comment='', customer_visible=False, admin_id=None):
    if status not in STATUSES:
        raise OrderError('Choose a valid status.', field='status')
    order = get(order_id)
    if not order:
        raise OrderError('Order not found.', status=404)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('UPDATE orders SET status = %s, updated_by = %s, updated_at = NOW() WHERE id = %s',
                        [status, admin_id, int(order_id)])
            cur.execute("""INSERT INTO order_status_history (order_id, status, comment, is_customer_visible, created_by, created_at)
                           VALUES (%s, %s, %s, %s, %s, NOW())""",
                        [int(order_id), status, str(comment or '').strip()[:2000] or None, int(bool(customer_visible)), admin_id])
        conn.commit()
    finally:
        conn.close()
    return get(order_id)


# ---------------------------------------------------------------------------- online payment

def get_by_payment_reference(method, reference):
    rows = _load('payment_method = %s AND payment_reference = %s', [method, str(reference or '')[:100]])
    return rows[0] if rows else None


def set_payment_link(order_id, reference, url):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('UPDATE orders SET payment_reference = %s, payment_url = %s, updated_at = NOW() WHERE id = %s',
                        [str(reference)[:100], str(url)[:500], int(order_id)])
        conn.commit()
    finally:
        conn.close()


def _settle(order_id, payment_status, status, comment, customer_visible, from_statuses=('pending',)):
    """Move an unpaid online order to paid / failed. True only for the call that did it (the return page and the
    webhook can arrive together; the second one changes nothing)."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            ph = ', '.join(['%s'] * len(from_statuses))
            done = cur.execute(f"""UPDATE orders SET payment_status = %s, status = %s, updated_at = NOW()
                                   WHERE id = %s AND payment_status IN ({ph})""",
                               [payment_status, status, int(order_id), *from_statuses])
            if done:
                cur.execute("""INSERT INTO order_status_history (order_id, status, comment, is_customer_visible, created_at)
                               VALUES (%s, %s, %s, %s, NOW())""", [int(order_id), status, comment[:2000], int(customer_visible)])
        conn.commit()
        return bool(done)
    finally:
        conn.close()


def mark_paid(order, gateway_status=''):
    """The gateway confirmed the payment: the order gets the gateway's New Order Status. -> True if this call did it."""
    from services.pay_common import order_status_for
    method = order['payment_method']
    status = order_status_for(method)
    status = status if status in STATUSES else 'pending'
    name = GATEWAY_NAMES.get(method, method)
    note = f"Paid with {payment_config.title(method) or method} ({name} reference {order['payment_reference']}"
    note += f", {gateway_status})." if gateway_status else ').'
    # 'failed' too: a customer who cancelled can still finish paying on the gateway's page later; the payment wins.
    return _settle(order['id'], 'paid', status, note, True, from_statuses=('pending', 'failed'))


def mark_payment_failed(order, reason):
    """The payment was cancelled / declined / could not start: the order is cancelled. -> True if this call did it."""
    return _settle(order['id'], 'failed', 'cancelled', reason, False)


# ---------------------------------------------------------------------------- email

def items_html(order, with_fitting=True):
    """The order lines as a small HTML table for the {{var order.items_html}} email placeholder.
    with_fitting=False ({{var order.items_table_html}}): without the Fitting / Payment lines below the table, for a
    template that shows them in its own blocks (email_details)."""
    from markupsafe import escape
    # Styled to match templates/Client/email-desing/new-order-confirmation (dark header row, #444 Montserrat text).
    font = 'font-family:Montserrat,arial,tahoma;font-size:14px;line-height:1.5;color:#444444;'
    th = 'font-family:Montserrat,arial,tahoma;font-size:14px;font-weight:400;color:#ffffff;padding:6px 9px;'
    td = font + 'padding:6px 9px;vertical-align:top;'
    p = font + 'margin:0;'

    def money_cell(v, bold=False):
        return (f'<td style="{td}text-align:right;white-space:nowrap;{"font-weight:700;color:#111111;" if bold else ""}">'
                f'AED&nbsp;{v:,.2f}</td>')

    rows = ''.join(
        f'<tr><td style="{td}"><p style="{p}">{escape(i["name"])}</p>'
        f'<p style="{p}">{escape(i["size"])}{" &middot; " + str(escape(i["offer"])) if i["offer"] else ""}</p>'
        f'<p style="{p}">SKU: {escape(i["sku"])}</p></td>'
        f'<td style="{td}text-align:center;white-space:nowrap">AED&nbsp;{i["price"]:,.2f}</td>'
        f'<td style="{td}text-align:center">{i["qty"]}</td>'
        f'{money_cell(i["subtotal"])}</tr>' for i in order['items'])

    def total_row(label, value_cell):
        return (f'<tr><th scope="row" colspan="3" style="{font}font-weight:700;color:#111111;text-align:right;padding:3px 9px;">'
                f'{label}</th>{value_cell}</tr>')

    extra = total_row('Subtotal', money_cell(order['subtotal']))
    if order['discount']:
        extra += total_row('Discount', f'<td style="{td}text-align:right;white-space:nowrap">-AED&nbsp;{order["discount"]:,.2f}</td>')
    if order.get('shipping_fee'):
        extra += total_row(f'Shipping fee ({escape(order["shipping_fee_label"])})', money_cell(order['shipping_fee']))
    else:
        extra += total_row('Shipping &amp; Handling', money_cell(0))
    if order['fee']:
        extra += total_row(escape(order['fee_label'] or 'COD fee'), money_cell(order['fee']))
    extra += total_row('VAT (5%, included)', money_cell(order['tax']))
    extra += total_row('Grand Total', money_cell(order['total'], bold=True))
    fitting = order['fitting_label']
    if order['partner']:
        fitting += f' - {escape(order["partner"]["name"])}'
    if order['date']:
        fitting += f', {escape(order["date"])}, {escape(order["slot"])}'
    ship = order.get('shipping') or {}
    if ship.get('lat') and ship.get('lng'):
        fitting += (f'<br><strong>Pickup point:</strong> <a href="https://www.google.com/maps?q={ship["lat"]},{ship["lng"]}">'
                    'Open in Google Maps</a>')
    table = ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="width:100%;border-collapse:collapse;mso-table-lspace:0pt;mso-table-rspace:0pt;background-color:#ffffff;">'
            '<thead><tr bgcolor="#2c2c34" style="background-color:#2c2c34;">'
            f'<th scope="col" style="{th}text-align:left;">Items</th>'
            f'<th scope="col" style="{th}text-align:center;">Price</th>'
            f'<th scope="col" style="{th}text-align:center;">Qty</th>'
            f'<th scope="col" style="{th}text-align:right;">Total</th></tr></thead>'
            f'<tbody>{rows}</tbody><tfoot>{extra}</tfoot></table>')
    if not with_fitting:
        return table
    return (table +
            f'<p style="{font}margin:12px 0 0 0;color:#555555;"><strong style="color:#111111;">Fitting:</strong> {fitting}<br>'
            f'<strong style="color:#111111;">Payment:</strong> {escape(order["payment_label"])}</p>')


def email_details(order):
    """{name: value} for every ORDER_VARIABLES entry of the order email (services/email_template_service.py), e.g.
    {{var order.vehicle_plate}}. A detail the order doesn't have is ''. Everything a customer typed is escaped here."""
    from markupsafe import escape
    link = 'font-family:Montserrat,arial,tahoma;color:#170147;font-weight:700;text-decoration:underline;'
    country = 'United Arab Emirates'

    def tel(v):
        return f'T: <a href="tel:{escape(re.sub(r"[^0-9+]", "", v))}" style="{link}">{escape(v)}</a>' if v else ''

    def lines(*parts):
        return '<br>'.join(str(x) for x in parts if x)

    b, ship, partner = order['billing'], order.get('shipping') or {}, order['partner'] or {}
    billing = lines(escape(f"{b.get('first_name', '')} {b.get('last_name', '')}".strip()), escape(b.get('company_name') or ''),
                    f"TRN: {escape(b['trn'])}" if b.get('trn') else '', escape(b.get('address') or ''),
                    escape(b.get('city') or ''), country, tel(b.get('phone') or order['phone'] or ''))
    pickup = ''
    if ship.get('lat') and ship.get('lng'):
        pickup = f'<a href="https://www.google.com/maps?q={ship["lat"]},{ship["lng"]}" style="{link}">Open pickup point in Google Maps</a>'
    appointment = ', '.join(x for x in (order['date'], order['slot']) if x)
    shipping = lines(escape(order['fitting_label']), escape(partner.get('name') or ''), escape(ship.get('address') or ''),
                     escape(ship.get('city') or ''), country, tel(partner.get('phone') or ''), pickup,
                     f'Appointment: {escape(appointment)}' if appointment else '')
    v = order.get('vehicle') or {}
    vehicle = lines(*(f'{label}: {escape(v[k])}' for k, label in
                      (('plate', 'Plate'), ('make', 'Make'), ('model', 'Model'), ('year', 'Year')) if v.get(k)))
    created = datetime.fromisoformat(order['created_raw']) if order.get('created_raw') else None
    text = {
        'billing_name': f"{b.get('first_name', '')} {b.get('last_name', '')}".strip(), 'billing_company': b.get('company_name'),
        'billing_trn': b.get('trn'), 'billing_address': b.get('address'), 'billing_city': b.get('city'),
        'billing_phone': b.get('phone') or order['phone'], 'billing_email': b.get('email') or order['email'],
        'shipping_method': order['fitting_label'], 'installer_name': partner.get('name'),
        'installer_phone': partner.get('phone'), 'shipping_address': ship.get('address'), 'shipping_city': ship.get('city'),
        'appointment_date': order['date'], 'appointment_time': order['slot'], 'payment_method': order['payment_label'],
        **{f'vehicle_{key}': v.get(key) for key in ('plate', 'make', 'model', 'year')}, 'notes': order.get('notes'),
        **{key: f"AED {order.get(key) or 0:,.2f}" for key in ('subtotal', 'discount', 'shipping_fee', 'tax')},
    }
    return {**{key: str(escape(value or '')) for key, value in text.items()},
            'created_at': f'{created:%b} {created.day}, {created.year}, {created.hour % 12 or 12}:{created:%M:%S %p}' if created else '',
            'billing_html': billing, 'shipping_html': shipping, 'vehicle_html': vehicle or 'Not provided',
            'items_table_html': items_html(order, with_fitting=False)}


def send_confirmation(order, base_url):
    """The 'sales_order_new' email to the customer (MAIL_CC gets a copy via mailer). Errors are logged only."""
    try:
        from mailer import send_email
        from services.email_template_service import EmailTemplateService
        name = f"{order['billing'].get('first_name', '')} {order['billing'].get('last_name', '')}".strip()
        subject, html = EmailTemplateService.render_template_by_code(
            'sales_order_new',
            context={'customer_name': name, 'customer_email': order['email'], 'customer_phone': order['phone'],
                     'order_id': order['number'], 'order_total': f"AED {order['total']:,.2f}",
                     'order_items_html': items_html(order), 'order_vars': email_details(order),
                     'base_url': base_url, 'assets_url': base_url},
            default_subject=f"Your TyresVision order {order['number']}")
        send_email(order['email'], subject, html)
    except Exception:
        logger.exception('Order confirmation email failed for %s', order.get('number'))
