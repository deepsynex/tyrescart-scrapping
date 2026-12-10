"""
Safety net for payments whose customer never came back to the success page
(port of cron-check-tabby.php, extended to Stripe and TotalPay card payments).

- Tabby: its account-level webhook still points at TyresCart, so this is what records them here.
- Stripe: the PHP app had no Stripe webhook either; this covers a customer who closes the tab.
- TotalPay: its callback is sent once with no retries, so this catches any it misses.

Run every 5 minutes from the project root:
  */5 * * * * cd /path/to/project && venv/bin/python app/quickpay/check_pending.py
"""
import os
import sys

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from quickpay import config, store  # noqa: E402
from quickpay.service import confirm_payment  # noqa: E402

# gateway -> the .env.quickpay key it needs
CHECKED = {'tabby': 'TABBY_API_KEY', 'stripe': 'STRIPE_SECRET_KEY', 'totalpay': 'TOTALPAY_KEY'}


def main():
    for gateway, key in CHECKED.items():
        if not config.get(key):
            config.log_event('cron', f'{gateway}: {key} not set in .env.quickpay, skipped')
            continue
        orders = store.pending_orders(gateway, max_age_hours=48)
        if orders:
            config.log_event('cron', f'Checking {len(orders)} unconfirmed {gateway} order(s)')
        for order in orders:
            try:
                verdict = confirm_payment(order, 'cron')
                config.log_event('cron', f"{gateway} {order['reference']} ({order['order_ref']}): {verdict}")
            except Exception as e:
                config.log_event('cron', f"ERROR {gateway} {order['reference']}: {e}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
