"""
Quick payment orders, stored in MySQL instead of the PHP app's logs/*_pending_*.json files.

`claim()` is the single "record this payment once" gate shared by the success page,
the gateway webhooks and the Tabby cron: a conditional UPDATE that only one caller wins.
"""
import json
import uuid

from db import get_connection

_TABLE_READY = False

_CREATE = """
CREATE TABLE IF NOT EXISTS quick_payment_orders (
    id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_ref       VARCHAR(40)  NOT NULL,
    gateway         VARCHAR(20)  NOT NULL,
    reference       VARCHAR(100) NULL,
    status          VARCHAR(20)  NOT NULL DEFAULT 'pending',
    amount          DECIMAL(10,2) NOT NULL,
    customer_name   VARCHAR(255) NOT NULL,
    email           VARCHAR(255) NOT NULL,
    phone           VARCHAR(40)  NOT NULL,
    city            VARCHAR(80)  NOT NULL,
    car_plate       VARCHAR(40)  NULL,
    car_make        VARCHAR(80)  NULL,
    car_model       VARCHAR(80)  NULL,
    car_year        SMALLINT     NULL,
    payment_request  MEDIUMTEXT  NULL,
    payment_response MEDIUMTEXT  NULL,
    error_message   VARCHAR(500) NULL,
    paid_via        VARCHAR(30)  NULL,
    paid_at         DATETIME     NULL,
    quote_id        INT          NULL,
    email_sent_at   DATETIME     NULL,
    created_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_qpo_order_ref (order_ref),
    UNIQUE KEY uq_qpo_gateway_reference (gateway, reference),
    KEY idx_qpo_status (status, gateway)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


def _conn():
    global _TABLE_READY
    conn = get_connection()
    if not _TABLE_READY:
        try:
            with conn.cursor() as cur:
                cur.execute(_CREATE)
        except Exception:
            conn.close()
            raise
        _TABLE_READY = True
    return conn


def _run(sql, params=(), fetch=None):
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            if fetch == 'one':
                return cur.fetchone()
            if fetch == 'all':
                return cur.fetchall()
            return cur.lastrowid if sql.lstrip().upper().startswith('INSERT') else cur.rowcount
    finally:
        conn.close()


def create_order(gateway, data):
    order_ref = 'tvqp_' + uuid.uuid4().hex[:16]
    _run("""
        INSERT INTO quick_payment_orders
            (order_ref, gateway, amount, customer_name, email, phone, city, car_plate, car_make, car_model, car_year)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, [order_ref, gateway, data['amount'], data['customer_name'], data['email'], data['phone'], data['city'],
          data.get('car_plate'), data.get('car_make'), data.get('car_model'), data.get('car_year')])
    return order_ref


def attach_gateway(order_ref, reference, request_payload, response_payload):
    _run("""UPDATE quick_payment_orders SET reference = %s, payment_request = %s, payment_response = %s
            WHERE order_ref = %s""",
         [reference, json.dumps(request_payload, default=str), json.dumps(response_payload, default=str), order_ref])


def mark_error(order_ref, message):
    _run("UPDATE quick_payment_orders SET status = 'error', error_message = %s WHERE order_ref = %s",
         [str(message)[:500], order_ref])


def get_by_reference(gateway, reference):
    if not reference:
        return None
    return _run("SELECT * FROM quick_payment_orders WHERE gateway = %s AND reference = %s",
                [gateway, str(reference)], fetch='one')


def get_by_order_ref(order_ref):
    return _run("SELECT * FROM quick_payment_orders WHERE order_ref = %s", [order_ref], fetch='one')


def claim(order_id, paid_via):
    """Mark the order paid. True only for the first caller, which then records quote + email."""
    return _run("""UPDATE quick_payment_orders SET status = 'paid', paid_via = %s, paid_at = NOW()
                   WHERE id = %s AND paid_at IS NULL""", [paid_via, order_id]) == 1


def set_status_if_pending(order_id, status):
    """Returns True if the order moved from pending to `status` (so its email is sent once)."""
    return _run("UPDATE quick_payment_orders SET status = %s WHERE id = %s AND status = 'pending'", [status, order_id]) == 1


def set_quote(order_id, quote_id):
    _run("UPDATE quick_payment_orders SET quote_id = %s WHERE id = %s", [quote_id, order_id])


def mark_email_sent(order_id):
    _run("UPDATE quick_payment_orders SET email_sent_at = NOW() WHERE id = %s", [order_id])


def pending_orders(gateway, max_age_hours=48):
    """Unconfirmed orders of one gateway, for the cron safety net."""
    return _run("""SELECT * FROM quick_payment_orders
                   WHERE gateway = %s AND paid_at IS NULL AND reference IS NOT NULL
                     AND status IN ('pending', 'cancelled', 'failed')
                     AND created_at >= NOW() - INTERVAL %s HOUR""", [gateway, int(max_age_hours)], fetch='all')


def payload(order):
    """Order fields in the shape the quote and email helpers expect."""
    def parse(raw):
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return raw
    return {
        'customer_name': order['customer_name'], 'email': order['email'], 'phone': order['phone'],
        'address': order['city'], 'city': order['city'], 'country': 'AE',
        'car_plate': order.get('car_plate'), 'car_make': order.get('car_make'),
        'car_model': order.get('car_model'), 'car_year': order.get('car_year'),
        'amount': float(order['amount']), 'payment_method': order['gateway'],
        'payment_request': parse(order.get('payment_request')),
        'payment_response': parse(order.get('payment_response')),
    }
