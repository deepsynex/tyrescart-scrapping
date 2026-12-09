"""
app/services/payment_gateway_schema.py - Every payment gateway's config fields, for Klever Settings >
Payment Gateways (templates/visionadmin/payment_settings.html renders it; one schema, many gateways).

A gateway has groups; a group has fields:
  key, label, scope ('default' | 'website' | 'store view'), type ('select' | 'text' | 'secret' |
  'number' | 'textarea' | 'image'), default, for images accept + max_kb, and optionally options [(value, label)], hint, min, max,
  show_if {other_key: value or [values]} (shown only while that field has that value / one of them).
Online gateways have an API Mode (test / live) and a separate set of credentials for each mode, stored as
test_<key> / live_<key> (_mode_fields); payment_config.credentials(gateway) returns the set in use.
To add a gateway, add an entry to GATEWAYS. Values are not stored yet: saving is added together with
the payment gateway config table.
"""

YES_NO = [('1', 'Yes'), ('0', 'No')]
MODES = [('test', 'Test (Sandbox)'), ('live', 'Live (Production)')]
ORDER_STATUS = [('pending', 'Pending'), ('processing', 'Processing')]
COUNTRIES = [('all', 'All Allowed Countries'), ('specific', 'Specific Countries')]
LOGO_FIELD = {'key': 'logo', 'label': 'Payment Logo', 'scope': 'store view', 'type': 'image', 'default': '',
              'accept': 'image/png,image/jpeg,image/webp,image/svg+xml', 'max_kb': 1024,
              'hint': 'PNG, JPG, WebP or SVG, up to 1 MB. Shown next to the method title at checkout.'}


def _mode_fields(creds):
    """API Mode, then the credential fields once per mode (key test_<key> / live_<key>), each set shown only
    while its mode is chosen. A credential's default or hint may be {'test': ..., 'live': ...}."""
    out = [{'key': 'mode', 'label': 'API Mode', 'scope': 'website', 'type': 'select', 'options': MODES, 'default': 'test',
            'hint': 'Which keys checkout uses. Test mode takes no real money; switch to Live when the live keys are in.'}]
    for mode, name in (('test', 'Test'), ('live', 'Live')):
        for c in creds:
            f = dict(c, key=f"{mode}_{c['key']}", label=f"{name} {c['label']}", show_if={'mode': mode})
            for k in ('default', 'hint'):
                if isinstance(c.get(k), dict):
                    f[k] = c[k][mode]
            f.setdefault('default', '')
            out.append(f)
    return out


