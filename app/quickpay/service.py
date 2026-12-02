"""Confirming a payment: shared by the success page, the gateway webhooks and the cron check."""
from . import config, emails, gateways, quote, store

DISPLAY_LABELS = {'tabby': 'Tabby Payment ID', 'tamara': 'Tamara Order ID', 'stripe': 'Order Reference',
                  'totalpay': 'Order Reference'}


def display_ref(order):
    """(label, value) shown to the customer. Card payments (Stripe, TotalPay) show our own order
    reference: Stripe's session id is long and internal (as the PHP did)."""
    if order['gateway'] in ('stripe', 'totalpay'):
        return DISPLAY_LABELS[order['gateway']], order['order_ref']
    return DISPLAY_LABELS.get(order['gateway'], 'Payment Reference'), order['reference']


def confirm_payment(order, source):
    """
    Ask the gateway whether `order` is paid; if so (and nobody recorded it yet) create the
    Klever quotation and send the confirmation email. Returns the gateway verdict:
    'paid', 'pending' or 'failed'.
    """
    if order.get('paid_at'):
        return 'paid'
    verdict = gateways.verify(order['gateway'], order['reference'])
    if verdict != 'paid':
        return verdict
    if not store.claim(order['id'], source):
        return 'paid'  # another path (webhook / cron / success page) already recorded it

    data = store.payload(order)
    label, ref = display_ref(order)
    quote_id = quote.create_quote(data, order['gateway'], ref, source)
    if quote_id:
        store.set_quote(order['id'], quote_id)
    sent = emails.send_payment_email('success', order['gateway'], label, ref, data)
    if sent:
        store.mark_email_sent(order['id'])
    if quote_id:
        quote.add_history(quote_id, 'email_sent',
                          f"Confirmation email {'sent to' if sent else 'FAILED to'} {data['email']}",
                          'sent' if sent else 'failed')
    config.log_event('confirmed', {'order_ref': order['order_ref'], 'gateway': order['gateway'],
                                   'reference': order['reference'], 'source': source, 'quote_id': quote_id,
                                   'email_sent': sent})
    return 'paid'
