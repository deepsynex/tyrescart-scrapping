"""Export the CSS classes used in CMS HTML stored in the database, so Tailwind builds them.

Pages (pages), page sections (page_sections) and blog posts (blogs) keep their HTML in the
database, which Tailwind's `content` scan (tailwind.config.js) cannot see. A class used only
there would get no CSS. This writes every class found in those tables, one per line, to
static/css/tw-src/cms-classes.txt, which tailwind.config.js scans.

Run it after CMS content gets new classes, then rebuild:
    venv\\Scripts\\python.exe app/export_cms_classes.py
    npm run build:css
(`npm run build:css:cms` does both.)
"""
import html
import json
import os
import re

from db import get_connection

TABLES = ('pages', 'page_sections', 'blogs')
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   'static', 'css', 'tw-src', 'cms-classes.txt')
CLASS_ATTR = re.compile(r'''\bclass\s*=\s*(?:"([^"]*)"|'([^']*)')''', re.I)


def _strings(value):
    """Every string in a column value: most CMS columns hold JSON ({"en": "<div class=...>", "ar": ...})."""
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'ignore')
    if isinstance(value, str):
        if value[:1] in '{[':
            try:
                yield from _strings(json.loads(value))
                return
            except ValueError:
                pass
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            if k == 'custom_class' and isinstance(v, str):  # section theme: a bare class list
                yield 'class="%s"' % v.replace('"', '')
            else:
                yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def collect():
    classes = set()
    conn = get_connection()
    try:
        cur = conn.cursor()
        for table in TABLES:
            cur.execute(f'SELECT * FROM {table} WHERE deleted_at IS NULL')
            for row in cur.fetchall():
                values = row.values() if isinstance(row, dict) else row
                for value in values:
                    for text in _strings(value):
                        for a, b in CLASS_ATTR.findall(text):
                            classes.update(html.unescape(a or b).split())
    finally:
        conn.close()
    # Template/Alpine expressions are not classes.
    return sorted(c for c in classes if not any(x in c for x in ('{{', '}}', '{%', '%}')))


def main():
    classes = collect()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(classes) + '\n')
    print(f'{len(classes)} classes written to {os.path.relpath(OUT)}')


if __name__ == '__main__':
    main()
