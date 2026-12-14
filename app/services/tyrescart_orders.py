"""Send TyresVision orders to Tyrescart (Magento), in the Tyres Vision store, with ONE GraphQL call:
placeTyresVisionOrder (Kleverup's module Klever_TyresvisionGraphql, QA 2026-12-12).

Which orders: a Cash on Delivery order once it is placed, an online order once its payment went through
(checkout.py calls push_in_background() from the same place that sends the order email). Orders whose
payment failed or was cancelled are never sent.

What is sent (_order_input): our order number, the customer, the tyres at OUR prices (VAT included, a discount
folded into them), the fitting centre (Tyrescart's Store Locator id, from the Installer Sync: decides Magento's
Service Type), date and slot, the van's location, the vehicle, our fee (fitting / van / delivery + payment fee),
our payment method / paid or pending / reference, our grand total (Magento refuses the order when its total
differs) and the customer's comment. Magento records it as Cash On Delivery and shows our real payment.
Retry-safe: the same external_order_number returns the order already placed (already_existed), never a second one.

Result, on our order: tyrescart_status (sending / sent / failed), tyrescart_order_number (e.g. TV-1212269389),
tyrescart_error, tyrescart_synced_at, plus a note in the order history (not shown to the customer).
An order is sent once: a second call while it is sending or after it was sent does nothing. A failed one can be
sent again from the command line:
    venv\\Scripts\\python.exe app/services/tyrescart_orders.py TV100068 [TV100069 ...]
    venv\\Scripts\\python.exe app/services/tyrescart_orders.py --failed      (every failed one)

Settings (.env):
    TYRESCART_ORDER_SYNC=1                                  1 = send orders (default 0: off)
    TYRESCART_ORDER_GRAPHQL_URL=https://qa.tyrescart.ae/graphql
    TYRESCART_ORDER_GRAPHQL_STORE=tyresvision               the Store header (default tyresvision)
    TYRESCART_ORDER_API_KEY=                                X-Klever-Api-Key (default: INSTALLER_SYNC_API_KEY)
    TYRESCART_ORDER_GRAPHQL_USER= / _PASSWORD=              basic auth, only if the endpoint needs it
The settings are read from .env on every send, so a change there needs no restart.
"""

import logging
import math
import os
import sys
import threading
import time
from datetime import datetime

import requests

if __name__ == '__main__':   # run as a script: import the app's modules the way app.py does
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import get_connection   # also loads .env

logger = logging.getLogger(__name__)

TIMEOUT = 120
RETRY_DELAYS = (2, 5)      # connection errors / 5xx: safe, the same external_order_number never makes a second order
DELIVERY_CENTRE_ID = 4     # Tyrescart's "Delivery - Without Fitment" row, when the Installer Sync has not stored it

_ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), '.env')
_env_cache = {'mtime': None, 'values': {}}

PLACE_ORDER = """mutation ($i: TyresVisionOrderInput!) {
  placeTyresVisionOrder(input: $i) { order_number external_order_number grand_total service_type already_existed } }"""


def _env(name, default=''):
    """A setting from .env (read again whenever the file changes), else the process environment."""
    try:
        mtime = os.path.getmtime(_ENV_FILE)
        if mtime != _env_cache['mtime']:
            from dotenv import dotenv_values
            _env_cache.update(mtime=mtime, values=dotenv_values(_ENV_FILE))
    except OSError:
        _env_cache.update(mtime=None, values={})
    value = _env_cache['values'].get(name)
    if value is None:
        value = os.getenv(name)
    return (value or default).strip()


def _api_key():
    return _env('TYRESCART_ORDER_API_KEY') or _env('INSTALLER_SYNC_API_KEY')


def enabled():
    return _env('TYRESCART_ORDER_SYNC', '0').lower() in ('1', 'true', 'yes', 'on') and bool(_env('TYRESCART_ORDER_GRAPHQL_URL'))


class PushError(Exception):
    pass


# ---------------------------------------------------------------------------- GraphQL

def _gql(query, variables=None, retry=True):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
               'Store': _env('TYRESCART_ORDER_GRAPHQL_STORE', 'tyresvision')}
    if _api_key():
        headers['X-Klever-Api-Key'] = _api_key()
    user, password = _env('TYRESCART_ORDER_GRAPHQL_USER'), _env('TYRESCART_ORDER_GRAPHQL_PASSWORD')
    auth = (user, password) if user else None
    delays = RETRY_DELAYS if retry else ()
    for attempt in range(len(delays) + 1):
        try:
            resp = requests.post(_env('TYRESCART_ORDER_GRAPHQL_URL'), json={'query': query, 'variables': variables or {}},
                                 headers=headers, auth=auth, timeout=TIMEOUT)
            if resp.status_code < 500:
                break
            reason = f'HTTP {resp.status_code}'
        except requests.RequestException as e:
            reason = type(e).__name__
        if attempt == len(delays):
            raise PushError(f'Tyrescart did not answer ({reason}).')
        time.sleep(delays[attempt])
    try:
        payload = resp.json()
    except ValueError:
        raise PushError(f'Tyrescart GraphQL returned HTTP {resp.status_code} with a non-JSON response.')
    if payload.get('errors'):
        raise PushError('; '.join(str(e.get('message', e)) for e in payload['errors'][:3]))
    if resp.status_code != 200:
        raise PushError(f'Tyrescart GraphQL returned HTTP {resp.status_code}.')
    return payload.get('data') or {}


