"""
app/services/tamara.py - Tamara "Pay in 4" for the storefront cart (not the Quick Pay pages, which keep their own
code in app/quickpay/). Interface and logging: services/pay_common.py.

Admin settings used (Klever Settings > Payment Gateways > Tamara):
  Tamara Api      API Mode + per mode: API URL (https://api-sandbox.tamara.co / https://api.tamara.co; a trailing
                  /checkout is fine), Merchant Token (Bearer for every call), Notification Token (checks the
                  tamaraToken HS256 JWT on webhook calls), Public Key (the widgets); Debug
  Tamara Widgets  Show widget on product pages / on the shopping cart (widget_config())
  Tamara Checkout Enabled, Title, Logo, New Order Status, countries, min / max total, Sort Order

Flow: orders.place() saves the order unpaid -> start_checkout() -> the customer pays on Tamara -> Tamara sends
them back (checkout.payment_return) and calls the webhook (checkout.tamara_notify); both ask Tamara for the real
status (the redirect's query string is never trusted), authorise an approved order and mark it paid once.
"""
import base64
import hashlib
import hmac
import json
import logging
import time

import requests

from services import payment_config
from services.pay_common import PaymentError, TIMEOUT, amount_str, log, names, notify_url, phone, return_url

logger = logging.getLogger(__name__)

GID = 'tamara'
INSTALMENTS = 4
PAID = {'authorised', 'fully_captured', 'partially_captured', 'fully_refunded', 'partially_refunded'}
FAILED = {'declined', 'expired', 'canceled', 'cancelled'}
TamaraError = PaymentError          # older name


def _creds():
    c = payment_config.credentials(GID)
    base = (c.get('api_url') or '').strip().rstrip('/')
    if base.endswith('/checkout'):
        base = base[:-len('/checkout')]
    return base, (c.get('merchant_token') or '').strip(), (c.get('notification_token') or '').strip()


def configured():
    base, token, _ = _creds()
    return bool(base and token)


