"""
app/siteapp/account.py - Storefront customer accounts: sign up, sign in, sign out, forgot / reset
password, and Sign in with Google. Used by the cart drawer's checkout (static/js/cart.js).

  GET  /api/account/me                 signed-in customer (or null), a CSRF token, whether Google is on
  POST /api/account/register           {email, password, first_name, last_name} -> also emails a welcome
                                       (customer_welcome template; Google sign-ups get it too)
  POST /api/account/login              {email, password}
  POST /api/account/logout
  POST /api/account/forgot-password    {email}  -> emails a reset link (customer_password_reset template)
  GET  /account/reset-password?token=  page to choose a new password
  POST /api/account/reset-password     {token, password}
  GET  /login?next=/path               login page (Welcome Back); /register opens on Create Account
                                       (/account/login and /account/register redirect to them)
  GET  /account/google?next=/path      start Sign in with Google
  GET  /account/google/callback        Google returns here

The signed-in customer is session['customer_id'] (admin logins use other keys and are untouched).
POSTs need the X-CSRF-Token header from /api/account/me. Google needs GOOGLE_CLIENT_ID and
GOOGLE_CLIENT_SECRET in .env (and GOOGLE_REDIRECT_URI when the public URL differs from the
request's); without them the Google button is hidden.
"""
import base64
import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import requests
from flask import Blueprint, g, jsonify, redirect, render_template, request, session

from models import customer as customers
from services import orders as orders_service

logger = logging.getLogger(__name__)
account_bp = Blueprint('account', __name__)

MIN_PASSWORD = 8
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCK_SECONDS = 15 * 60
FORGOT_GAP_SECONDS = 60
_EMAIL_RE = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]{2,}$')
# Countries offered on the Create Account page: (code, name, phone dial code).
COUNTRIES = [('AE', 'United Arab Emirates', '+971'), ('SA', 'Saudi Arabia', '+966'), ('OM', 'Oman', '+968'),
             ('QA', 'Qatar', '+974'), ('KW', 'Kuwait', '+965'), ('BH', 'Bahrain', '+973')]
DIAL_CODES = {c[2] for c in COUNTRIES}
_login_attempts = {}   # email -> [failed count, locked until]
_forgot_sent = {}      # email -> last sent time

GOOGLE_AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'


# ---------------------------------------------------------------------------- helpers

def _google_config():
    cid, secret = os.getenv('GOOGLE_CLIENT_ID', '').strip(), os.getenv('GOOGLE_CLIENT_SECRET', '').strip()
    return (cid, secret) if cid and secret else (None, None)


def _redirect_uri():
    return os.getenv('GOOGLE_REDIRECT_URI', '').strip() or request.host_url.rstrip('/') + '/account/google/callback'


def _csrf_token():
    if not session.get('account_csrf'):
        session['account_csrf'] = secrets.token_urlsafe(24)
    # The token belongs to this visitor's session: a page carrying it must not be cached
    # (app.py after_request sends no-store). Cloudflare kept /login and /register on QA and served
    # one visitor's token to everyone, so sign-in failed with "Your session expired".
    g.account_csrf_in_response = True
    return session['account_csrf']


def _csrf_ok():
    sent = request.headers.get('X-CSRF-Token', '')
    return bool(sent) and secrets.compare_digest(sent, session.get('account_csrf', ''))


def _body():
    return request.get_json(silent=True) or {}


def _fail(message, status=400, field=None):
    return jsonify({'success': False, 'error': message, 'field': field}), status


def _sign_in(row, remember=True):
    session['customer_id'] = row['id']
    # Remember me: a 7-day cookie; otherwise the sign-in ends when the browser closes.
    session.permanent = bool(remember)
    session['account_csrf'] = secrets.token_urlsafe(24)  # fresh token after signing in
    customers.record_login(row['id'], request.headers.get('X-Forwarded-For', request.remote_addr),
                           request.headers.get('User-Agent'))


def _me():
    cid = session.get('customer_id')
    row = customers.get(cid) if cid else None
    if cid and not row:
        session.pop('customer_id', None)
    return row


def _safe_next(path):
    """Only same-site relative paths, so the redirect can't send people elsewhere."""
    p = str(path or '/')
    parsed = urlparse(p)
    if parsed.scheme or parsed.netloc or not p.startswith('/') or p.startswith('//'):
        return '/'
    return p


