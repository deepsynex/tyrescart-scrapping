"""Allow-list HTML cleaner (standard library only).

Used for Offer Banner "Page Content": only h2, h3, p, strong, em, ul, ol, li, a and br are kept.
Other tags are removed but their text stays (b -> strong, i -> em); script/style/iframe and similar
are removed together with their content. <a> keeps only href (http, https, mailto, tel or a
relative path) and title; links that open a new tab get rel="noopener".
"""
from html import escape
from html.parser import HTMLParser

ALLOWED_TAGS = {'h2', 'h3', 'p', 'strong', 'em', 'ul', 'ol', 'li', 'a', 'br'}
RENAMED_TAGS = {'b': 'strong', 'i': 'em'}
DROP_WITH_CONTENT = {'script', 'style', 'iframe', 'object', 'embed', 'noscript', 'template', 'svg', 'math', 'head', 'title'}
VOID_TAGS = {'br'}


def _safe_href(href):
    href = (href or '').strip()
    low = href.lower()
    if low.startswith(('http://', 'https://', 'mailto:', 'tel:', '#')):
        return href
    if href.startswith('/') and not href.startswith('//'):
        return href
    return None


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.open = []          # allowed tags currently open
        self.skip_depth = 0     # inside a DROP_WITH_CONTENT element

    def handle_starttag(self, tag, attrs):
        tag = RENAMED_TAGS.get(tag, tag)
        if tag in DROP_WITH_CONTENT:
            self.skip_depth += 1
            return
        if self.skip_depth or tag not in ALLOWED_TAGS:
            return
        if tag == 'br':
            self.out.append('<br>')
            return
        attr_text = ''
        if tag == 'a':
            attrs = dict(attrs)
            href = _safe_href(attrs.get('href'))
            if href:
                attr_text += f' href="{escape(href, quote=True)}"'
            if attrs.get('title'):
                attr_text += f' title="{escape(attrs["title"], quote=True)}"'
            if (attrs.get('target') or '') == '_blank' and href:
                attr_text += ' target="_blank" rel="noopener"'
        self.out.append(f'<{tag}{attr_text}>')
        self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if RENAMED_TAGS.get(tag, tag) in VOID_TAGS:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = RENAMED_TAGS.get(tag, tag)
        if tag in DROP_WITH_CONTENT:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth or tag not in ALLOWED_TAGS or tag in VOID_TAGS or tag not in self.open:
            return
        while self.open:                         # close anything left open inside it
            t = self.open.pop()
            self.out.append(f'</{t}>')
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip_depth:
            self.out.append(escape(data, quote=False))

    def result(self):
        while self.open:
            self.out.append(f'</{self.open.pop()}>')
        return ''.join(self.out).strip()


def clean_page_html(html):
    """Return `html` with only the allowed tags and attributes."""
    if not html:
        return ''
    cleaner = _Cleaner()
    cleaner.feed(html)
    cleaner.close()
    return cleaner.result()
