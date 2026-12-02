"""
Quick Order Payment: payment-link pages at /quick-order-payment (Tabby / Tamara instalments),
/quick-order-payment-card (card payment through TotalPay) and /quick-order-payment-card-stripe
(card payment through Stripe).
Python port of TyresCart's PHP quick-order-payment apps; their settings live in their own
file, .env.quickpay (see env.quickpay.example), separate from the main .env.
"""
from flask import Blueprint

quickpay_bp = Blueprint('quickpay', __name__, url_prefix='/quick-order-payment')
# Only the card forms live in these two; they post to, and return through, the routes above.
quickpay_card_bp = Blueprint('quickpay_card', __name__, url_prefix='/quick-order-payment-card-stripe')
quickpay_totalpay_bp = Blueprint('quickpay_totalpay', __name__, url_prefix='/quick-order-payment-card')

from . import routes  # noqa: E402,F401  (registers the routes on the blueprint)
