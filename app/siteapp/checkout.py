"""
app/siteapp/checkout.py - Placing an order from the cart drawer (static/js/cart.js), and the order success page.

  POST /api/checkout/place-order     {request_key, items: [{sku, qty, price, offer}], fitting, contact, terms}
                                     -> {success, order: {number, url}}; 409 code=cart_changed with current prices
  GET  /checkout                     Full-page checkout: the drawer's steps as a normal, scrollable page
  GET  /checkout/success/<number>    "Thank you" page; only for the browser that placed the order or its customer
  GET  /checkout/receipt/<number>    Printable receipt (opens the print dialog); same access rule as the success page
  GET  /checkout/<gateway>/return/<number>/<success|cancel|failure>
                                     an online gateway (tamara, tabby, stripe, totalpay) sends the customer back
                                     here; the real status is asked from the gateway, then ->
                                     /checkout/payment/success|cancelled|failed/<number>
  GET  /checkout/payment/success/<number>             "Payment successful" (the thank-you page of a paid order)
  GET  /checkout/payment/cancelled|failed/<number>    the payment did not go through; the cart is still saved
  POST /checkout/tamara/notify       Tamara webhook (tamaraToken JWT checked with the Notification Token)
  POST /checkout/stripe/notify       Stripe webhook (Stripe-Signature checked with the Webhook Signing Secret)

An online order: place-order saves it unpaid and answers {success, order, redirect: <the gateway's checkout URL>};
the order email goes out only once the gateway confirms the payment. Gateways: services/online_payments.py, with
every key and option from Klever Settings > Payment Gateways.

Needs the X-CSRF-Token from /api/account/me (the same token the cart's sign-in uses). Guests can order; a
signed-in customer's order is linked to their account. Pricing and checks: services/orders.py.
"""
import logging
import secrets
import threading
import time

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, session

from models import customer as customers
from services import online_payments, orders, stripe_pay, tamara, tyrescart_orders

logger = logging.getLogger(__name__)
checkout_bp = Blueprint('checkout', __name__)

ORDERS_PER_IP = 5            # at most this many orders ...
ORDERS_WINDOW_SECONDS = 600  # ... per IP in this many seconds
_recent = {}                 # ip -> [timestamps of orders placed]


def _ip():
    return (request.headers.get('X-Forwarded-For', request.remote_addr) or '').split(',')[0].strip()


def _base_url():
    """https://host of this site, for links that leave it (Tamara's return / webhook URLs). Behind nginx the app
    itself is reached over http, so the scheme comes from X-Forwarded-Proto."""
    base = request.host_url.rstrip('/')
    if request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip() == 'https' and base.startswith('http://'):
        base = 'https://' + base[len('http://'):]
    return base


def _too_many(ip):
    now = time.time()
    stamps = [t for t in _recent.get(ip, []) if now - t < ORDERS_WINDOW_SECONDS]
    _recent[ip] = stamps
    return len(stamps) >= ORDERS_PER_IP


@checkout_bp.route('/api/checkout/place-order', methods=['POST'])
def place_order():
    sent = request.headers.get('X-CSRF-Token', '')
    if not sent or not secrets.compare_digest(sent, session.get('account_csrf', '')):
        return jsonify({'success': False, 'error': 'Your session expired. Refresh the page and try again.'}), 403
    ip = _ip()
    if _too_many(ip):
        return jsonify({'success': False, 'error': 'Too many orders from this connection. Please call or WhatsApp us.'}), 429
    cid = session.get('customer_id')
    customer = customers.get(cid) if cid else None
    try:
        order = orders.place(request.get_json(silent=True) or {}, customer_id=customer['id'] if customer else None, ip=ip)
    except orders.OrderError as e:
        return jsonify({'success': False, 'error': e.message, 'field': e.field, 'code': e.code, **e.extra}), e.status
    except Exception:
        logger.exception('Placing an order failed')
        return jsonify({'success': False, 'error': 'We could not place your order. Please try again, or call or WhatsApp us.'}), 500

    _recent.setdefault(ip, []).append(time.time())
    placed = [n for n in session.get('placed_orders', []) if n != order['number']][-9:] + [order['number']]
    session['placed_orders'] = placed
    if customer and not customer.get('phone'):
        customers.update_profile(customer['id'], phone=order['phone'], city=order['billing'].get('city'))

    base = _base_url()
    answer = {'number': order['number'], 'total': order['total'], 'url': f"/checkout/success/{order['number']}"}
    if order['online']:
        if order['payment_status'] == 'paid':          # the same request again, after paying
            return jsonify({'success': True, 'order': answer})
        if order['payment_status'] != 'pending':
            return jsonify({'success': False, 'code': 'payment_failed', 'field': 'payment',
                            'error': 'That payment was cancelled. Place the order again to pay.'}), 409
        url = order['payment_url']
        if not url:
            gateway = online_payments.get(order['payment_method'])
            try:
                url, ref = gateway.start_checkout(order, base, customer=customer)
            except online_payments.PaymentError as e:
                logger.warning('Order %s: %s', order['number'], e)
                orders.mark_payment_failed(order, f"{order['gateway_name']} checkout could not start: {e}")
                return jsonify({'success': False, 'code': 'payment_failed', 'field': 'payment',
                                'error': e.customer_message}), 400
            orders.set_payment_link(order['id'], ref, url)
        return jsonify({'success': True, 'order': answer, 'redirect': url})

    _send_confirmation(order, base)
    return jsonify({'success': True, 'order': answer})