def _phone_value(d):
    """'+971 501234567' from dial_code + phone -> ((error, status, field) or None, value)."""
    dial = str(d.get('dial_code') or '+971').strip()
    digits = re.sub(r'\D', '', str(d.get('phone') or ''))
    if dial not in DIAL_CODES:
        return ('Choose a country code for your phone number.', 400, 'phone'), ''
    if dial == '+971':
        digits = digits[3:] if digits.startswith('971') else digits.lstrip('0')
        if not re.fullmatch(r'5\d{8}', digits):
            return ('Enter a UAE mobile number, e.g. 5XXXXXXXX.', 400, 'phone'), ''
    elif not 7 <= len(digits) <= 10:
        return ('Enter a valid phone number.', 400, 'phone'), ''
    return None, f'{dial} {digits}'


def _address_value(d):
    """street, city, state, country -> ((error, status, field) or None, dict)."""
    country = str(d.get('country') or '').strip().upper()
    if country not in {c[0] for c in COUNTRIES}:
        return ('Choose your country.', 400, 'country'), {}
    for key, label in (('street', 'street address'), ('city', 'city'), ('state', 'state / province')):
        if not str(d.get(key) or '').strip():
            return (f'Enter your {label}.', 400, key), {}
    return None, {'street': str(d['street']).strip()[:255], 'city': str(d['city']).strip()[:60],
                  'state': str(d['state']).strip()[:100], 'country': country}


def _profile_details(d):
    """Phone and address of the Create Account form -> ((error, status, field) or None, cleaned dict)."""
    problem, phone = _phone_value(d)
    if problem:
        return problem, {}
    problem, address = _address_value(d)
    if problem:
        return problem, {}
    return None, {'phone': phone, **address, 'newsletter': bool(d.get('newsletter'))}


WELCOME_EMAIL_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                  'templates', 'Client', 'email-desing', 'welcome-email.html')
WELCOME_SUBJECT = 'Welcome to TyresVision! Your account is ready'


def _send_welcome_email(row):
    """Welcome email for a new account: email template `customer_welcome` (Settings > Email Templates,
    added by init_db). Where the database has no such template yet, the design file
    templates/Client/email-desing/welcome-email.html is used. Sent in the background so a slow or failing
    mail server never delays or breaks the sign-up; a failure is only logged."""
    base = request.host_url.rstrip('/')
    name = ' '.join(x for x in (row.get('first_name'), row.get('last_name')) if x) or 'there'
    context = {'customer_name': name, 'customer_email': row['email'], 'login_link': f'{base}/account',
               'shop_link': f'{base}/tyres', 'base_url': base, 'assets_url': base, 'store_name': 'TyresVision'}

    def send():
        try:
            from mailer import send_email
            from services.email_template_service import EmailTemplateService
            subject, html = EmailTemplateService.render_template_by_code(
                'customer_welcome', context=context, default_subject=WELCOME_SUBJECT)
            if html.startswith('<p>Notification:'):        # no active customer_welcome template in the DB
                with open(WELCOME_EMAIL_FILE, encoding='utf-8') as f:
                    html = EmailTemplateService.render_template_content(f.read(), context)
                subject = WELCOME_SUBJECT
            send_email(row['email'], subject, html)
            logger.info('Welcome email sent to %s', row['email'])
        except Exception:
            logger.exception('Welcome email to %s failed', row['email'])

    threading.Thread(target=send, name='welcome-email', daemon=True).start()


def _check_password(pw):
    if len(pw) < MIN_PASSWORD:
        return f'Use at least {MIN_PASSWORD} characters.'
    if not (re.search(r'[A-Za-z]', pw) and re.search(r'\d', pw)):
        return 'Use letters and at least one number.'
    return ''


# ---------------------------------------------------------------------------- API

def account_state():
    """The signed-in customer (or None), the CSRF token and whether Google sign-in is on: what
    /api/account/me returns. layout.html puts it in every page so the account loads with the page."""
    return {'customer': customers.public(_me()), 'csrf': _csrf_token(), 'google': bool(_google_config()[0])}


@account_bp.app_context_processor
def _account_context():
    return {'account_state': account_state}


@account_bp.route('/api/account/me', methods=['GET'])
def me():
    resp = jsonify({'success': True, **account_state()})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@account_bp.route('/api/account/register', methods=['POST'])