def _checkout_group(gid, title, method_title, sort_order, enabled='0', extra=None):
    """The usual payment-method fields of a checkout group (Magento style)."""
    fields = [
        {'key': 'enabled', 'label': 'Enabled', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': enabled},
        {'key': 'title', 'label': 'Title', 'scope': 'store view', 'type': 'text', 'default': method_title},
        dict(LOGO_FIELD),
    ]
    fields += extra or []
    fields += [
        {'key': 'order_status', 'label': 'New Order Status', 'scope': 'store view', 'type': 'select',
         'options': ORDER_STATUS, 'default': 'pending'},
        {'key': 'allow_countries', 'label': 'Payment from Applicable Countries', 'scope': 'store view', 'type': 'select',
         'options': COUNTRIES, 'default': 'all'},
        {'key': 'specific_countries', 'label': 'Payment from Specific Countries', 'scope': 'store view', 'type': 'textarea',
         'default': '', 'hint': 'One country code per line, e.g. AE.', 'show_if': {'allow_countries': 'specific'}},
        {'key': 'min_total', 'label': 'Minimum Order Total', 'scope': 'store view', 'type': 'number', 'default': '', 'min': 0,
         'hint': 'Leave empty for no minimum.'},
        {'key': 'max_total', 'label': 'Maximum Order Total', 'scope': 'store view', 'type': 'number', 'default': '', 'min': 0,
         'hint': 'Leave empty for no maximum.'},
        {'key': 'sort_order', 'label': 'Sort Order', 'scope': 'store view', 'type': 'number', 'default': str(sort_order), 'min': 0},
    ]
    return {'id': f'{gid}_checkout', 'title': title, 'fields': fields}


GATEWAYS = [
    {'id': 'cod', 'name': 'Cash on Delivery', 'about': 'Customer pays the driver or the fitting outlet.',
     'groups': [
         _checkout_group('cod', 'Cash on Delivery', 'Cash on Delivery', 1, enabled='1', extra=[
             {'key': 'instructions', 'label': 'Instructions', 'scope': 'store view', 'type': 'textarea', 'default': '',
              'hint': 'Shown to the customer under the method at checkout.'},
         ]),
         {'id': 'cod_charges', 'title': 'COD Charges', 'fields': [
             {'key': 'fee_type', 'label': 'Extra Fee Type', 'scope': 'website', 'type': 'select', 'default': 'none',
              'options': [('none', 'No extra fee'), ('fixed', 'Fixed amount'), ('percent', 'Percentage of order')]},
             {'key': 'fee_amount', 'label': 'Fee Amount', 'scope': 'website', 'type': 'number', 'default': '0', 'min': 0,
              'hint': 'In AED for a fixed fee, or % of the order total for a percentage fee.',
              'show_if': {'fee_type': ['fixed', 'percent']}},
             {'key': 'fee_min', 'label': 'Minimum Fee', 'scope': 'website', 'type': 'number', 'default': '', 'min': 0,
              'hint': 'AED. Leave empty for no minimum.', 'show_if': {'fee_type': 'percent'}},
             {'key': 'fee_max', 'label': 'Maximum Fee', 'scope': 'website', 'type': 'number', 'default': '', 'min': 0,
              'hint': 'AED. Leave empty for no maximum.', 'show_if': {'fee_type': 'percent'}},
             {'key': 'fee_label', 'label': 'Fee Label', 'scope': 'store view', 'type': 'text', 'default': 'COD fee',
              'hint': 'Shown in the order totals at checkout.', 'show_if': {'fee_type': ['fixed', 'percent']}},
         ]},
         {'id': 'cod_availability', 'title': 'COD Availability', 'fields': [
             {'key': 'for_outlet', 'label': 'Available for Install at Outlet', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
             {'key': 'for_van', 'label': 'Available for Mobile Van Service', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
             {'key': 'for_shipping', 'label': 'Available for Shipping', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
             {'key': 'cities', 'label': 'Allowed Cities', 'scope': 'website', 'type': 'select', 'default': 'all',
              'options': [('all', 'All Cities'), ('specific', 'Specific Cities')]},
             {'key': 'specific_cities', 'label': 'Specific Cities', 'scope': 'website', 'type': 'textarea', 'default': '',
              'hint': 'One city per line, e.g. Dubai.', 'show_if': {'cities': 'specific'}},
             {'key': 'disable_skus', 'label': 'Disable for SKUs (one per line)', 'scope': 'website', 'type': 'textarea', 'default': ''},
         ]},
     ]},

    {'id': 'stripe', 'name': 'Stripe', 'about': 'Card payments through Stripe Checkout.',
     'groups': [
         {'id': 'stripe_api', 'title': 'Stripe Api', 'fields': [
             *_mode_fields([
                 {'key': 'publishable_key', 'label': 'Publishable Key', 'scope': 'website', 'type': 'text',
                  'hint': {'test': 'Starts with pk_test_', 'live': 'Starts with pk_live_'}},
                 {'key': 'secret_key', 'label': 'Secret Key', 'scope': 'website', 'type': 'secret',
                  'hint': {'test': 'Starts with sk_test_', 'live': 'Starts with sk_live_'}},
                 {'key': 'webhook_secret', 'label': 'Webhook Signing Secret', 'scope': 'website', 'type': 'secret',
                  'hint': 'From the Stripe dashboard, for the payment confirmation webhook.'},
             ]),
             {'key': 'debug', 'label': 'Debug', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
         ]},
         {'id': 'stripe_payment', 'title': 'Payment Settings', 'fields': [
             {'key': 'payment_action', 'label': 'Payment Action', 'scope': 'website', 'type': 'select', 'default': 'capture',
              'options': [('authorize', 'Authorize Only'), ('capture', 'Authorize and Capture')]},
             {'key': 'three_d_secure', 'label': '3D Secure', 'scope': 'website', 'type': 'select', 'default': 'automatic',
              'options': [('automatic', 'When the bank asks for it'), ('always', 'Always')]},
             {'key': 'save_cards', 'label': 'Let customers save cards', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '0'},
             {'key': 'statement_descriptor', 'label': 'Statement Descriptor', 'scope': 'website', 'type': 'text', 'default': 'TYRESVISION',
              'hint': 'What appears on the customer\'s card statement, up to 22 characters.'},
         ]},
         _checkout_group('stripe', 'Stripe Checkout - Card', 'Credit/Debit Card - Online Payment', 2),
     ]},

    {'id': 'totalpay', 'name': 'TotalPay', 'about': 'Card, Apple Pay and Google Pay through TotalPay.',
     'groups': [
         {'id': 'totalpay_api', 'title': 'TotalPay Api', 'fields': [
             *_mode_fields([
                 {'key': 'merchant_key', 'label': 'Merchant Key', 'scope': 'website', 'type': 'secret'},
                 {'key': 'password', 'label': 'Merchant Password', 'scope': 'website', 'type': 'secret'},
                 {'key': 'endpoint', 'label': 'API Endpoint', 'scope': 'website', 'type': 'text',
                  'default': 'https://checkout.totalpay.global/api/v1/session'},
             ]),
             {'key': 'debug', 'label': 'Debug', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
         ]},
         {'id': 'totalpay_options', 'title': 'Payment Options', 'fields': [
             {'key': 'card', 'label': 'Bank Card', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
             {'key': 'applepay', 'label': 'Apple Pay', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
             {'key': 'googlepay', 'label': 'Google Pay', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
         ]},
         _checkout_group('totalpay', 'TotalPay Checkout - Card', 'Credit/Debit Card - Online Payment', 2),
     ]},

    {'id': 'tabby', 'name': 'Tabby', 'about': 'Split the payment into instalments with Tabby.',
     'groups': [
         {'id': 'tabby_feed', 'title': 'Tabby Feed', 'fields': [
             {'key': 'share_feed', 'label': 'Share product feed with Tabby', 'scope': 'website', 'type': 'select', 'options': YES_NO, 'default': '1'},
         ]},
         {'id': 'tabby_api', 'title': 'Tabby Api', 'fields': [
             *_mode_fields([
                 {'key': 'public_key', 'label': 'Merchant Public Key', 'scope': 'website', 'type': 'secret',
                  'hint': {'test': 'Starts with pk_test_', 'live': 'Starts with pk_'}},
                 {'key': 'secret_key', 'label': 'Merchant Secret Key', 'scope': 'website', 'type': 'secret',
                  'hint': {'test': 'Starts with sk_test_', 'live': 'Starts with sk_'}},
                 {'key': 'merchant_code', 'label': 'Merchant Code', 'scope': 'website', 'type': 'text',
                  'hint': 'From Tabby, e.g. tyresvision_uae. Sent with every Tabby checkout.'},
             ]),
             {'key': 'auth_status', 'label': 'Status on payment authorization', 'scope': 'store view', 'type': 'select',
              'default': 'processing',
              'options': [('canceled', 'Canceled'), ('processing', 'Processing'), ('pending', 'Pending'), ('complete', 'Complete')]},
             {'key': 'hide_unavailable', 'label': 'Hide methods if not available', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
         ]},
         {'id': 'tabby_split4', 'title': 'Tabby Checkout - Split in 4', 'fields': [
             {'key': 'enabled', 'label': 'Enabled', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
             {'key': 'title', 'label': 'Title', 'scope': 'store view', 'type': 'text', 'default': 'Tabby - Pay in installments'},
             dict(LOGO_FIELD),
             {'key': 'description_type', 'label': 'Description type', 'scope': 'store view', 'type': 'select', 'default': 'promocard',
              'options': [('promocard', 'PromoCard'), ('text', 'Text description'), ('none', 'No description')]},
             {'key': 'checkout_bg', 'label': 'Use checkout background', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0',
              'hint': 'Inherit PromoCard background'},
             {'key': 'sort_order', 'label': 'Sort Order', 'scope': 'store view', 'type': 'number', 'default': '3', 'min': 0},
         ]},
     ]},

    {'id': 'tamara', 'name': 'Tamara', 'about': 'Split the payment into 4 with Tamara.',
     'groups': [
         {'id': 'tamara_api', 'title': 'Tamara Api', 'fields': [
             *_mode_fields([
                 {'key': 'api_url', 'label': 'API URL', 'scope': 'website', 'type': 'text',
                  'default': {'test': 'https://api-sandbox.tamara.co', 'live': 'https://api.tamara.co'}},
                 {'key': 'merchant_token', 'label': 'Merchant Token', 'scope': 'website', 'type': 'secret'},
                 {'key': 'notification_token', 'label': 'Notification Token', 'scope': 'website', 'type': 'secret'},
                 {'key': 'public_key', 'label': 'Public Key', 'scope': 'website', 'type': 'text',
                  'hint': 'Used by the Tamara widgets on product and cart pages.'},
             ]),
             {'key': 'debug', 'label': 'Debug', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
         ]},
         {'id': 'tamara_widgets', 'title': 'Tamara Widgets', 'fields': [
             {'key': 'widget_product', 'label': 'Show widget on product pages', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
             {'key': 'widget_cart', 'label': 'Show widget on shopping cart', 'scope': 'store view', 'type': 'select', 'options': YES_NO, 'default': '0'},
         ]},
         _checkout_group('tamara', 'Tamara Checkout - Pay in 4', 'Tamara - Pay in 4 installments', 4),
     ]},
]


def schema():
    return GATEWAYS
