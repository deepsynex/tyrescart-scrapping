"""
app/services/pay_common.py - What the storefront's online payment gateways share (tamara.py, tabby.py,
stripe_pay.py, totalpay.py; registry: online_payments.py).

Every gateway module offers the same calls:
  configured()                         its keys are filled in (Klever Settings > Payment Gateways)
  start_checkout(order, base_url, customer=None) -> (checkout_url, reference)
  payment_state(reference)             -> ('paid' | 'failed' | 'pending', the gateway's own status)
and raises PaymentError when a call fails. Keys always come from the admin (payment_config.credentials), never
from .env files. Debug = Yes in a gateway's Api group writes its API calls to logs/checkout/<gateway>-<date>.log
(keys and tokens left out).

GATEWAY_NOTIFY_BASIC_AUTH (.env, optional, e.g. on a QA site behind nginx Basic Auth): 'user:password' put into
the webhook URLs we hand to a gateway (notify_url), so its server-to-server calls get past the password prompt.
Customers' browsers never get it: return URLs stay plain.
"""
import json
import logging
import os
import re
from urllib.parse import quote
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from services import payment_config

logger = logging.getLogger(__name__)

TIMEOUT = 30
LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'logs', 'checkout')
SECRET_WORDS = ('key', 'token', 'secret', 'password', 'hash', 'authorization')


class PaymentError(Exception):
    """message: for the log and the order history; customer_message: safe to show at checkout."""

    def __init__(self, message, customer_message=None):
        super().__init__(message)
        self.customer_message = customer_message or \
            'The payment could not be started. Please try again or choose another payment method.'


def _scrub(data):
    if isinstance(data, str):
        return re.sub(r'//[^/@\s]+@', '//***@', data)        # Basic Auth in a webhook URL
    if isinstance(data, dict):
        return {k: ('***' if any(w in str(k).lower() for w in SECRET_WORDS) else _scrub(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [_scrub(v) for v in data]
    return data


def log(gateway, event, data):
    """Write one API call to logs/checkout/<gateway>-<date>.log when the gateway's Debug setting is Yes."""
    group = payment_config.API_GROUP.get(gateway)
    if not group or payment_config.get(gateway, group, 'debug') != '1':
        return
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, f'{gateway}-{datetime.now():%Y-%m-%d}.log'), 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'at': datetime.now().isoformat(timespec='seconds'), 'event': event,
                                 'data': _scrub(data)}, default=str) + '\n')
    except OSError:
        logger.exception('Could not write the %s log', gateway)


def return_url(base_url, gateway, number, result):
    """Where the gateway sends the customer back: /checkout/<gateway>/return/<number>/<success|cancel|failure>.
    The result is in the path because some gateways add their own ?query to the URL."""
    return f'{base_url}/checkout/{gateway}/return/{number}/{result}'


def notify_url(base_url, gateway):
    """The gateway's webhook URL /checkout/<gateway>/notify, with GATEWAY_NOTIFY_BASIC_AUTH when it is set."""
    url = f'{base_url}/checkout/{gateway}/notify'
    auth = (os.getenv('GATEWAY_NOTIFY_BASIC_AUTH') or '').strip()
    if auth and ':' in auth:
        user, password = auth.split(':', 1)
        url = re.sub(r'^(https?://)', lambda m: f"{m.group(1)}{quote(user, safe='')}:{quote(password, safe='')}@", url)
    return url


def dec(v):
    return Decimal(str(v or 0)).quantize(Decimal('0.01'), ROUND_HALF_UP)


def amount_str(v):
    return f'{dec(v):.2f}'


def phone(v):
    """'+971 501234567' -> '+971501234567'."""
    return ''.join(ch for ch in str(v or '') if ch.isdigit() or ch == '+')


def names(order):
    b = order['billing'] or {}
    return (b.get('first_name') or 'Customer').strip(), (b.get('last_name') or '').strip()


def order_status_for(gateway, default='pending'):
    """The order status a paid order of this gateway gets (its checkout group's New Order Status; Tabby: its
    'Status on payment authorization')."""
    if gateway == 'tabby':
        tabby = {'processing': 'processing', 'pending': 'pending', 'complete': 'confirmed', 'canceled': 'cancelled'}
        return tabby.get(payment_config.get('tabby', 'tabby_api', 'auth_status') or '', default)
    return payment_config.get(gateway, payment_config.CHECKOUT_GROUP.get(gateway, ''), 'order_status') or default