def _clip(text, size=255):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= size else text[:size - 1] + '…'


# ---------------------------------------------------------------------------- our order -> TyresVisionOrderInput

def _centre_id(order):
    """Tyrescart's Store Locator id for the order's outlet / van (storelocator.tyrescart_id, Installer Sync), or
    Tyrescart's Delivery - Without Fitment row for a delivery order. Raises PushError."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if order.get('fitting_type') in ('outlet', 'van'):
                partner_id = (order.get('partner') or {}).get('id')
                cur.execute('SELECT tyrescart_id, name FROM storelocator WHERE id = %s', [partner_id])
                row = cur.fetchone()
                if not row or row.get('tyrescart_id') is None:
                    raise PushError(f"The fitting centre \"{(order.get('partner') or {}).get('name') or partner_id}\" is not "
                                    'linked to Tyrescart: run the Installer Sync (Store Locator > Sync from Tyrescart).')
                return int(row['tyrescart_id'])
            cur.execute("""SELECT tyrescart_id FROM storelocator WHERE fitting_type = 'delivery' AND tyrescart_id IS NOT NULL
                           AND is_deleted = 0 ORDER BY status DESC, id LIMIT 1""")
            row = cur.fetchone()
            return int(row['tyrescart_id']) if row else DELIVERY_CENTRE_ID
    finally:
        conn.close()


def _date(text):
    """'Sat 19 Dec 2026' (orders.get) -> '2026-12-19', else None."""
    for fmt in ('%a %d %b %Y', '%Y-%m-%d', '%d %b %Y'):
        try:
            return datetime.strptime(str(text or '').strip(), fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    return None


def _prices(order):
    """-> (items [{sku, quantity, price}], shipping_amount) so that sum(price x qty) + shipping_amount == our total.
    Prices are ours, VAT included; a discount is spread over the tyres (rounded down to the cent) and the cents
    left over go in shipping_amount with our fitting / van / delivery fee and payment fee."""
    lines = [i for i in order['items'] if i.get('sku') and i.get('qty')]
    if not lines:
        raise PushError('The order has no items with a SKU.')
    total = round(float(order.get('total') or 0), 2)
    fees = round(float(order.get('shipping_fee') or 0) + float(order.get('fee') or 0), 2)
    gross = sum(float(i['price']) * int(i['qty']) for i in lines)
    target = max(0.0, round(total - fees, 2))          # what the tyres cost after every discount
    ratio = target / gross if gross else 0
    items = [{'sku': i['sku'], 'quantity': float(i['qty']),
              'price': math.floor(float(i['price']) * ratio * 100 + 1e-6) / 100} for i in lines]
    shipping = round(total - sum(i['price'] * i['quantity'] for i in items), 2)
    return items, max(0.0, shipping)


def _order_input(order):
    b, s = order.get('billing') or {}, order.get('shipping') or {}
    first = (b.get('first_name') or '').strip() or 'Customer'
    items, shipping_amount = _prices(order)
    customer = {'email': order['email'], 'firstname': first[:100], 'lastname': ((b.get('last_name') or '').strip() or first)[:100],
                'telephone': (order.get('phone') or b.get('phone') or '')[:30],
                'street': _clip(b.get('address') or s.get('address') or b.get('city') or 'UAE'),
                'city': (b.get('city') or s.get('city') or 'Dubai')[:100], 'country_code': 'AE',
                'company': _clip(b['company_name']) if b.get('company_name') else None, 'vat_id': b.get('trn') or None}
    v = order.get('vehicle') or {}
    van = order.get('fitting_type') == 'van'
    return {
        'external_order_number': order['number'],
        'customer': customer,
        'items': items,
        'fitting_centre_id': _centre_id(order),
        'pickup_date': _date(order.get('date')),
        'pickup_time': order.get('slot') or None,
        'van_location': _clip(s.get('address')) if van and s.get('address') else None,
        'van_latitude': float(s['lat']) if van and s.get('lat') not in (None, '') else None,
        'van_longitude': float(s['lng']) if van and s.get('lng') not in (None, '') else None,
        'vehicle': {'make': v.get('make') or None, 'model': v.get('model') or None, 'year': str(v['year']) if v.get('year') else None,
                    'plate': v.get('plate') or None, 'vin': v.get('vin') or None} if v else None,
        'shipping_amount': shipping_amount,
        'payment': {'method': order.get('payment_method') or 'cod',
                    'status': 'paid' if order.get('payment_status') == 'paid' else 'pending',
                    'reference': order.get('payment_reference') or None},
        'grand_total': round(float(order.get('total') or 0), 2),
        'customer_comment': _clip(order['notes'], 2000) if order.get('notes') else None,
        'send_email': False,
    }


def _send(order):
    """placeTyresVisionOrder -> (Tyrescart's order number, its service type, note). Raises PushError."""
    data = _order_input(order)
    res = _gql(PLACE_ORDER, {'i': data})['placeTyresVisionOrder'] or {}
    number = (res.get('order_number') or '').strip()
    if not number:
        raise PushError('Tyrescart did not return an order number.')
    pay = data['payment']
    note = (f"Payment sent: {pay['method']}, {pay['status']}" + (f", ref {pay['reference']}" if pay['reference'] else '')
            + f", total AED {data['grand_total']:.2f}.")
    if res.get('already_existed'):
        note += ' It was already there (sent before).'
    return number, res.get('service_type') or '', note


# ---------------------------------------------------------------------------- bookkeeping

def _claim(order_id, again=False):
    """Mark the order as being sent -> True if this call may send it (not sent / not being sent already)."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            allowed = "tyrescart_status IS NULL OR tyrescart_status = 'failed'" + (" OR tyrescart_status = 'sending'" if again else '')
            done = cur.execute(f"""UPDATE orders SET tyrescart_status = 'sending', tyrescart_error = NULL
                                   WHERE id = %s AND ({allowed})""", [int(order_id)])
        conn.commit()
        return bool(done)
    finally:
        conn.close()


def _record(order_id, status, number=None, error=None, detail=''):
    note = f'Sent to Tyrescart: order {number}{detail}' if status == 'sent' else f'Could not send to Tyrescart: {error}'
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""UPDATE orders SET tyrescart_status = %s, tyrescart_order_number = COALESCE(%s, tyrescart_order_number),
                               tyrescart_error = %s, tyrescart_synced_at = NOW() WHERE id = %s""",
                        [status, number, (error or None) and error[:1000], int(order_id)])
            cur.execute("""SELECT status FROM orders WHERE id = %s""", [int(order_id)])
            row = cur.fetchone() or {}
            cur.execute("""INSERT INTO order_status_history (order_id, status, comment, is_customer_visible, created_at)
                           VALUES (%s, %s, %s, 0, NOW())""", [int(order_id), row.get('status') or 'pending', note[:2000]])
        conn.commit()
    finally:
        conn.close()


