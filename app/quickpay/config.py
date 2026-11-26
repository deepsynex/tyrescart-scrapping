"""
Quick Order Payment settings, read from their own file: <project root>/.env.quickpay.
They are never merged into os.environ or the main .env, so payment keys stay separate
from the rest of the app. See env.quickpay.example for every key.
"""
import json
import os
from datetime import datetime

from dotenv import dotenv_values

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_FILE = os.environ.get('QUICKPAY_ENV_FILE') or os.path.join(PROJECT_ROOT, '.env.quickpay')
LOG_DIR = os.path.join(PROJECT_ROOT, 'logs', 'quickpay')

_cache = {'mtime': None, 'values': {}}


def _values():
    try:
        mtime = os.path.getmtime(ENV_FILE)
    except OSError:
        return {}
    if mtime != _cache['mtime']:
        _cache['values'] = {k: (v or '').strip() for k, v in dotenv_values(ENV_FILE).items()}
        _cache['mtime'] = mtime
    return _cache['values']


def get(key, default=None):
    value = _values().get(key, '')
    return value if value != '' else default


def flag(key, default=False):
    value = get(key)
    return default if value is None else value.lower() in ('1', 'true', 'yes', 'on')


def log_event(name, data):
    """Append a timestamped entry to logs/quickpay/<name>-YYYY-MM-DD.log (outside static/)."""
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, f"{name}-{datetime.now():%Y-%m-%d}.log")
    body = data if isinstance(data, str) else json.dumps(data, indent=2, default=str, ensure_ascii=False)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}]\n{body}\n{'-' * 80}\n")