def register():
    if not _csrf_ok():
        return _fail('Your session expired. Refresh the page and try again.', 403)
    d = _body()
    email = customers.norm_email(d.get('email'))
    first, last = str(d.get('first_name') or '').strip(), str(d.get('last_name') or '').strip()
    pw = str(d.get('password') or '')
    if not first:
        return _fail('Enter your first name.', field='first_name')
    if not last:
        return _fail('Enter your last name.', field='last_name')
    if not _EMAIL_RE.match(email):
        return _fail('Enter a valid email address.', field='email')
    problem = _check_password(pw)
    if problem:
        return _fail(problem, field='password')
    # The Create Account page (form=full) also asks for phone and address; the cart drawer's quick form doesn't.
    full = d.get('form') == 'full'
    extra = {}
    if full:
        if str(d.get('confirm_password') or '') != pw:
            return _fail("The two passwords don't match.", field='confirm_password')
        problem, extra = _profile_details(d)
        if problem:
            return _fail(*problem)
    existing = customers.get_by_email(email)
    if existing:
        msg = ('An account with this email already exists. Sign in instead.' if existing.get('password_hash')
               else 'This email is linked to Google. Use Sign in with Google.')
        return _fail(msg, 409, field='email')
    try:
        row = customers.create(email, pw, first, last, **extra)
    except Exception as e:
        logger.exception('Customer registration failed')
        return _fail(f'Could not create the account: {e}', 500)
    _sign_in(row)
    _send_welcome_email(row)
    return jsonify({'success': True, 'customer': customers.public(row), 'csrf': session['account_csrf']})


