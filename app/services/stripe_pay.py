"""
app/services/stripe_pay.py - Card payments through Stripe Checkout for the storefront cart (the Quick Pay pages
keep their own code in app/quickpay/). Interface and logging: services/pay_common.py.

Admin settings used (Klever Settings > Payment Gateways > Stripe):
  Stripe Api        API Mode + per mode: Secret Key (every API call), Webhook Signing Secret (webhook_ok());
                    Publishable Key is not needed by the hosted Checkout page; Debug
  Payment Settings  Payment Action: 'authorize' = card only authorised (capture later in the Stripe dashboard),
                    'capture' = charged at once; 3D Secure: 'always' asks for it on every card;
                    Let customers save cards: signed-in customers get a Stripe customer (found by our customer
                    id) and Checkout offers to save the card / shows saved cards (never for guests);
                    Statement Descriptor: the card statement suffix
  Stripe Checkout   Enabled, Title, Logo, New Order Status, countries, min / max total, Sort Order
"""
import hashlib
import hmac
import logging
import re
import time

import requests

from services import payment_config
from services.pay_common import PaymentError, TIMEOUT, dec, log, names, phone, return_url

logger = logging.getLogger(__name__)

GID = 'stripe'
API = 'https://api.stripe.com/v1'


def _secret():
    return (payment_config.credentials(GID).get('secret_key') or '').strip()


def configured():
    return bool(_secret())


def _call(method, path, data=None, params=None):
    key = _secret()
    if not key:
        raise PaymentError('Stripe keys are missing in Payment Gateways.',
                           'Card payment is not available right now. Please choose another payment method.')
    try:
        r = requests.request(method, API + path, data=data, params=params, timeout=TIMEOUT,
                             headers={'Authorization': f'Bearer {key}'})
        body = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as e:
        log(GID, f'{method} {path} failed', {'error': str(e), 'request': data})
        raise PaymentError(f'Stripe did not answer: {e}')
    log(GID, f'{method} {path}', {'status': r.status_code, 'request': data or params, 'response': body})
    return r.status_code, body


def _fils(v):
    return int(dec(v) * 100)


def _descriptor_suffix():
    """Statement Descriptor -> Stripe's card statement suffix: letters, digits and spaces, at most 22 characters,
    with at least one letter (anything else makes Stripe refuse the session)."""
    raw = payment_config.get(GID, 'stripe_payment', 'statement_descriptor') or ''
    text = re.sub(r'[^A-Za-z0-9 ]', '', raw).strip()[:22].strip()
    return text if re.search(r'[A-Za-z]', text) else ''


def _customer_id(customer, order):
    """Stripe customer of a signed-in customer (found by metadata tv_customer_id, else created)."""
    status, body = _call('GET', '/customers', params={'email': order['email'], 'limit': 20})
    for c in (body or {}).get('data') or []:
        if str((c.get('metadata') or {}).get('tv_customer_id')) == str(customer['id']):
            return c['id']
    first, last = names(order)
    status, body = _call('POST', '/customers', data={
        'email': order['email'], 'name': f'{first} {last}'.strip(), 'phone': phone(order['phone']),
        'metadata[tv_customer_id]': str(customer['id'])})
    if status >= 300 or not body.get('id'):
        raise PaymentError(f'Stripe customer could not be created ({status}).')
    return body['id']


def start_checkout(order, base_url, customer=None):
    """Stripe Checkout session for an unpaid order -> (checkout_url, session_id)."""
    n = order['number']
    authorize_only = payment_config.get(GID, 'stripe_payment', 'payment_action') == 'authorize'
    data = {
        'mode': 'payment',
        'payment_method_types[]': 'card',
        'locale': 'en',
        'adaptive_pricing[enabled]': 'false',       # charge in AED only, never a converted local currency
        'success_url': return_url(base_url, GID, n, 'success'),
        'cancel_url': return_url(base_url, GID, n, 'cancel'),
        'client_reference_id': n,
        'metadata[order_number]': n,
        'payment_intent_data[capture_method]': 'manual' if authorize_only else 'automatic',
        'payment_intent_data[description]': f'TyresVision order {n}',
        'payment_intent_data[metadata][order_number]': n,
    }
    if payment_config.get(GID, 'stripe_payment', 'three_d_secure') == 'always':
        data['payment_method_options[card][request_three_d_secure]'] = 'any'
    suffix = _descriptor_suffix()
    if suffix:
        data['payment_intent_data[statement_descriptor_suffix]'] = suffix
    if customer and payment_config.get(GID, 'stripe_payment', 'save_cards') == '1':
        data['customer'] = _customer_id(customer, order)
        data['saved_payment_method_options[payment_method_save]'] = 'enabled'
    else:
        data['customer_email'] = order['email']
    # One line per cart line at its final price (after offers), so the lines add up to the total exactly.
    lines = [(f"{i['name']} x {i['qty']}", i['subtotal']) for i in order['items']]
    if order.get('shipping_fee'):
        lines.append((f"Shipping fee ({order.get('shipping_fee_label') or 'Delivery'})", order['shipping_fee']))
    if order['fee']:
        lines.append((order['fee_label'] or 'Payment fee', order['fee']))
    for k, (name, amount) in enumerate(lines):
        data[f'line_items[{k}][quantity]'] = 1
        data[f'line_items[{k}][price_data][currency]'] = 'aed'
        data[f'line_items[{k}][price_data][unit_amount]'] = _fils(amount)
        data[f'line_items[{k}][price_data][product_data][name]'] = name[:250]
    status, body = _call('POST', '/checkout/sessions', data=data)
    if status >= 300 or not body.get('url') or not body.get('id'):
        err = (body or {}).get('error') or {}
        raise PaymentError(f"Stripe checkout failed ({status}): {err.get('message') or err.get('code') or ''}",
                           'Card payment could not be started. Please try again or choose another payment method.')
    return body['url'], body['id']


def payment_state(session_id):
    status, body = _call('GET', f'/checkout/sessions/{session_id}', params={'expand[]': 'payment_intent'})
    if status >= 300:
        return 'pending', ''
    intent = body.get('payment_intent') if isinstance(body.get('payment_intent'), dict) else {}
    istatus = intent.get('status') or ''
    # Authorise-only payments wait at requires_capture until captured in the Stripe dashboard: that is paid here.
    if body.get('payment_status') == 'paid' or istatus in ('requires_capture', 'succeeded'):
        return 'paid', istatus or 'paid'
    if body.get('status') == 'expired' or istatus == 'canceled':
        return 'failed', istatus or 'expired'
    return 'pending', istatus or body.get('status') or ''


def webhook_ok(payload, signature):
    """Stripe-Signature check (t=..., v1=...) with the Webhook Signing Secret, 5 minutes tolerance. With no secret
    saved the check is skipped: the webhook only makes us ask Stripe for the session's status."""
    secret = (payment_config.credentials(GID).get('webhook_secret') or '').strip()
    if not secret:
        return True
    try:
        parts = dict(p.split('=', 1) for p in str(signature or '').split(',') if '=' in p)
        stamp = int(parts.get('t', '0'))
    except ValueError:
        return False
    if abs(time.time() - stamp) > 300:
        return False
    want = hmac.new(secret.encode(), f'{stamp}.'.encode() + payload, hashlib.sha256).hexdigest()
    sigs = [v for k, v in (p.split('=', 1) for p in str(signature).split(',') if '=' in p) if k == 'v1']
    return any(hmac.compare_digest(want, s) for s in sigs)
