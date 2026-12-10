"""
Tabby, Tamara, Stripe and TotalPay checkout + verification, ported from tabby-process.php /
tamara-process.php / stripe-process.php / totalpay-process.php.

start_checkout() returns (redirect_url, gateway_reference, request_payload, response_body).
verify() asks the gateway itself whether a payment went through, so a hand-typed
success URL can never mark an order paid: returns 'paid', 'failed' or 'pending'.
"""
import hashlib
from datetime import datetime, timezone

import requests

from . import config

TIMEOUT = 30

TABBY_PAID = {'authorized', 'closed', 'captured'}
TABBY_FAILED = {'rejected', 'expired'}
TAMARA_PAID = {'approved', 'authorised', 'fully_captured', 'partially_captured'}
TAMARA_FAILED = {'declined', 'expired', 'canceled', 'cancelled'}
STRIPE_API = 'https://api.stripe.com/v1'


class GatewayError(Exception):
    pass


DEFAULT_APP_URL = 'https://www.tyresvision.com/quick-order-payment'


def _app_url():
    """Base of every gateway callback URL (success, cancel, failure, notify)."""
    return (config.get('APP_URL') or DEFAULT_APP_URL).rstrip('/')


def _merchant_urls():
    base = _app_url()
    return {'success': f'{base}/success', 'cancel': f'{base}/cancel', 'failure': f'{base}/failure'}


def _post(gateway, url, payload, api_key):
    try:
        resp = requests.post(url, json=payload, timeout=TIMEOUT, headers={
            'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json', 'Accept': 'application/json'})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event(gateway, {'request': payload, 'error': str(e)})
        raise GatewayError(f'{gateway} request failed: {e}') from e
    config.log_event(gateway, {'request': payload, 'status': resp.status_code, 'response': body})
    if resp.status_code >= 400:
        raise GatewayError(f'{gateway} returned HTTP {resp.status_code}')
    return body