@account_bp.route('/api/account/login', methods=['POST'])
def login():
    if not _csrf_ok():
        return _fail('Your session expired. Refresh the page and try again.', 403)
    d = _body()
    email, pw = customers.norm_email(d.get('email')), str(d.get('password') or '')
    count, until = _login_attempts.get(email, [0, 0])
    if until > time.time():
        mins = int((until - time.time()) // 60) + 1
        return _fail(f'Too many attempts. Try again in {mins} minute{"s" if mins != 1 else ""}, or reset your password.', 429)
    row = customers.get_by_email(email) if email else None
    if row and not row.get('password_hash') and row.get('google_sub'):
        return _fail('This account uses Google. Use Sign in with Google.', 400, field='email')
    if not row or not row.get('is_active') or not customers.check_password(pw, row.get('password_hash')):
        count += 1
        _login_attempts[email] = [0, time.time() + LOGIN_LOCK_SECONDS] if count >= LOGIN_MAX_ATTEMPTS else [count, 0]
        return _fail('Incorrect email or password.', 401)
    _login_attempts.pop(email, None)
    _sign_in(row, remember=d.get('remember', True))
    return jsonify({'success': True, 'customer': customers.public(row), 'csrf': session['account_csrf']})


@account_bp.route('/api/account/logout', methods=['POST'])
def logout():
    if not _csrf_ok():
        return _fail('Your session expired. Refresh the page and try again.', 403)
    session.pop('customer_id', None)
    session['account_csrf'] = secrets.token_urlsafe(24)
    return jsonify({'success': True, 'csrf': session['account_csrf']})


@account_bp.route('/api/account/forgot-password', methods=['POST'])
def forgot_password():
    if not _csrf_ok():
        return _fail('Your session expired. Refresh the page and try again.', 403)
    email = customers.norm_email(_body().get('email'))
    if not _EMAIL_RE.match(email):
        return _fail('Enter a valid email address.', field='email')
    done = {'success': True, 'message': 'If an account exists for that email, we have sent a link to reset the password.'}
    if time.time() - _forgot_sent.get(email, 0) < FORGOT_GAP_SECONDS:
        return jsonify(done)
    _forgot_sent[email] = time.time()
    row = customers.get_by_email(email)
    if not row or not row.get('is_active'):
        return jsonify(done)  # same answer either way, so emails can't be probed
    try:
        from mailer import send_email
        from services.email_template_service import EmailTemplateService
        token = customers.create_reset_token(row['id'])
        base = request.host_url.rstrip('/')
        name = ' '.join(x for x in (row.get('first_name'), row.get('last_name')) if x) or 'there'
        subject, html = EmailTemplateService.render_template_by_code(
            'customer_password_reset',
            context={'customer_name': name, 'customer_email': row['email'], 'expires_minutes': customers.RESET_TTL_MINUTES,
                     'reset_link': f'{base}/account/reset-password?token={token}', 'base_url': base,
                     'assets_url': base, 'store_name': 'TyresVision'},
            default_subject='Reset your TyresVision password')
        send_email(row['email'], subject, html)
    except Exception as e:
        logger.exception('Customer reset email failed')
        return _fail(f'Could not send the email right now. Please try again later. ({e})', 500)
    return jsonify(done)


@account_bp.route('/account/reset-password', methods=['GET'])
def reset_password_page():
    token = request.args.get('token', '')
    valid = bool(token) and bool(customers.customer_for_reset_token(token))
    return render_template('Client/account_reset.html', token=token, valid=valid, csrf=_csrf_token(),
                           min_password=MIN_PASSWORD, robots_noindex=True)


@account_bp.route('/api/account/reset-password', methods=['POST'])
def reset_password():
    if not _csrf_ok():
        return _fail('Your session expired. Refresh the page and try again.', 403)
    d = _body()
    row = customers.customer_for_reset_token(d.get('token'))
    if not row:
        return _fail('This reset link has expired or was already used. Ask for a new one.', 400)
    pw = str(d.get('password') or '')
    problem = _check_password(pw)
    if problem:
        return _fail(problem, field='password')
    customers.set_password(row['id'], pw)
    customers.consume_reset_token(d.get('token'))
    _login_attempts.pop(row['email'], None)
    _sign_in(row)
    return jsonify({'success': True})


# ---------------------------------------------------------------------------- pages

@account_bp.route('/account/login', methods=['GET'])
@account_bp.route('/account/register', methods=['GET'])
def old_login_path():
    """The first addresses of the login page: keep them working."""
    target = '/register' if request.path.endswith('/register') else '/login'
    qs = request.query_string.decode()
    return redirect(target + ('?' + qs if qs else ''), code=301)


@account_bp.route('/login', methods=['GET'])
def login_page():
    """Customer login. Staff use /tcsadmin/login or /visionadmin/login."""
    nxt = _safe_next(request.args.get('next'))
    if _me():
        return redirect(nxt)
    return render_template('Client/account_login.html', mode='login', next_url=nxt, csrf=_csrf_token(),
                           google=bool(_google_config()[0]), min_password=MIN_PASSWORD,
                           account_error=request.args.get('account_error', ''), robots_noindex=True)


@account_bp.route('/register', methods=['GET'])
def register_page():
    """Create Your Account: personal details, address and sign-in details."""
    nxt = _safe_next(request.args.get('next'))
    if _me():
        return redirect(nxt)
    return render_template('Client/account_register.html', next_url=nxt, csrf=_csrf_token(),
                           google=bool(_google_config()[0]), min_password=MIN_PASSWORD, countries=COUNTRIES,
                           robots_noindex=True)


@account_bp.route('/account', methods=['GET'])
def account_page():
    """My Account: dashboard, account information, address, password, newsletter, orders."""
    row = _me()
    if not row:
        return redirect('/login?next=/account')
    return render_template('Client/account.html', customer=customers.public(row), csrf=_csrf_token(),
                           addresses=customers.addresses(row['id']), orders=orders_service.for_customer(row['id']),
                           countries=COUNTRIES,
                           min_password=MIN_PASSWORD, robots_noindex=True)


def _signed_in_or_fail():
    row = _me()
    if not row:
        return None, _fail('Please sign in again.', 401)
    if not _csrf_ok():
        return None, _fail('Your session expired. Refresh the page and try again.', 403)
    return row, None


def _current_password_ok(row, d):
    """Re-check the current password before an email or password change. Wrong guesses share the login lockout.
    Returns an error response, or None when fine (a Google-only account has no password to check)."""
    if not row.get('password_hash'):
        return None
    key = row['email']
    count, until = _login_attempts.get(key, [0, 0])
    if until > time.time():
        mins = int((until - time.time()) // 60) + 1
        return _fail(f'Too many attempts. Try again in {mins} minute{"s" if mins != 1 else ""}.', 429, field='current_password')
    if not str(d.get('current_password') or ''):
        return _fail('Enter your current password.', field='current_password')
    if not customers.check_password(str(d['current_password']), row['password_hash']):
        count += 1
        _login_attempts[key] = [0, time.time() + LOGIN_LOCK_SECONDS] if count >= LOGIN_MAX_ATTEMPTS else [count, 0]
        return _fail('Your current password is not correct.', field='current_password')
    _login_attempts.pop(key, None)
    return None


@account_bp.route('/api/account/profile', methods=['POST'])
def update_profile():
    """{first_name, last_name, email, current_password, password, confirm_password}
    (email / password change only when sent and different; both need the current password).
    Addresses: /api/account/addresses."""
    row, err = _signed_in_or_fail()
    if err:
        return err
    d = _body()
    out = {'success': True}
    first, last = str(d.get('first_name') or '').strip(), str(d.get('last_name') or '').strip()
    if not first:
        return _fail('Enter your first name.', field='first_name')
    if not last:
        return _fail('Enter your last name.', field='last_name')
    email = customers.norm_email(d.get('email') or row['email'])
    pw = str(d.get('password') or '')
    email_change, pw_change = email != row['email'], bool(pw)
    if email_change and not _EMAIL_RE.match(email):
        return _fail('Enter a valid email address.', field='email')
    if pw_change:
        problem = _check_password(pw)
        if problem:
            return _fail(problem, field='password')
        if str(d.get('confirm_password') or '') != pw:
            return _fail("The two passwords don't match.", field='confirm_password')
    if email_change or pw_change:
        bad = _current_password_ok(row, d)
        if bad:
            return bad
    if email_change:
        other = customers.get_by_email(email)
        if other and other['id'] != row['id']:
            return _fail('An account with this email already exists.', 409, field='email')
    try:
        customers.save_profile(row['id'], first_name=first[:100], last_name=last[:100])
        if email_change:
            customers.set_email(row['id'], email)
    except Exception as e:
        if 'Duplicate' in str(e):
            return _fail('An account with this email already exists.', 409, field='email')
        raise
    if pw_change:
        customers.set_password(row['id'], pw)
    if email_change or pw_change:
        session['account_csrf'] = out['csrf'] = secrets.token_urlsafe(24)
    out['message'] = 'You saved the account information.'
    out['customer'] = customers.public(customers.get(row['id']))
    return jsonify(out)


def _address_fields(d):
    """An address book entry -> ((error, status, field) or None, cleaned dict)."""
    first, last = str(d.get('first_name') or '').strip(), str(d.get('last_name') or '').strip()
    if not first:
        return ('Enter the first name.', 400, 'first_name'), {}
    if not last:
        return ('Enter the last name.', 400, 'last_name'), {}
    problem, phone = _phone_value(d)
    if problem:
        return problem, {}
    problem, address = _address_value(d)
    if problem:
        return problem, {}
    return None, {'first_name': first[:100], 'last_name': last[:100], 'company': str(d.get('company') or '').strip()[:255],
                  'phone': phone, **address}


def _addresses_reply(row, message):
    return jsonify({'success': True, 'message': message, 'addresses': customers.addresses(row['id']),
                    'customer': customers.public(customers.get(row['id']))})


@account_bp.route('/api/account/addresses', methods=['GET'])
def list_addresses():
    row = _me()
    if not row:
        return _fail('Please sign in again.', 401)
    return jsonify({'success': True, 'addresses': customers.addresses(row['id'])})


@account_bp.route('/api/account/addresses', methods=['POST'])
@account_bp.route('/api/account/addresses/<int:address_id>', methods=['PUT'])
def save_address(address_id=None):
    """{first_name, last_name, company, dial_code, phone, street, city, state, country, default_billing, default_shipping}"""
    row, err = _signed_in_or_fail()
    if err:
        return err
    if address_id and not customers.get_address(row['id'], address_id):
        return _fail('This address was not found.', 404)
    if not address_id and customers.count_addresses(row['id']) >= customers.MAX_ADDRESSES:
        return _fail(f'You can save up to {customers.MAX_ADDRESSES} addresses. Delete one first.', 400)
    d = _body()
    problem, fields = _address_fields(d)
    if problem:
        return _fail(*problem)
    customers.save_address(row['id'], fields, address_id, bool(d.get('default_billing')), bool(d.get('default_shipping')))
    return _addresses_reply(row, 'You saved the address.')


@account_bp.route('/api/account/addresses/<int:address_id>', methods=['DELETE'])
def delete_address(address_id):
    row, err = _signed_in_or_fail()
    if err:
        return err
    if not customers.get_address(row['id'], address_id):
        return _fail('This address was not found.', 404)
    if address_id in (row.get('default_billing_id'), row.get('default_shipping_id')):
        return _fail("A default billing or shipping address can't be deleted. Set another address as the default first.", 400)
    customers.delete_address(row['id'], address_id)
    return _addresses_reply(row, 'You deleted the address.')


@account_bp.route('/api/account/newsletter', methods=['POST'])
def update_newsletter():
    row, err = _signed_in_or_fail()
    if err:
        return err
    on = bool(_body().get('newsletter'))
    customers.save_profile(row['id'], newsletter=on)
    return jsonify({'success': True, 'customer': customers.public(customers.get(row['id'])),
                    'message': 'You are subscribed to the newsletter.' if on else 'You are unsubscribed from the newsletter.'})


@account_bp.route('/api/account/password', methods=['POST'])
def change_password():
    """{current_password, password}. A Google-only account (no password yet) sets one without the current password."""
    row, err = _signed_in_or_fail()
    if err:
        return err
    d = _body()
    pw = str(d.get('password') or '')
    bad = _current_password_ok(row, d)
    if bad:
        return bad
    problem = _check_password(pw)
    if problem:
        return _fail(problem, field='password')
    customers.set_password(row['id'], pw)
    session['account_csrf'] = secrets.token_urlsafe(24)
    return jsonify({'success': True, 'csrf': session['account_csrf'],
                    'customer': customers.public(customers.get(row['id'])), 'message': 'Your password was changed.'})


# ---------------------------------------------------------------------------- Google

@account_bp.route('/account/google', methods=['GET'])
def google_start():
    client_id, _ = _google_config()
    nxt = _safe_next(request.args.get('next'))
    if not client_id:
        return redirect(nxt)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    session['google_oauth'] = {'state': state, 'nonce': nonce, 'next': nxt}
    return redirect(GOOGLE_AUTH_URL + '?' + urlencode({
        'client_id': client_id, 'redirect_uri': _redirect_uri(), 'response_type': 'code',
        'scope': 'openid email profile', 'state': state, 'nonce': nonce, 'prompt': 'select_account'}))


def _b64json(part):
    return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))


