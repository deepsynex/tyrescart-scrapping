"""
/quick-order-payment pages (port of the PHP quick-order-payment app).

  GET  /quick-order-payment                 instalments form (?order_amount= pre-fills the amount)
  GET  /quick-order-payment-card            card form (TotalPay: card, Apple Pay, Google Pay), same fields
  GET  /quick-order-payment-card-stripe     card form (Stripe), same fields
  POST /quick-order-payment/pay             validate, save the order, redirect to the gateway
  GET  /quick-order-payment/success|cancel|failure   gateway return pages
  POST /quick-order-payment/notify/tabby|tamara|totalpay   gateway webhooks
Car make / model / year dropdowns use the site's own /api/vehicle-search/* endpoints.
"""
import re
import secrets
from decimal import Decimal, InvalidOperation

from flask import jsonify, redirect, render_template, request, session, url_for

from . import config, emails, gateways, store
from .service import DISPLAY_LABELS, confirm_payment, display_ref
from . import quickpay_bp, quickpay_card_bp, quickpay_totalpay_bp

CITIES = ['Abu Dhabi', 'Dubai', 'Sharjah', 'Ajman', 'Umm Al Quwain', 'Ras Al Khaimah', 'Fujairah', 'Al Ain']
MIN_AMOUNT = Decimal('10')

# The forms: the methods each offers and its amount limit (the PHP card pages capped at 20,000).
PAGES = {
    'instalments': {'endpoint': 'quickpay.form', 'methods': gateways.METHODS, 'max': Decimal('100000')},
    'card': {'endpoint': 'quickpay_card.card_form', 'methods': gateways.CARD_METHODS, 'max': Decimal('20000')},
    'totalpay_card': {'endpoint': 'quickpay_totalpay.totalpay_form', 'methods': gateways.TOTALPAY_METHODS,
                      'max': Decimal('20000')},
}
PAGE_OF_GATEWAY = {g: name for name, page in PAGES.items() for g in page['methods']}


def _page(name):
    return name if name in PAGES else 'instalments'


def _form_url(gateway):
    # The TotalPay page also answers at '/quick-order-payment-card/'; link the canonical, slash-less one.
    return url_for(PAGES[PAGE_OF_GATEWAY.get(gateway, 'instalments')]['endpoint']).rstrip('/') or '/'