def _call(method, path, payload=None):
    base, token, _ = _creds()
    if not base or not token:
        raise PaymentError('Tamara keys are missing in Payment Gateways.',
                           'Tamara is not available right now. Please choose another payment method.')
    try:
        r = requests.request(method, base + path, json=payload, timeout=TIMEOUT,
                             headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'})
    except requests.RequestException as e:
        log(GID, f'{method} {path} failed', {'error': str(e), 'request': payload})
        raise PaymentError(f'Tamara did not answer: {e}')
    try:
        body = r.json()
    except ValueError:
        body = {'raw': r.text[:2000]}
    log(GID, f'{method} {path}', {'status': r.status_code, 'request': payload, 'response': body})
    return r.status_code, body


def _money(v):
    return {'amount': float(amount_str(v)), 'currency': 'AED'}


def _error_text(body):
    if not isinstance(body, dict):
        return ''
    errs = body.get('errors')
    if isinstance(errs, list) and errs:
        return '; '.join(str(e.get('error_code') or e.get('message') or e) if isinstance(e, dict) else str(e) for e in errs)
    return str(body.get('message') or body.get('error') or '')


def start_checkout(order, base_url, customer=None):
    """Create the Tamara checkout session for an unpaid order -> (checkout_url, tamara_order_id)."""
    b, s = order['billing'], order['shipping']
    first, last = names(order)
    tel = phone(order['phone'])
    bill_addr = {'first_name': first, 'last_name': last or '.', 'line1': b.get('address') or b.get('city') or 'UAE',
                 'city': b.get('city') or 'Dubai', 'country_code': 'AE', 'phone_number': tel}
    ship_addr = dict(bill_addr, line1=s.get('address') or bill_addr['line1'], city=s.get('city') or bill_addr['city'])
    items = [{'name': (i['name'] or 'Tyre')[:255], 'type': 'Physical', 'reference_id': i['sku'], 'sku': i['sku'],
              'quantity': i['qty'], 'unit_price': _money(i['price']), 'discount_amount': _money(i['discount']),
              'tax_amount': _money(0), 'total_amount': _money(i['subtotal'])} for i in order['items']]
    n = order['number']
    payload = {
        'order_reference_id': n, 'order_number': n,
        'total_amount': _money(order['total']), 'tax_amount': _money(order['tax']), 'shipping_amount': _money(order['fee'] + order.get('shipping_fee', 0)),
        'items': items,
        'consumer': {'first_name': first, 'last_name': last or '.', 'email': order['email'], 'phone_number': tel},
        'billing_address': bill_addr, 'shipping_address': ship_addr, 'country_code': 'AE',
        'description': f'TyresVision order {n}',
        'merchant_url': {'success': return_url(base_url, GID, n, 'success'),
                         'failure': return_url(base_url, GID, n, 'failure'),
                         'cancel': return_url(base_url, GID, n, 'cancel'),
                         'notification': notify_url(base_url, GID)},
        'payment_type': 'PAY_BY_INSTALMENTS', 'instalments': INSTALMENTS,
        'platform': 'TyresVision', 'locale': 'en_US',
    }
    if order['discount']:
        payload['discount'] = {'name': 'Offer', 'amount': _money(order['discount'])}
    status, body = _call('POST', '/checkout', payload)
    url, tid = (body or {}).get('checkout_url'), (body or {}).get('order_id')
    if status >= 300 or not url or not tid:
        detail = _error_text(body)
        low = detail.lower()
        customer_msg = None
        if 'amount' in low or 'limit' in low:
            customer_msg = 'Tamara cannot be used for this order total. Please choose another payment method.'
        elif 'phone' in low:
            customer_msg = 'Tamara did not accept this mobile number. Check it, or choose another payment method.'
        raise PaymentError(f'Tamara checkout failed ({status}): {detail}', customer_msg or
                           'Tamara could not start the payment. Please try again or choose another payment method.')
    return url, str(tid)


def get_status(tamara_order_id):
    status, body = _call('GET', f'/merchants/orders/{tamara_order_id}')
    return str((body or {}).get('status') or '').lower() if status < 300 else ''


def authorise(tamara_order_id):
    """Tell Tamara we accept an approved order (required, or Tamara cancels it). -> the new status or ''."""
    status, body = _call('POST', f'/orders/{tamara_order_id}/authorise')
    return str((body or {}).get('status') or '').lower() if status < 300 else ''


def payment_state(tamara_order_id):
    """'paid' | 'failed' | 'pending', authorising the order at Tamara first when it has just been approved."""
    status = get_status(tamara_order_id)
    if status == 'approved':
        status = authorise(tamara_order_id) or get_status(tamara_order_id)   # the webhook may have done it already
    if status in PAID:
        return 'paid', status
    if status in FAILED:
        return 'failed', status
    return 'pending', status


# --------------------------------------------------------------------------- webhook token

def _b64(part):
    return base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))


def notification_ok(token):
    """True when the webhook's tamaraToken is a valid HS256 JWT signed with the Notification Token (not expired).
    With no Notification Token saved the check is skipped: the webhook only makes us ask Tamara for the status."""
    _, _, secret = _creds()
    if not secret:
        return True
    try:
        head, body, sig = str(token or '').split('.')
        if json.loads(_b64(head)).get('alg') != 'HS256':
            return False
        want = hmac.new(secret.encode(), f'{head}.{body}'.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(want, _b64(sig)):
            return False
        exp = json.loads(_b64(body)).get('exp')
        return not exp or float(exp) > time.time() - 60
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------- widgets

def widget_config():
    """What the Tamara widget needs on product pages / the cart (Tamara Widgets settings), or None when off or
    there is no Public Key: {'product': bool, 'cart': bool, 'public_key', 'script', 'instalments'}."""
    product = payment_config.get(GID, 'tamara_widgets', 'widget_product') == '1'
    cart = payment_config.get(GID, 'tamara_widgets', 'widget_cart') == '1'
    if not (product or cart) or payment_config.get(GID, 'tamara_checkout', 'enabled') != '1':
        return None
    c = payment_config.credentials(GID)
    key = (c.get('public_key') or '').strip()
    if not key:
        return None
    sandbox = c.get('mode') != 'live'
    return {'product': product, 'cart': cart, 'public_key': key, 'instalments': INSTALMENTS,
            'script': ('https://cdn-sandbox.tamara.co' if sandbox else 'https://cdn.tamara.co') + '/widget-v2/tamara-widget.js'}