def _send_confirmation(order, base):
    """The order email, in the background so a slow or failing mail server never holds up the customer.
    Called for a Cash on Delivery order once placed and an online one once paid: the moment the order is also
    sent to Tyrescart (services/tyrescart_orders.py, on when TYRESCART_ORDER_SYNC=1 in .env)."""
    app = current_app._get_current_object()

    def mail():
        with app.app_context():
            orders.send_confirmation(order, base)
    threading.Thread(target=mail, daemon=True).start()
    tyrescart_orders.push_in_background(order['id'])


def _sync_payment(order, cancelled=False):
    """Ask the order's gateway how its payment stands and record it -> 'paid' | 'failed' | 'pending'.
    cancelled: the customer came back through the gateway's cancel / failure link."""
    if order['payment_status'] == 'paid':
        return 'paid'
    gateway, name = online_payments.get(order['payment_method']), order['gateway_name']
    if not gateway or not order['payment_reference']:
        return order['payment_status'] if order['payment_status'] == 'failed' else 'pending'
    try:
        state, status = gateway.payment_state(order['payment_reference'])
    except online_payments.PaymentError as e:
        logger.warning('%s status check for %s failed: %s', name, order['number'], e)
        state, status = 'pending', ''
    if state == 'paid':
        if orders.mark_paid(order, status):
            _send_confirmation(orders.get(order['id']), _base_url())
        return 'paid'
    if state == 'failed':
        orders.mark_payment_failed(order, f'{name} payment {status}.')
        return 'failed'
    if cancelled:
        orders.mark_payment_failed(order, f'{name} payment cancelled by the customer.')
        return 'failed'
    return order['payment_status'] if order['payment_status'] == 'failed' else 'pending'


def _my_order(number):
    """(order, None) when this browser placed the order or it belongs to the signed-in customer, else (None, redirect)."""
    order = orders.get_by_number(number)
    if not order:
        abort(404)
    cid = session.get('customer_id')
    mine = number in session.get('placed_orders', []) or (cid and order['customer_id'] == cid)
    if not mine:
        return None, redirect('/account#orders' if cid else '/')
    return order, None


@checkout_bp.route('/checkout/<gateway>/return/<number>', methods=['GET'])
@checkout_bp.route('/checkout/<gateway>/return/<number>/<result>', methods=['GET'])
def payment_return(gateway, number, result=None):
    """Back from the gateway's page. Nothing in this URL is trusted: the gateway itself is asked."""
    order = orders.get_by_number(number)
    if not order or gateway not in online_payments.GATEWAYS or order['payment_method'] != gateway:
        abort(404)
    result = result or request.args.get('result')          # older Tamara links: ?result=
    # Only the browser that placed the order may cancel it; anyone else just gets the status checked.
    mine = number in session.get('placed_orders', [])
    cancelled = mine and result in ('cancel', 'failure')
    state = _sync_payment(order, cancelled=cancelled)
    if state == 'failed':
        return redirect(f'/checkout/payment/{_failed_state(number)}/{number}')
    return redirect(f'/checkout/payment/success/{number}')


def _failed_state(number):
    """'cancelled' when the customer cancelled the payment, else 'failed' (declined, expired, could not start)."""
    order = orders.get_by_number(number)
    notes = ' '.join(h['comment'] for h in (order or {}).get('history', []) if h['status'] == 'cancelled')
    return 'cancelled' if 'cancelled by the customer' in notes else 'failed'


