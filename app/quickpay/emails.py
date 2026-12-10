"""
Payment notification emails (port of helpers/email-helper.php), sent through the SMTP
account in .env.quickpay: SMTP_HOST, SMTP_PORT, SMTP_ENCRYPTION (ssl|tls), SMTP_USER,
SMTP_PASS, SMTP_FROM, MAIL_FROM_NAME, ADMIN_EMAIL, ADMIN_CC_EMAIL (comma-separated, BCC).
"""
import os
import smtplib
import ssl
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from email.message import EmailMessage
from email.utils import formataddr

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import config

# Plain Jinja (not Flask's render_template) so the cron job can send emails without an app context.
_jinja = Environment(loader=FileSystemLoader(f'{config.PROJECT_ROOT}/templates'), autoescape=select_autoescape(['html']))

SUBJECTS = {'success': 'Payment Successful', 'failure': 'Payment Failed', 'cancel': 'Payment Cancelled'}

# Same white logo the storefront's own emails attach as cid:tyresvision_logo (see app/mailer.py).
LOGO_PATH = os.path.join(config.PROJECT_ROOT, 'static', 'assets', 'images', 'logo', 'tyresvision-logo-white.png')

FALLBACK_COMPANY = {'phone_number': '+971 50 506 9575', 'phone_call_number': '+971505069575',
                    'whatsapp_number': '971553859285', 'email': 'support@tyresvision.com',
                    'address': 'Dubai, United Arab Emirates'}


def _company_info():
    """TyresVision's contact details from the site settings, so the email matches the website."""
    try:
        from models.setting import Setting
        return {**FALLBACK_COMPANY, **Setting.get_company_info()}
    except Exception as e:
        config.log_event('email', f'company info unavailable, using defaults: {e}')
        return dict(FALLBACK_COMPANY)


def with_amount(url, amount):
    """The payment form URL with ?order_amount= so "Try again" opens with the amount filled in."""
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return url
    if value <= 0:
        return url
    return f"{url}{'&' if '?' in url else '?'}{urlencode({'order_amount': f'{value:.2f}'})}"


def render_email(kind, gateway_label, display_label, display_id, order):
    if kind not in SUBJECTS:
        kind = 'failure'
    app_url = (config.get('APP_URL') or 'https://www.tyresvision.com/quick-order-payment').rstrip('/')
    card_pages = {'stripe': '/quick-order-payment-card-stripe', 'totalpay': '/quick-order-payment-card'}
    is_card = gateway_label.lower() in card_pages
    if is_card:  # card payments retry on their own card page, which sits next to the instalments one
        app_url = app_url.rsplit('/quick-order-payment', 1)[0] + card_pages[gateway_label.lower()]
    app_url = with_amount(app_url, (order or {}).get('amount'))
    return _jinja.get_template('quickpay/email.html').render(
        kind=kind, gateway=gateway_label, display_label=display_label,
        display_id=display_id or 'N/A', date=datetime.now().strftime('%d %b %Y, %I:%M %p'),
        order=order, currency=config.get('CURRENCY', 'AED'), year=datetime.now().year,
        company=_company_info(), retry_url=app_url, is_card=is_card,
    )


def send_payment_email(kind, gateway, display_label, display_id, order):
    """Email the customer (BCC admin) about a payment outcome. Returns True if sent."""
    host = config.get('SMTP_HOST')
    if not host:
        config.log_event('email', f'SMTP_HOST not set; {kind} email for {display_id} not sent')
        return False
    admin = config.get('ADMIN_EMAIL')
    gateway_label = str(gateway).title()
    customer_email = order.get('email')

    msg = EmailMessage()
    method_label = 'Card' if gateway_label.lower() in ('stripe', 'totalpay') else gateway_label
    msg['Subject'] = f"{SUBJECTS.get(kind, 'Payment Update')} - {method_label} | TyresVision"
    msg['From'] = formataddr((config.get('MAIL_FROM_NAME', 'TyresCart Payments'), config.get('SMTP_FROM', '')))
    msg['To'] = formataddr((order.get('customer_name') or 'Customer', customer_email)) if customer_email else admin
    # Admin copies (BCC): ADMIN_EMAIL plus ADMIN_CC_EMAIL, each address once and never the main recipient.
    primary = customer_email or admin
    bcc, seen = [], {(primary or '').strip().lower()}
    for addr in [admin] + (config.get('ADMIN_CC_EMAIL') or '').split(','):
        addr = (addr or '').strip()
        if addr and addr.lower() not in seen:
            seen.add(addr.lower())
            bcc.append(addr)

    html = render_email(kind, gateway_label, display_label, display_id, order)
    msg.set_content('Please view this email in an HTML-capable email client.')
    msg.add_alternative(html, subtype='html')
    if os.path.isfile(LOGO_PATH):
        with open(LOGO_PATH, 'rb') as f:
            msg.get_payload()[-1].add_related(f.read(), 'image', 'png', cid='<tyresvision_logo>',
                                              disposition='inline', filename='tyresvision-logo.png')

    port = int(config.get('SMTP_PORT', '465'))
    try:
        if (config.get('SMTP_ENCRYPTION') or 'tls').lower() == 'ssl':
            server = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.starttls(context=ssl.create_default_context())
        with server:
            if config.get('SMTP_USER'):
                server.login(config.get('SMTP_USER'), config.get('SMTP_PASS', ''))
            server.send_message(msg, to_addrs=[a for a in [primary] + bcc if a])
        config.log_event('email', f'{kind} email sent for {gateway} {display_id} to {primary}, bcc {bcc}')
        return True
    except Exception as e:
        config.log_event('email', f'{kind} email FAILED for {gateway} {display_id}: {e}')
        return False
