"""Shipping config, the same as Tyrescart's Magento: each fitting choice of ours -> Magento's shipping code
(sales_order.shipping_method) and shipping title (sales_order.shipping_description).

    #  Option         Shipping code (shipping_method)   Shipping title (shipping_description)
    1  Outlet         storepickup_storepickup           Install at Outlet
    2  Mobile Van     storepickup_storepickup           Mobile Van Service
    3  Free Shipping  freeshipping_freeshipping         Free Shipping

Every order stores its row in orders.shipping_method / orders.shipping_description (set in orders.place();
older orders are filled in from orders.fitting_type), and services/tyrescart_orders.py sends that shipping code.
The rows below are the defaults: VisionAdmin > Klever Settings > Shipping Config edits them (saved in the settings
table, key 'shipping_methods'); a change applies to orders placed after it.
"""

import re

SETTING_KEY = 'shipping_methods'
FITTINGS = ('outlet', 'van', 'shipping')   # orders.fitting_type: what the customer chose at checkout
FITTING_LABELS = {'outlet': 'Install at Outlet', 'van': 'Mobile Van Service', 'shipping': 'Delivery - Without Fitment'}
_CODE = re.compile(r'[a-z0-9]+_[a-z0-9_]+')

DEFAULT_SHIPPING_METHODS = {
    'outlet': {
        'option': 'Outlet',
        'shipping_method': 'storepickup_storepickup',
        'shipping_description': 'Install at Outlet',
    },
    'van': {
        'option': 'Mobile Van',
        'shipping_method': 'storepickup_storepickup',
        'shipping_description': 'Mobile Van Service',
    },
    'shipping': {
        'option': 'Free Shipping',
        'shipping_method': 'freeshipping_freeshipping',
        'shipping_description': 'Free Shipping',
    },
}


def get_all():
    """The shipping config: {fitting: {option, shipping_method, shipping_description}}, the saved rows over the defaults."""
    rows = {k: dict(v) for k, v in DEFAULT_SHIPPING_METHODS.items()}
    try:
        from models.setting import Setting
        saved = Setting.get(SETTING_KEY, None)
    except Exception:
        saved = None
    if isinstance(saved, dict):
        for fitting in FITTINGS:
            row = saved.get(fitting)
            if isinstance(row, dict):
                rows[fitting].update({k: str(row[k]).strip() for k in ('option', 'shipping_method', 'shipping_description')
                                      if str(row.get(k) or '').strip()})
    return rows


def for_fitting(fitting_type):
    """The config row for a fitting choice (outlet / van / shipping); delivery when unknown."""
    rows = get_all()
    return rows.get(fitting_type or '') or rows['shipping']


def save(data):
    """Check and save the admin's rows -> the saved config. Raises ValueError with what to fix."""
    if not isinstance(data, dict):
        raise ValueError('Nothing to save.')
    clean = {}
    for fitting in FITTINGS:
        row = data.get(fitting) or {}
        name = FITTING_LABELS[fitting]
        option = str(row.get('option') or '').strip()
        code = str(row.get('shipping_method') or '').strip().lower()
        title = ' '.join(str(row.get('shipping_description') or '').split())
        if not option or len(option) > 60:
            raise ValueError(f'{name}: enter an option name (up to 60 characters).')
        if not _CODE.fullmatch(code) or len(code) > 100:
            raise ValueError(f'{name}: the shipping code is Magento\'s carrier_method, e.g. storepickup_storepickup '
                             '(lowercase letters, digits and _).')
        if not title or len(title) > 255:
            raise ValueError(f'{name}: enter a shipping title (up to 255 characters).')
        clean[fitting] = {'option': option, 'shipping_method': code, 'shipping_description': title}
    from models.setting import Setting
    Setting.set(SETTING_KEY, clean, group='shipping')
    return clean


def carrier_and_method(shipping_method):
    """'storepickup_storepickup' -> ('storepickup', 'storepickup'): Magento joins carrier_code and method_code with '_'
    (GraphQL's setShippingMethodsOnCart takes them apart). The carrier codes here have no '_' of their own."""
    carrier, _, method = shipping_method.partition('_')
    return carrier, method or carrier
