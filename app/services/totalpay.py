"""
app/services/totalpay.py - Card / Apple Pay / Google Pay through TotalPay's hosted checkout for the storefront cart
(the Quick Pay pages keep their own code in app/quickpay/). Interface and logging: services/pay_common.py.

Admin settings used (Klever Settings > Payment Gateways > TotalPay):
  TotalPay Api      API Mode + per mode: Merchant Key, Merchant Password (signs every request), API Endpoint; Debug
  Payment Options   Bank Card / Apple Pay / Google Pay: the methods offered on TotalPay's page
  TotalPay Checkout Enabled, Title, Logo, New Order Status, countries, min / max total, Sort Order

TotalPay knows the payment by the order number we send. Each attempt sends "<order number>-<6 hex>" (stored as
the order's payment_reference), so a number is never sent twice, also across sites sharing a merchant account.
"""
import hashlib
import logging
import secrets

import requests

from services import payment_config
from services.pay_common import PaymentError, TIMEOUT, amount_str, log, names, phone, return_url

logger = logging.getLogger(__name__)

GID = 'totalpay'
DEFAULT_ENDPOINT = 'https://checkout.totalpay.global/api/v1/session'
PAID = {'settled'}
FAILED = {'decline', 'declined', 'void', 'refund', 'reversal', 'chargeback'}
METHODS = ('card', 'applepay', 'googlepay')


def _creds():
    c = payment_config.credentials(GID)
    return ((c.get('endpoint') or DEFAULT_ENDPOINT).strip().rstrip('/'),
            (c.get('merchant_key') or '').strip(), (c.get('password') or '').strip())


def configured():
    _, key, password = _creds()
    return bool(key and password)


def sign(*parts):
    """TotalPay signature: sha1(md5(UPPERCASE(fields joined + password))), hex digests."""
    joined = ''.join(str(p) for p in parts).upper()
    return hashlib.sha1(hashlib.md5(joined.encode('utf-8')).hexdigest().encode('ascii')).hexdigest()


def _post(url, payload):
    try:
        r = requests.post(url, json=payload, timeout=TIMEOUT,
                          headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        body = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as e:
        log(GID, f'POST {url} failed', {'error': str(e), 'request': payload})
        raise PaymentError(f'TotalPay did not answer: {e}')
    log(GID, f'POST {url}', {'status': r.status_code, 'request': payload, 'response': body})
    return r.status_code, body


def start_checkout(order, base_url, customer=None):
    """TotalPay hosted checkout session for an unpaid order -> (redirect_url, the order number sent)."""
    endpoint, key, password = _creds()
    if not key or not password:
        raise PaymentError('TotalPay keys are missing in Payment Gateways.',
                           'Card payment is not available right now. Please choose another payment method.')
    n = order['number']
    ref = f'{n}-{secrets.token_hex(3).upper()}'
    amount, currency, description = amount_str(order['total']), 'AED', f'TyresVision order {n}'
    methods = [m for m in METHODS if payment_config.get(GID, 'totalpay_options', m) != '0'] or ['card']
    first, last = names(order)
    b = order['billing'] or {}
    payload = {
        'merchant_key': key,
        'operation': 'purchase',
        'methods': methods,
        'order': {'number': ref, 'amount': amount, 'currency': currency, 'description': description},
        'success_url': return_url(base_url, GID, n, 'success'),
        'cancel_url': return_url(base_url, GID, n, 'cancel'),
        'expiry_url': return_url(base_url, GID, n, 'failure'),
        'customer': {'name': f'{first} {last or first}', 'email': order['email']},
        'billing_address': {'country': 'AE', 'city': b.get('city') or 'Dubai',
                            'address': b.get('address') or b.get('city') or 'UAE', 'phone': phone(order['phone'])},
        'recurring_init': 'false',
        'hash': sign(ref, amount, currency, description, password),
    }
    status, body = _post(endpoint, payload)
    if status >= 300 or not body.get('redirect_url'):
        detail = body.get('error_message') or body.get('message') or (body.get('errors') if isinstance(body, dict) else '')
        raise PaymentError(f'TotalPay checkout failed ({status}): {detail}',
                           'Card payment could not be started. Please try again or choose another payment method.')
    return body['redirect_url'], ref


def payment_state(ref):
    """Status by the order number we sent. An unpaid session answers 'Order does not exist': pending."""
    endpoint, key, password = _creds()
    status, body = _post(endpoint.rsplit('/session', 1)[0] + '/payment/status',
                         {'merchant_key': key, 'order_id': ref, 'hash': sign(ref, password)})
    if isinstance(body, list):
        body = body[0] if body else {}
    state = str((body or {}).get('status') or '').lower()
    if state in PAID:
        return 'paid', state
    if state in FAILED:
        return 'failed', state
    return 'pending', state
