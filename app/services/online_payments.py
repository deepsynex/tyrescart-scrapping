"""
app/services/online_payments.py - The storefront's online payment gateways by id (the checkout group ids of
Klever Settings > Payment Gateways). Each module has the interface in services/pay_common.py.
"""
from services import stripe_pay, tabby, tamara, totalpay
from services.pay_common import PaymentError  # noqa: F401  (re-exported for callers)

GATEWAYS = {'tamara': tamara, 'tabby': tabby, 'stripe': stripe_pay, 'totalpay': totalpay}
NAMES = {'tamara': 'Tamara', 'tabby': 'Tabby', 'stripe': 'Stripe', 'totalpay': 'TotalPay'}
INSTALMENTS = {'tamara', 'tabby'}       # pay-later gateways (4 payments); the others take a card


def get(gid):
    return GATEWAYS.get(gid)


def configured(gid):
    g = GATEWAYS.get(gid)
    return bool(g and g.configured())
