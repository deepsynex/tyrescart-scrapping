"""
Quick Order Payment: payment-link pages at /quick-order-payment (Tabby / Tamara instalments)
and /quick-order-payment-card-stripe (card payment through Stripe).
Python port of TyresCart's PHP quick-order-payment apps; their settings live in their own
file, .env.quickpay (see env.quickpay.example), separate from the main .env.
"""
from flask import Blueprint

quickpay_bp = Blueprint('quickpay', __name__, url_prefix='/quick-order-payment')
# Only the card form lives here; it posts to, and returns through, the routes above.
quickpay_card_bp = Blueprint('quickpay_card', __name__, url_prefix='/quick-order-payment-card-stripe')

from . import routes  # noqa: E402,F401  (registers the routes on the blueprint)