def _get(gateway, url, api_key):
    try:
        resp = requests.get(url, timeout=TIMEOUT, headers={'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event(f'{gateway}_verify', {'url': url, 'error': str(e)})
        return None, None
    config.log_event(f'{gateway}_verify', {'url': url, 'status': resp.status_code, 'response': body})
    return resp.status_code, body


def _money(amount):
    return f'{float(amount):.2f}'


# --------------------------------------------------------------------------- Tabby

def _tabby_checkout(order_ref, o):
    endpoint, api_key = config.get('TABBY_API_ENDPOINT'), config.get('TABBY_API_KEY')
    if not endpoint or not api_key:
        raise GatewayError('Tabby is not configured in .env.quickpay.')
    app_name, currency = config.get('APP_NAME', 'TyresCart.ae'), config.get('CURRENCY', 'AED')
    car = ' '.join(str(v) for v in (o.get('car_make'), o.get('car_model'), o.get('car_year')) if v)
    summary = f"Vehicle: {car} | Plate: {o.get('car_plate') or ''}"
    payload = {
        'payment': {
            'amount': _money(o['amount']),
            'currency': currency,
            'description': f'Tabby Payment for {app_name} Order',
            'buyer': {'phone': o['phone'], 'email': o['email'], 'name': f"{o['customer_name']} .", 'dob': ''},
            'shipping_address': {'city': o['city'], 'address': o['city'], 'zip': '00000'},
            'order': {
                'tax_amount': '0.00', 'shipping_amount': '0.00', 'discount_amount': '0.00',
                'updated_at': datetime.now(timezone.utc).isoformat(),
                'reference_id': order_ref,
                'items': [{
                    'title': 'Tyre Order',
                    'description': f'Tyres from {app_name} | {summary}',
                    'quantity': 1,
                    'unit_price': _money(o['amount']),
                    'discount_amount': '0.00',
                    'reference_id': f'TABBY-{order_ref}',
                    'category': 'Tyres',
                    'is_refundable': True,
                }],
            },
            'meta': {'order_id': order_ref, 'customer': o['email'], 'car_plate': o.get('car_plate'),
                     'car_make': o.get('car_make'), 'car_model': o.get('car_model'), 'car_year': o.get('car_year')},
        },
        'lang': 'en',
        'merchant_code': config.get('TABBY_MERCHANT_CODE', 'tyrescart_uae'),
        'merchant_urls': _merchant_urls(),
    }
    body = _post('tabby', endpoint, payload, api_key)
    installments = ((body.get('configuration') or {}).get('available_products') or {}).get('installments') or []
    web_url = installments[0].get('web_url') if installments else None
    payment_id = (body.get('payment') or {}).get('id')
    if not web_url or not payment_id:
        raise GatewayError('Tabby did not return a checkout link (the customer may not be eligible).')
    return web_url, payment_id, payload, body


def tabby_payment_url(payment_id):
    endpoint = config.get('TABBY_API_ENDPOINT', 'https://api.tabby.ai/api/v2/checkout')
    base = endpoint.rsplit('/checkout', 1)[0]
    return f'{base}/payments/{payment_id}'


def _tabby_verify(payment_id):
    status_code, body = _get('tabby', tabby_payment_url(payment_id), config.get('TABBY_API_KEY'))
    status = str((body or {}).get('status') or '').lower()
    if status in TABBY_PAID:
        return 'paid'
    if status in TABBY_FAILED:
        return 'failed'
    return 'pending'


# --------------------------------------------------------------------------- Tamara

def _tamara_checkout(order_ref, o):
    endpoint, api_key = config.get('TAMARA_API_ENDPOINT'), config.get('TAMARA_API_KEY')
    if not endpoint or not api_key:
        raise GatewayError('Tamara is not configured in .env.quickpay.')
    app_name, currency = config.get('APP_NAME', 'TyresCart.ae'), config.get('CURRENCY', 'AED')
    country = config.get('COUNTRY', 'AE')
    order_number = config.get('ORDER_NUMBER') or order_ref
    money = {'amount': round(float(o['amount']), 2), 'currency': currency}
    zero = {'amount': 0, 'currency': currency}
    address = {'first_name': o['customer_name'], 'last_name': '.', 'line1': o['city'], 'city': o['city'],
               'country_code': country, 'phone_number': o['phone'], 'region': 'NA'}
    urls = _merchant_urls()
    payload = {
        'total_amount': money,
        'order_reference_id': order_ref,
        'order_number': order_number,
        'items': [{'name': 'Tyre Order', 'type': 'Physical', 'reference_id': f'RI-{order_number}',
                   'sku': f'SKU-{order_number}', 'quantity': 1, 'discount_amount': zero, 'tax_amount': zero,
                   'unit_price': money, 'total_amount': money}],
        'consumer': {'email': o['email'], 'first_name': o['customer_name'], 'last_name': '.',
                     'phone_number': o['phone']},
        'country_code': country,
        'description': f'Payment for {app_name} Order',
        'merchant_url': {'cancel': urls['cancel'], 'failure': urls['failure'], 'success': urls['success'],
                         'notification': f"{_app_url()}/notify/tamara"},
        'payment_type': 'PAY_BY_INSTALMENTS',
        'instalments': 3,
        'billing_address': address,
        'shipping_address': address,
        'platform': app_name,
        'shipping_amount': zero,
        'tax_amount': zero,
        'locale': 'en_US',
    }
    body = _post('tamara', endpoint, payload, api_key)
    checkout_url, order_id = body.get('checkout_url'), body.get('order_id')
    if not checkout_url or not order_id:
        raise GatewayError('Tamara did not return a checkout link.')
    return checkout_url, order_id, payload, body


def tamara_order_url(order_id):
    endpoint = config.get('TAMARA_API_ENDPOINT', 'https://api.tamara.co/checkout')
    base = endpoint.rsplit('/checkout', 1)[0]
    return f'{base}/merchants/orders/{order_id}'


def _tamara_verify(order_id):
    status_code, body = _get('tamara', tamara_order_url(order_id), config.get('TAMARA_API_KEY'))
    status = str((body or {}).get('status') or '').lower()
    if status in TAMARA_PAID:
        return 'paid'
    if status in TAMARA_FAILED:
        return 'failed'
    return 'pending'


# --------------------------------------------------------------------------- Stripe

def _stripe_checkout(order_ref, o):
    """Stripe Checkout session, card only. Like the PHP, the card is only authorised
    (capture_method=manual): the money is captured later from the Stripe dashboard."""
    api_key = config.get('STRIPE_SECRET_KEY')
    if not api_key:
        raise GatewayError('Stripe is not configured in .env.quickpay.')
    app_name, currency = config.get('APP_NAME', 'TyresCart.ae'), config.get('CURRENCY', 'AED').lower()
    base = _app_url()
    car = ' '.join(str(v) for v in (o.get('car_make'), o.get('car_model'), o.get('car_year')) if v)
    payload = {
        'payment_method_types[]': 'card',
        'mode': 'payment',
        'payment_intent_data[capture_method]': 'manual',
        # {CHECKOUT_SESSION_ID} is filled in by Stripe, so it must stay unencoded.
        'success_url': f'{base}/success?session_id={{CHECKOUT_SESSION_ID}}',
        'cancel_url': f'{base}/cancel?gateway=stripe&order_ref={order_ref}',
        'customer_email': o['email'],
        'client_reference_id': order_ref,
        'metadata[order_id]': order_ref,
        'metadata[customer]': o['email'],
        'metadata[phone]': o['phone'],
        'metadata[car]': car,
        'metadata[car_plate]': o.get('car_plate') or '',
        'line_items[0][price_data][currency]': currency,
        'line_items[0][price_data][product_data][name]': 'Tyre Order',
        'line_items[0][price_data][product_data][description]': f'Tyres from {app_name}',
        'line_items[0][price_data][unit_amount]': int(round(float(o['amount']) * 100)),
        'line_items[0][quantity]': 1,
    }
    try:
        resp = requests.post(f'{STRIPE_API}/checkout/sessions', data=payload, timeout=TIMEOUT,
                             headers={'Authorization': f'Bearer {api_key}'})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event('stripe', {'request': payload, 'error': str(e)})
        raise GatewayError(f'stripe request failed: {e}') from e
    config.log_event('stripe', {'request': payload, 'status': resp.status_code, 'response': body})
    if resp.status_code >= 400 or not body.get('url') or not body.get('id'):
        raise GatewayError(f'Stripe did not return a checkout link (HTTP {resp.status_code}).')
    return body['url'], body['id'], payload, body


def _stripe_verify(session_id):
    try:
        resp = requests.get(f'{STRIPE_API}/checkout/sessions/{session_id}', params={'expand[]': 'payment_intent'},
                            timeout=TIMEOUT, headers={'Authorization': f"Bearer {config.get('STRIPE_SECRET_KEY')}"})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event('stripe_verify', {'session': session_id, 'error': str(e)})
        return 'pending'
    intent = body.get('payment_intent') if isinstance(body.get('payment_intent'), dict) else {}
    config.log_event('stripe_verify', {'session': session_id, 'status': resp.status_code,
                                       'session_status': body.get('status'), 'payment_status': body.get('payment_status'),
                                       'intent_status': intent.get('status')})
    # With manual capture an approved card sits at requires_capture until it is captured.
    if body.get('payment_status') == 'paid' or intent.get('status') in ('requires_capture', 'succeeded'):
        return 'paid'
    if body.get('status') == 'expired' or intent.get('status') == 'canceled':
        return 'failed'
    return 'pending'


# --------------------------------------------------------------------------- TotalPay

TOTALPAY_DEFAULT_ENDPOINT = 'https://checkout.totalpay.global/api/v1/session'
TOTALPAY_PAID = {'settled'}
TOTALPAY_FAILED = {'decline', 'void', 'refund', 'reversal', 'chargeback'}


def totalpay_hash(*parts):
    """TotalPay signature: sha1(md5(UPPERCASE(concatenated fields + password))), hex digests."""
    joined = ''.join(str(p) for p in parts).upper()
    return hashlib.sha1(hashlib.md5(joined.encode('utf-8')).hexdigest().encode('ascii')).hexdigest()


def _totalpay_endpoint():
    return (config.get('TOTALPAY_API_ENDPOINT') or TOTALPAY_DEFAULT_ENDPOINT).rstrip('/')


def _totalpay_checkout(order_ref, o):
    """Hosted TotalPay checkout (card, Apple Pay, Google Pay), as totalpay-process.php.
    Our order_ref is TotalPay's order number, so it is also the reference we verify by."""
    api_key, password = config.get('TOTALPAY_KEY'), config.get('TOTALPAY_PASS')
    if not api_key or not password:
        raise GatewayError('TotalPay is not configured in .env.quickpay.')
    app_name, currency = config.get('APP_NAME', 'TyresCart.ae'), config.get('CURRENCY', 'AED').upper()
    amount, description = _money(o['amount']), f'Tyres from {app_name}'
    base = _app_url()
    name = o['customer_name'] if ' ' in o['customer_name'] else f"{o['customer_name']} {o['customer_name']}"
    payload = {
        'merchant_key': api_key,
        'operation': 'purchase',
        'methods': ['card', 'applepay', 'googlepay'],
        'order': {'number': order_ref, 'amount': amount, 'currency': currency, 'description': description},
        'success_url': f'{base}/success?gateway=totalpay&order_ref={order_ref}',
        'cancel_url': f'{base}/cancel?gateway=totalpay&order_ref={order_ref}',
        'expiry_url': f'{base}/cancel?gateway=totalpay&order_ref={order_ref}&expired=1',
        'customer': {'name': name, 'email': o['email']},
        'billing_address': {'country': config.get('COUNTRY', 'AE'), 'city': o['city'], 'address': o['city'],
                            'phone': o['phone']},
        'recurring_init': 'false',
        'hash': totalpay_hash(order_ref, amount, currency, description, password),
    }
    logged = {**payload, 'merchant_key': '***'}
    try:
        resp = requests.post(_totalpay_endpoint(), json=payload, timeout=TIMEOUT,
                             headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event('totalpay', {'request': logged, 'error': str(e)})
        raise GatewayError(f'totalpay request failed: {e}') from e
    config.log_event('totalpay', {'request': logged, 'status': resp.status_code, 'response': body})
    if resp.status_code >= 400 or not body.get('redirect_url'):
        raise GatewayError(f'TotalPay did not return a checkout link (HTTP {resp.status_code}).')
    return body['redirect_url'], order_ref, logged, body


def _totalpay_verify(order_ref):
    """Status by our order number. Unpaid sessions answer 'Order does not exist' (HTTP 400): pending."""
    api_key, password = config.get('TOTALPAY_KEY'), config.get('TOTALPAY_PASS')
    url = _totalpay_endpoint().rsplit('/session', 1)[0] + '/payment/status'
    try:
        resp = requests.post(url, timeout=TIMEOUT, json={
            'merchant_key': api_key, 'order_id': order_ref, 'hash': totalpay_hash(order_ref, password)})
        body = resp.json() if resp.content else {}
    except (requests.RequestException, ValueError) as e:
        config.log_event('totalpay_verify', {'order_ref': order_ref, 'error': str(e)})
        return 'pending'
    if isinstance(body, list):  # only when a `size` is requested; newest first
        body = body[0] if body else {}
    status = str(body.get('status') or '').lower()
    config.log_event('totalpay_verify', {'order_ref': order_ref, 'http': resp.status_code, 'status': status,
                                         'payment_id': body.get('payment_id'), 'reason': body.get('reason'),
                                         'error': body.get('error_message')})
    if status in TOTALPAY_PAID:
        return 'paid'
    if status in TOTALPAY_FAILED:
        return 'failed'
    return 'pending'


# --------------------------------------------------------------------------- dispatch

METHODS = {'tamara': 'Tamara', 'tabby': 'Tabby'}          # /quick-order-payment
CARD_METHODS = {'stripe': 'Credit / debit card'}          # /quick-order-payment-card-stripe
TOTALPAY_METHODS = {'totalpay': 'Credit / debit card'}    # /quick-order-payment-card
ALL_METHODS = {**METHODS, **CARD_METHODS, **TOTALPAY_METHODS}
CARD_GATEWAYS = ('stripe', 'totalpay')                    # shown to customers as "card"
_CHECKOUT = {'tabby': _tabby_checkout, 'tamara': _tamara_checkout, 'stripe': _stripe_checkout,
             'totalpay': _totalpay_checkout}
_VERIFY = {'tabby': _tabby_verify, 'tamara': _tamara_verify, 'stripe': _stripe_verify,
           'totalpay': _totalpay_verify}


def start_checkout(gateway, order_ref, order):
    return _CHECKOUT[gateway](order_ref, order)


def verify(gateway, reference):
    return _VERIFY[gateway](reference)
