"""
app/services/tabby.py - Tabby "Pay in 4" for the storefront cart (the Quick Pay pages keep their own code in
app/quickpay/). Interface and logging: services/pay_common.py.

Admin settings used (Klever Settings > Payment Gateways > Tabby):
  Tabby Api       API Mode + per mode: Merchant Secret Key (every API call), Merchant Public Key (the promo widget),
                  Merchant Code; Status on payment authorization (pay_common.order_status_for);
                  Hide methods if not available (available(): Tabby's pre-check hides the method in the cart)
  Tabby Checkout  Enabled, Title, Logo, Description type (promocard = Tabby's card widget under the method, text =
                  a line of text, none), Use checkout background (the widget's theme), Sort Order
                  (payment_config.public_methods + the cart drawer)

A Tabby payment is AUTHORIZED when the customer finishes; capture it in the Tabby dashboard once the tyres are
fitted (or let Tabby's auto-capture do it).
"""
import logging
import time
from datetime import datetime, timezone

import requests

from services import payment_config
from services.pay_common import PaymentError, TIMEOUT, amount_str, log, names, phone, return_url

logger = logging.getLogger(__name__)

GID = 'tabby'
API = 'https://api.tabby.ai/api/v2'
PAID = {'authorized', 'closed', 'captured'}
FAILED = {'rejected', 'expired'}
REASONS = {'order_amount_too_high': 'This order is above the amount Tabby allows.',
           'order_amount_too_low': 'This order is below the amount Tabby allows.',
           'not_available': 'Tabby is not available for this order.'}
_precheck = {}                  # (amount, email, phone) -> (time, available)
PRECHECK_SECONDS = 600


def _creds():
    c = payment_config.credentials(GID)
    return (c.get('secret_key') or '').strip(), (c.get('public_key') or '').strip(), (c.get('merchant_code') or '').strip()


def configured():
    secret, _, code = _creds()
    return bool(secret and code)


def _call(method, path, payload=None):
    secret, _, _ = _creds()
    if not secret:
        raise PaymentError('Tabby keys are missing in Payment Gateways.',
                           'Tabby is not available right now. Please choose another payment method.')
    try:
        r = requests.request(method, API + path, json=payload, timeout=TIMEOUT,
                             headers={'Authorization': f'Bearer {secret}', 'Accept': 'application/json'})
        body = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as e:
        log(GID, f'{method} {path} failed', {'error': str(e), 'request': payload})
        raise PaymentError(f'Tabby did not answer: {e}')
    log(GID, f'{method} {path}', {'status': r.status_code, 'request': payload, 'response': body})
    return r.status_code, body


def _session(amount, buyer, order=None, urls=None):
    _, _, code = _creds()
    payment = {'amount': amount_str(amount), 'currency': 'AED', 'buyer': buyer,
               'buyer_history': {'registered_since': datetime.now(timezone.utc).isoformat(), 'loyalty_level': 0}}
    if order:
        b, s = order['billing'] or {}, order['shipping'] or {}
        payment.update({
            'description': f"TyresVision order {order['number']}",
            'shipping_address': {'city': s.get('city') or b.get('city') or 'Dubai',
                                 'address': s.get('address') or b.get('address') or 'UAE', 'zip': '00000'},
            'order': {'reference_id': order['number'], 'tax_amount': amount_str(order['tax']),
                      'shipping_amount': amount_str(order['fee'] + order.get('shipping_fee', 0)), 'discount_amount': amount_str(order['discount']),
                      'updated_at': datetime.now(timezone.utc).isoformat(),
                      'items': [{'title': (i['name'] or 'Tyre')[:255], 'quantity': i['qty'],
                                 'unit_price': amount_str(i['price']), 'discount_amount': amount_str(i['discount']),
                                 'reference_id': i['sku'], 'category': 'Tyres', 'is_refundable': True}
                                for i in order['items']]},
            'meta': {'order_id': order['number']},
        })
    body = {'payment': payment, 'lang': 'en', 'merchant_code': code}
    if urls:
        body['merchant_urls'] = urls
    return body


def _rejection(body):
    products = ((body or {}).get('configuration') or {}).get('products') or {}
    return ((products.get('installments') or {}).get('rejection_reason')) or ''


def start_checkout(order, base_url, customer=None):
    """Tabby checkout session for an unpaid order -> (web_url, payment_id)."""
    first, last = names(order)
    n = order['number']
    buyer = {'name': f'{first} {last}'.strip(), 'email': order['email'], 'phone': phone(order['phone'])}
    urls = {'success': return_url(base_url, GID, n, 'success'), 'cancel': return_url(base_url, GID, n, 'cancel'),
            'failure': return_url(base_url, GID, n, 'failure')}
    status, body = _call('POST', '/checkout', _session(order['total'], buyer, order, urls))
    inst = (((body or {}).get('configuration') or {}).get('available_products') or {}).get('installments') or []
    url, pid = (inst[0].get('web_url') if inst else None), ((body or {}).get('payment') or {}).get('id')
    if status in (401, 403):        # wrong Secret Key / Merchant Code in Payment Gateways, not the customer
        raise PaymentError(f'Tabby refused our keys ({status}): {(body or {}).get("error") or body}',
                           'Tabby is not available right now. Please choose another payment method.')
    if status >= 300 or not url or not pid:
        reason = _rejection(body)
        raise PaymentError(f'Tabby checkout failed ({status}): {reason or body.get("error") or body.get("status")}',
                           (REASONS.get(reason, 'Tabby could not approve this order.') +
                            ' Please choose another payment method.'))
    return url, pid


def payment_state(payment_id):
    status, body = _call('GET', f'/payments/{payment_id}')
    state = str((body or {}).get('status') or '').lower() if status < 300 else ''
    if state in PAID:
        return 'paid', state
    if state in FAILED:
        return 'failed', state
    return 'pending', state


def available(total, email='', tel=''):
    """Tabby's pre-check for 'Hide methods if not available': can this buyer pay this total with Tabby?
    Cached for 10 minutes; any error counts as available (the real check happens at Place order)."""
    key = (amount_str(total), (email or '').lower(), phone(tel))
    hit = _precheck.get(key)
    if hit and time.time() - hit[0] < PRECHECK_SECONDS:
        return hit[1]
    buyer = {'email': email or 'customer@tyresvision.com', 'phone': phone(tel) or '+971500000001'}
    try:
        status, body = _call('POST', '/checkout', _session(total, buyer))
        ok = status < 300 and (body or {}).get('status') == 'created'
    except PaymentError:
        ok = True
    _precheck[key] = (time.time(), ok)
    return ok


def widget_keys():
    """What Tabby's card widget under the method needs (no secret): {'public_key', 'merchant_code'}."""
    _, public_key, code = _creds()
    return {'public_key': public_key, 'merchant_code': code}
