import logging
import os
import time

import pymysql
import pymysql.cursors
from dotenv import load_dotenv

load_dotenv()

DB_HOST = os.environ.get('DB_HOST', '127.0.0.1')
DB_PORT = int(os.environ.get('DB_PORT', '3306'))
DB_USER = os.environ.get('DB_USER', 'root')
DB_PASSWORD = os.environ.get('DB_PASSWORD', 'admin123')
DB_NAME = os.environ.get('DB_NAME', 'scraper_tyrescart')

try:
    from dbutils.pooled_db import PooledDB, TooManyConnections

    _pool = PooledDB(
        creator=pymysql,
        mincached=2,
        maxcached=10,
        maxshared=0,
        maxconnections=30,
        # Non-blocking: get_connection() below does its own bounded wait, so an
        # exhausted pool raises an error after POOL_WAIT_SECONDS instead of
        # hanging the request thread forever (which froze the whole site).
        blocking=False,
        maxusage=None,
        setsession=['SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci'],
        reset=True,
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset='utf8mb4',
        use_unicode=True,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )
except ImportError:
    _pool = None


logger = logging.getLogger(__name__)

# Max seconds a caller waits for a free pooled connection before giving up.
POOL_WAIT_SECONDS = float(os.environ.get('DB_POOL_WAIT_SECONDS', '15'))


def _direct_connect():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset='utf8mb4',
        use_unicode=True,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def get_connection():
    """Fetch a connection from the pool, waiting at most POOL_WAIT_SECONDS.

    Raises TooManyConnections if the pool stays exhausted, so a request fails
    with an error instead of blocking forever.
    """
    if _pool is None:
        return _direct_connect()

    deadline = time.monotonic() + POOL_WAIT_SECONDS
    delay = 0.02
    while True:
        try:
            return _pool.connection()
        except TooManyConnections:
            if time.monotonic() >= deadline:
                logger.error('DB pool exhausted: no free connection after %.0fs', POOL_WAIT_SECONDS)
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


def get_direct_connection():
    """Open a dedicated connection that bypasses the pool.

    Use only for rare helpers (e.g. cache refreshes) that may be called while
    the caller already holds a pooled connection, so they can never deadlock
    waiting on the pool. Caller must close() it.
    """
    return _direct_connect()