@account_bp.route('/account/google/callback', methods=['GET'])
def google_callback():
    client_id, secret = _google_config()
    pending = session.pop('google_oauth', None) or {}
    nxt = pending.get('next') or '/'
    back = lambda msg: redirect(f"{nxt}{'&' if '?' in nxt else '?'}{urlencode({'account_error': msg})}#checkout")
    if not client_id:
        return redirect(nxt)
    if request.args.get('error'):
        return back('Google sign-in was cancelled.')
    if not pending or not secrets.compare_digest(request.args.get('state', ''), pending.get('state', '')):
        return back('Google sign-in expired. Please try again.')
    try:
        resp = requests.post(GOOGLE_TOKEN_URL, data={
            'code': request.args.get('code', ''), 'client_id': client_id, 'client_secret': secret,
            'redirect_uri': _redirect_uri(), 'grant_type': 'authorization_code'}, timeout=15)
        resp.raise_for_status()
        # Straight from Google's token endpoint over TLS, so the ID token's claims can be read directly.
        claims = _b64json(resp.json()['id_token'].split('.')[1])
    except Exception as e:
        logger.warning('Google token exchange failed: %s', e)
        return back('Google sign-in did not complete. Please try again.')
    if (claims.get('aud') != client_id or claims.get('iss') not in ('accounts.google.com', 'https://accounts.google.com')
            or int(claims.get('exp', 0)) < time.time() or claims.get('nonce') != pending.get('nonce')):
        return back('Google sign-in could not be verified. Please try again.')
    email = customers.norm_email(claims.get('email'))
    if not email or not claims.get('email_verified'):
        return back('Your Google account has no verified email address.')
    sub = str(claims.get('sub'))
    row = customers.get_by_google(sub)
    if not row:
        row = customers.get_by_email(email)
        if row:
            customers.link_google(row['id'], sub)   # Google verified this email, so it's the same person
        else:
            row = customers.create(email, None, claims.get('given_name') or '', claims.get('family_name') or '', google_sub=sub)
            _send_welcome_email(row)
    if not row.get('is_active', 1):
        return back('This account is disabled.')
    _sign_in(row)
    return redirect(f'{nxt}#checkout')