@checkout_bp.route('/checkout/tamara/notify', methods=['POST'])
def tamara_notify():
    auth = request.headers.get('Authorization', '')
    token = request.args.get('tamaraToken') or (auth[7:] if auth.lower().startswith('bearer ') else '')
    if not tamara.notification_ok(token):
        logger.warning('Tamara webhook with a bad token from %s', _ip())
        return jsonify({'success': False}), 401
    data = request.get_json(silent=True) or {}
    order = orders.get_by_payment_reference('tamara', data.get('order_id'))
    if not order:
        return jsonify({'success': True, 'ignored': True})
    return jsonify({'success': True, 'payment': _sync_payment(order)})


@checkout_bp.route('/checkout/stripe/notify', methods=['POST'])
def stripe_notify():
    """Stripe webhook (checkout.session.completed / async_payment_succeeded / async_payment_failed / expired)."""
    if not stripe_pay.webhook_ok(request.get_data(), request.headers.get('Stripe-Signature', '')):
        logger.warning('Stripe webhook with a bad signature from %s', _ip())
        return jsonify({'success': False}), 400
    obj = ((request.get_json(silent=True) or {}).get('data') or {}).get('object') or {}
    if obj.get('object') != 'checkout.session':
        return jsonify({'success': True, 'ignored': True})
    order = orders.get_by_payment_reference('stripe', obj.get('id'))
    if not order:
        return jsonify({'success': True, 'ignored': True})
    return jsonify({'success': True, 'payment': _sync_payment(order)})


@checkout_bp.route('/checkout/<gateway>/notify', methods=['POST'])
def gateway_notify(gateway):
    """Tabby / TotalPay callbacks. The body only says which payment changed; its status is asked from the gateway
    itself, so a forged call can at most make us check a payment again."""
    if gateway not in ('tabby', 'totalpay'):
        abort(404)
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    ref = data.get('id') if gateway == 'tabby' else data.get('order_number')
    order = orders.get_by_payment_reference(gateway, ref) if ref else None
    if not order:
        return jsonify({'success': True, 'ignored': True})
    return jsonify({'success': True, 'payment': _sync_payment(order)})


@checkout_bp.route('/checkout', methods=['GET'])
def checkout_page():
    """Full-page checkout: the cart drawer's four steps in the page itself (Client/checkout.html). The cart lives
    in the browser (localStorage, static/js/cart.js), so there is nothing to load here. checkout_page tells
    layout.html to leave the drawer out. With Klever Settings > Checkout Config set to the cart drawer, it sends
    the shopper to the drawer instead (/#checkout opens it at the Contact step), keeping ?account_error."""
    from models.setting import Setting
    if Setting.get_checkout_settings()['checkout_type'] != 'page':
        qs = request.query_string.decode('utf-8', 'ignore')
        return redirect(f"/{'?' + qs if qs else ''}#checkout")
    return render_template('Client/checkout.html', checkout_page=True, robots_noindex=True)


@checkout_bp.route('/checkout/success/<number>', methods=['GET'])
@checkout_bp.route('/checkout/payment/success/<number>', methods=['GET'])
def order_success(number):
    order, away = _my_order(number)
    if away:
        return away
    if order['online'] and order['payment_status'] == 'pending':
        _sync_payment(order)          # the webhook may not have arrived yet
        order = orders.get(order['id'])
    if order['online'] and order['payment_status'] == 'failed':
        return redirect(f'/checkout/payment/{_failed_state(number)}/{number}')
    return render_template('Client/order_success.html', order=order, signed_in=bool(session.get('customer_id')),
                           robots_noindex=True)


@checkout_bp.route('/checkout/payment/<state>/<number>', methods=['GET'])
def payment_result(state, number):
    """'Payment cancelled' / 'Payment failed' page of an online order that was not paid."""
    if state not in ('cancelled', 'failed'):
        abort(404)
    order, away = _my_order(number)
    if away:
        return away
    if not order['online'] or order['payment_status'] != 'failed':
        return redirect(f'/checkout/payment/success/{number}')   # paid, Cash on Delivery or still waiting
    if state != _failed_state(number):
        return redirect(f'/checkout/payment/{_failed_state(number)}/{number}')
    return render_template('Client/payment_result.html', order=order, state=state, robots_noindex=True)


@checkout_bp.route('/checkout/receipt/<number>', methods=['GET'])
def order_receipt(number):
    order, away = _my_order(number)
    if away:
        return away
    if order['online'] and order['payment_status'] != 'paid':
        return redirect(f'/checkout/success/{number}')
    order['history'] = [h for h in order['history'] if h['customer_visible']]
    return render_template('Client/order_receipt.html', order=order, signed_in=bool(session.get('customer_id')),
                           autoprint=request.args.get('print') != '0')