def push(order_id, again=False):
    """Send one order -> 'sent' | 'failed' | None (off, not ready to send, or already sent / being sent)."""
    from services import orders
    if not enabled():
        return None
    order = orders.get(order_id)
    if not order:
        return None
    ready = (order['payment_method'] == 'cod' or order['payment_status'] == 'paid') and order['status'] != 'cancelled'
    if not ready or not _claim(order['id'], again=again):
        return None
    try:
        number, service, note = _send(order)
    except PushError as e:
        logger.warning('Tyrescart order push for %s failed: %s', order['number'], e)
        _record(order['id'], 'failed', error=str(e))
        return 'failed'
    except Exception as e:
        logger.exception('Tyrescart order push for %s failed', order['number'])
        _record(order['id'], 'failed', error=f'{type(e).__name__}: {e}')
        return 'failed'
    _record(order['id'], 'sent', number=number, detail=f', {service or "service type not returned"}.' + (f' {note}' if note else ''))
    logger.info('Order %s sent to Tyrescart as %s (%s)', order['number'], number, service)
    return 'sent'


def push_in_background(order_id):
    """push() on a daemon thread, so the customer never waits for Tyrescart."""
    if not enabled():
        return

    def run():
        try:
            push(order_id)
        except Exception:
            logger.exception('Tyrescart order push for order id %s crashed', order_id)
    threading.Thread(target=run, daemon=True).start()


if __name__ == '__main__':
    import argparse
    from services import orders as _orders

    ap = argparse.ArgumentParser(description='Send orders to Tyrescart (again).')
    ap.add_argument('numbers', nargs='*', help='order numbers, e.g. TV100068')
    ap.add_argument('--failed', action='store_true', help='every order whose last send failed')
    args = ap.parse_args()
    if not enabled():
        sys.exit('TYRESCART_ORDER_SYNC is off or TYRESCART_ORDER_GRAPHQL_URL is not set in .env.')
    _orders._ensure()
    ids = []
    for n in args.numbers:
        o = _orders.get_by_number(n.strip().upper())
        if not o:
            print(f'{n}: no such order')
        else:
            ids.append((o['id'], o['number']))
    if args.failed:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, order_number FROM orders WHERE tyrescart_status = 'failed' ORDER BY id")
                ids += [(r['id'], r['order_number']) for r in cur.fetchall()]
        finally:
            conn.close()
    for oid, number in ids:
        print(f'{number}: {push(oid, again=True) or "not sent (already sent, or not placed / paid)"}')