@quickpay_bp.after_request
@quickpay_card_bp.after_request
@quickpay_totalpay_bp.after_request
def _no_cache(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


# --------------------------------------------------------------------------- form

def _render_form(page):
    errors = session.pop('qop_errors', {})
    old = session.pop('qop_old', {})
    if not old.get('amount') and request.args.get('order_amount'):
        try:
            if Decimal(request.args['order_amount']) > 0:
                old['amount'] = request.args['order_amount']
        except InvalidOperation:
            pass
    session['qop_csrf'] = secrets.token_hex(32)
    return render_template('quickpay/form.html', errors=errors, old=old, cities=CITIES, page=page,
                           methods=PAGES[page]['methods'], max_amount=PAGES[page]['max'],
                           csrf_token=session['qop_csrf'], robots_noindex=True)


@quickpay_bp.route('', methods=['GET'])
def form():
    return _render_form('instalments')


@quickpay_card_bp.route('', methods=['GET'])
def card_form():
    return _render_form('card')


@quickpay_totalpay_bp.route('', methods=['GET'])
@quickpay_totalpay_bp.route('/', methods=['GET'])  # the PHP page lived at /quick-order-payment-card/
def totalpay_form():
    return _render_form('totalpay_card')


def _validate(form_data, page):
    errors, clean = {}, {}
    method = form_data.get('payment_method', '')
    if method not in PAGES[page]['methods']:
        errors['payment_method'] = 'Please select a payment method.'
    try:
        amount = Decimal(form_data.get('amount', '')).quantize(Decimal('0.01'))
        if amount < MIN_AMOUNT:
            errors['amount'] = 'Minimum amount must be 10 AED.'
        elif amount > PAGES[page]['max']:
            errors['amount'] = f"Maximum amount is {PAGES[page]['max']:,.0f} AED."
        clean['amount'] = amount
    except InvalidOperation:
        errors['amount'] = 'Amount is required.'

    labels = {'first_name': 'Full Name', 'email': 'Email', 'phone_number': 'Mobile', 'city': 'City',
              'car_plate': 'Car Plate Number', 'car_make': 'Car Make', 'car_model': 'Car Model', 'car_year': 'Car Year'}
    for field, label in labels.items():
        value = (form_data.get(field) or '').strip()
        if not value:
            errors[field] = f'{label} is required.'
        clean[field] = value[:120]

    if clean['email'] and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', clean['email']):
        errors['email'] = 'Please enter a valid email address.'
    clean['phone_number'] = re.sub(r'\D', '', clean['phone_number'])
    if form_data.get('phone_number') and not clean['phone_number']:
        errors['phone_number'] = 'Please enter a valid mobile number.'
    if clean['city'] and clean['city'] not in CITIES:
        errors['city'] = 'Please select a city.'
    if clean['car_year']:
        if not clean['car_year'].isdigit() or not 1950 <= int(clean['car_year']) <= 2100:
            errors['car_year'] = 'Please enter a valid car year.'
    return method, clean, errors


@quickpay_bp.route('/pay', methods=['POST'])
def pay():
    old = {k: v for k, v in request.form.items() if k != 'csrf_token'}
    page = _page(request.form.get('page'))
    back = url_for(PAGES[page]['endpoint'])
    expected = session.pop('qop_csrf', None)
    if not expected or not secrets.compare_digest(expected, request.form.get('csrf_token', '')):
        session['qop_errors'] = {'__general': 'Session expired. Please try again.'}
        session['qop_old'] = old
        return redirect(back)

    method, clean, errors = _validate(request.form, page)
    if errors:
        session['qop_errors'], session['qop_old'] = errors, old
        return redirect(back)

    order = {
        'amount': clean['amount'], 'customer_name': clean['first_name'], 'email': clean['email'],
        'phone': clean['phone_number'], 'city': clean['city'], 'car_plate': clean['car_plate'],
        'car_make': clean['car_make'], 'car_model': clean['car_model'], 'car_year': int(clean['car_year']),
    }
    order_ref = store.create_order(method, order)
    try:
        redirect_url, reference, req_payload, resp_body = gateways.start_checkout(method, order_ref, order)
    except gateways.GatewayError as e:
        store.mark_error(order_ref, e)
        name = 'card' if method in gateways.CARD_GATEWAYS else gateways.ALL_METHODS[method]
        other = ' or choose another method' if len(PAGES[page]['methods']) > 1 else ''
        session['qop_errors'] = {'__general': f'Sorry, there was an error processing your {name} payment. Please try again{other}.'}
        session['qop_old'] = old
        return redirect(back)
    store.attach_gateway(order_ref, reference, req_payload, resp_body)
    return redirect(redirect_url, code=303)


# --------------------------------------------------------------------------- gateway returns

def _order_from_return():
    """Which order a gateway return URL refers to: Tamara sends orderId, Tabby payment_id,
    Stripe session_id on success and our own order_ref (with gateway=stripe) on cancel;
    TotalPay always comes back with gateway=totalpay&order_ref (checked first: TotalPay may
    also append its own payment_id, which must not be mistaken for Tabby's).
    Returns (gateway, order or None, reference as sent)."""
    args = request.args
    if args.get('gateway') == 'totalpay' and args.get('order_ref'):
        order = store.get_by_order_ref(args['order_ref'])
        return 'totalpay', (order if order and order['gateway'] == 'totalpay' else None), args['order_ref']
    if args.get('orderId'):
        gateway, reference = 'tamara', args['orderId']
    elif args.get('payment_id'):
        gateway, reference = 'tabby', args['payment_id']
    elif args.get('session_id'):
        gateway, reference = 'stripe', args['session_id']
    elif args.get('gateway') == 'stripe' and args.get('order_ref'):
        order = store.get_by_order_ref(args['order_ref'])
        return 'stripe', (order if order and order['gateway'] == 'stripe' else None), args['order_ref']
    else:
        return None, None, None
    return gateway, store.get_by_reference(gateway, reference), reference


def _result(kind, gateway, order, reference, reason=None):
    label, shown = display_ref(order) if order else (DISPLAY_LABELS.get(gateway), reference)
    return render_template('quickpay/result.html', kind=kind, order=order, robots_noindex=True, label=label,
                           reference=shown, reason=reason,
                           retry_url=emails.with_amount(_form_url(gateway), order['amount'] if order else None))


@quickpay_bp.route('/success')
def success():
    config.log_event('success', dict(request.args))
    gateway, order, reference = _order_from_return()
    verdict = confirm_payment(order, 'customer_return') if order else None
    if verdict == 'failed':
        return _result('failure', gateway, order, reference)
    return _result('success' if verdict == 'paid' else 'confirming', gateway, order, reference)


def _closed(kind):
    config.log_event(kind, dict(request.args))
    gateway, order, reference = _order_from_return()
    reason = None
    if kind == 'failure' and request.args.get('decline_type'):
        reason = request.args['decline_type'].replace('_', ' ')
    if order and store.set_status_if_pending(order['id'], 'cancelled' if kind == 'cancel' else 'failed'):
        label, shown = display_ref(order)
        emails.send_payment_email(kind, order['gateway'], label, shown, store.payload(order))
    return _result(kind, gateway, order, reference, reason)


@quickpay_bp.route('/cancel')
def cancel():
    return _closed('cancel')


@quickpay_bp.route('/failure')
def failure():
    return _closed('failure')


# --------------------------------------------------------------------------- webhooks

def _webhook(gateway, reference):
    """Never trust the webhook body: look the order up and ask the gateway for its real status."""
    order = store.get_by_reference(gateway, reference) if reference else None
    if order:
        confirm_payment(order, 'gateway_webhook')
    return jsonify({'status': 'received'})


@quickpay_bp.route('/notify/tabby', methods=['POST'])
def notify_tabby():
    data = request.get_json(silent=True) or {}
    config.log_event('tabby_notify', data)
    return _webhook('tabby', data.get('id') or (data.get('payment') or {}).get('id'))


@quickpay_bp.route('/notify/tamara', methods=['POST'])
def notify_tamara():
    data = request.get_json(silent=True) or {}
    config.log_event('tamara_notify', data)
    return _webhook('tamara', data.get('order_id'))


@quickpay_bp.route('/notify/totalpay', methods=['POST'])
def notify_totalpay():
    """TotalPay callback (form-encoded, set up in the TotalPay admin panel). Its signature is
    checked, then the order is confirmed through the status API like every other webhook.
    TotalPay ignores the response body but needs a 2xx, and does not retry."""
    data = request.form.to_dict() or (request.get_json(silent=True) or {})
    config.log_event('totalpay_notify', {k: v for k, v in data.items() if k not in ('card', 'card_token')})
    expected = gateways.totalpay_hash(data.get('id', ''), data.get('order_number', ''), data.get('order_amount', ''),
                                      data.get('order_currency', ''), data.get('order_description', ''),
                                      config.get('TOTALPAY_PASS') or '')
    if not data.get('hash') or not secrets.compare_digest(expected, str(data.get('hash'))):
        config.log_event('totalpay_notify', 'signature mismatch: ignored')
        return jsonify({'status': 'ignored'})
    return _webhook('totalpay', data.get('order_number'))
