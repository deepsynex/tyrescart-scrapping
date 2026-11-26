"""
Klever quotation over GraphQL (port of helpers/quote-helper.php and
helpers/graphql-transport.php). Quote calls are best-effort:
failures are logged and never block the customer's payment flow.

.env.quickpay keys: GRAPHQL_ENDPOINT (required), KLEVER_QUOTE_API_KEY,
GRAPHQL_AUTH_USER / GRAPHQL_AUTH_PASS (QA basic auth), GRAPHQL_VERIFY_SSL (default 1),
GRAPHQL_TIMEOUT (default 8 seconds), QUOTE_STORE_ID (the TyresVision store's id in Magento:
17 on QA; check Stores > All Stores, store view code "tyresvision", on live. Without it the
quote lands in the default UAE store), QUOTE_ENABLED (default 1; 0 = test environments
skip creating quotations).
Car make / model / year lists come from TyresVision's own /api/vehicle-search/* instead.
"""
import json

import requests

from . import config

CREATED_BY = 'TyresVision Quick Payment'
GATEWAY_LABELS = {'tabby': 'Tabby', 'tamara': 'Tamara', 'totalpay': 'TotalPay', 'stripe': 'Stripe'}
SOURCE_LABELS = {
    'customer_return': 'customer returned to success page',
    'gateway_webhook': 'gateway webhook — customer did not return',
    'cron': 'payment status check — customer did not return',
}


def _graphql(query, variables, log_name='quote'):
    endpoint = config.get('GRAPHQL_ENDPOINT')
    if not endpoint:
        raise RuntimeError('GRAPHQL_ENDPOINT is not set in .env.quickpay.')
    headers = {'Content-Type': 'application/json'}
    if config.get('KLEVER_QUOTE_API_KEY'):
        headers['X-Klever-Api-Key'] = config.get('KLEVER_QUOTE_API_KEY')
    auth = None
    if config.get('GRAPHQL_AUTH_USER'):
        auth = (config.get('GRAPHQL_AUTH_USER'), config.get('GRAPHQL_AUTH_PASS', ''))
    resp = requests.post(endpoint, json={'query': query, 'variables': variables}, headers=headers, auth=auth,
                         timeout=float(config.get('GRAPHQL_TIMEOUT', '8')),
                         verify=config.flag('GRAPHQL_VERIFY_SSL', True))
    body = resp.json() if resp.content else {}
    if log_name:
        config.log_event(log_name, {'variables': variables, 'status': resp.status_code, 'response': body})
    return body


def create_quote(data, gateway, reference, source):
    """Record a paid order as a Klever quotation. Returns quote_id or None."""
    if not config.flag('QUOTE_ENABLED', True):
        config.log_event('quote', f'QUOTE_ENABLED=0: quotation not created for {gateway} {reference}')
        return None
    try:
        amount = float(data['amount'])
        gateway_label = GATEWAY_LABELS.get(str(gateway).lower(), str(gateway).title())
        amount_label = f'AED {amount:,.2f}'
        payload = {'amount': amount, 'quote_mode': 'payment_link', 'payment_method': gateway,
                   'created_by': CREATED_BY}
        store_id = (config.get('QUOTE_STORE_ID') or '').strip()
        if store_id.isdigit():
            payload['store_id'] = int(store_id)
        else:
            config.log_event('quote', f'QUOTE_STORE_ID not set: {gateway} {reference} goes to the default store')
        for field in ('customer_name', 'phone', 'email', 'address', 'city', 'country',
                      'car_plate', 'car_make', 'car_model'):
            if data.get(field):
                payload[field] = str(data[field])
        if data.get('car_year'):
            payload['car_year'] = int(data['car_year'])
        payload['notes'] = f'{CREATED_BY} via {gateway_label} — {amount_label}' + (f' — ref id: {reference}' if reference else '')

        created = f'Quote created via {CREATED_BY}'
        if source in SOURCE_LABELS:
            created += f' — {SOURCE_LABELS[source]}'
        history = [
            {'action': 'quote_created', 'status': 'created', 'comment': created, 'changed_by': CREATED_BY},
            {'action': 'payment_confirmed', 'status': 'approved', 'changed_by': CREATED_BY,
             'comment': f'Payment approved via {gateway_label} — {amount_label}' + (f', ref id: {reference}' if reference else '')},
        ]
        for key, action, status in (('payment_request', 'payment_request', 'requested'),
                                    ('payment_response', 'payment_response', 'received')):
            if data.get(key):
                value = data[key]
                history.append({'action': action, 'status': status, 'changed_by': CREATED_BY,
                                'comment': value if isinstance(value, str) else json.dumps(value, indent=2)})
        payload['history'] = history

        body = _graphql("""mutation CreateQuote($input: KleverQuoteInput!) {
            createKleverQuote(input: $input) { quote_id quote_number store_id amount status quote_mode payment_method notes }
        }""", {'input': payload})
        quote_id = ((body.get('data') or {}).get('createKleverQuote') or {}).get('quote_id')
        return int(quote_id) if quote_id is not None else None
    except Exception as e:
        config.log_event('quote', f'Error creating quote for {gateway} {reference}: {e}')
        return None


def add_history(quote_id, action, comment=None, status=None):
    if not quote_id:
        return
    try:
        entry = {'quote_id': int(quote_id), 'action': action, 'changed_by': CREATED_BY}
        if status:
            entry['status'] = status
        if comment:
            entry['comment'] = comment
        _graphql("""mutation AddHistory($input: KleverQuoteHistoryInput!) {
            addKleverQuoteHistory(input: $input) { history_id klever_quote_id action status }
        }""", {'input': entry})
    except Exception as e:
        config.log_event('quote', f'Error adding history to quote {quote_id}: {e}')
