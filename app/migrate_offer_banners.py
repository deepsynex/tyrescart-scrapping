"""Migration: create the Offer Banners tables (banner, banner_display_page).

Safe to run more than once (CREATE TABLE IF NOT EXISTS). init_db.py runs the same step.

    python app/migrate_offer_banners.py            create the tables
    python app/migrate_offer_banners.py --sql      print the SQL only, change nothing
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from services.offer_banners import CREATE_BANNER_SQL, CREATE_BANNER_DISPLAY_PAGE_SQL, create_tables  # noqa: E402


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if '--sql' in argv:
        print(CREATE_BANNER_SQL.strip() + ';\n\n' + CREATE_BANNER_DISPLAY_PAGE_SQL.strip() + ';')
        return 0
    from db import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            create_tables(cur)
        conn.commit()
    finally:
        conn.close()
    print('Offer banner tables are ready: banner, banner_display_page')
    return 0


if __name__ == '__main__':
    sys.exit(main())
