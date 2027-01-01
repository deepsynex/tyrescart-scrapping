"""Finishing touches to the <head> of storefront pages, read off the finished HTML so they always match what the
visitor sees. Runs as a site_bp after_request hook (blueprint hooks run before app.py's Flask-Compress, so the
body is still plain HTML here).

1. FAQPage structured data (schema.org) for every page that shows FAQs but has none.
   FAQs reach the pages in several ways (CMS page content, the FAQ blocks of tyre brand / size / car pages, blog
   post FAQs) and only some bring their own FAQPage JSON-LD. Markups recognised (question = the button's text,
   answer = the panel next to it):
       [data-faq-item]  with [data-faq-btn] and [data-faq-panel]       components/page_faq.html, BlogDetail.html
       <h3><button>question</button></h3> followed by its panel        CMS accordion blocks (Alpine x-show)
       .mtf-accordion-item with .mtf-accordion-btn and its content     older CMS FAQ blocks (e.g. /ev-tyres)
   Only buttons whose question ends with '?' count, and never inside a form, header, nav or footer.

2. The page hero as og:image / twitter:image.
   layout.html falls back to the generic og-tyresvision-1200x630.webp when a page sets no image of its own. When
   that fallback is in the page, it is replaced by the page's hero: the image preloaded with fetchpriority="high",
   else the first image of <main> (an <img>, a style="background-image:url(...)" or a Tailwind bg-[url(...)]).
   A CMS hero section with no image of its own shows the default banner of static/css/page.css
   (#tv-page-content-root section[class*="hero"]:not([class*="bg-[url"])), read from that file.
   Pages with their own image (brand logo, blog image, offer banner, og_image set in the admin) are left alone.
   og:image:type / width / height follow the new image (width / height dropped if the file can't be read).
"""
import html as html_lib
import json
import logging
import os
import re

import lxml.html

from services import seo_builder
from siteapp.clientroute import site_bp

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------- FAQPage

_LD_RE = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S | re.I)
_FAQ_MARKERS = ('data-faq-btn', 'mtf-accordion-btn', '<h3')
_SKIP_ANCESTORS = {'form', 'header', 'nav', 'footer'}
_NUMBER_PREFIX = re.compile(r'^\d{1,2}\s+')


def _text(el):
    return re.sub(r'\s+', ' ', el.text_content() or '').strip()


def _has_class(el, name):
    return name in (el.get('class') or '').split()


def _question_buttons(doc):
    return doc.xpath('//button[@data-faq-btn] | //button[contains(concat(" ", normalize-space(@class), " "), " mtf-accordion-btn ")]'
                     ' | //h3/button')


def _question(btn):
    spans = [s for s in btn.xpath('.//span') if 'flex-1' in (s.get('class') or '').split()]
    q = _text(spans[0]) if spans else _text(btn)
    return _NUMBER_PREFIX.sub('', q)


def _answer(btn):
    """The answer panel next to the question: [data-faq-panel] of the item, else the elements after the
    button (or after its <h3>) in the same item."""
    item = next((a for a in btn.iterancestors() if a.get('data-faq-item') is not None or _has_class(a, 'mtf-accordion-item')), None)
    if item is not None:
        panel = item.xpath('.//*[@data-faq-panel]')
        if panel:
            return _text(panel[0])
    holder = btn.getparent() if btn.getparent() is not None and btn.getparent().tag == 'h3' else btn
    parts = [_text(sib) for sib in holder.itersiblings() if isinstance(sib.tag, str)]
    return ' '.join(p for p in parts if p)


def extract_faqs(doc):
    """[(question, answer)] shown on the page, in page order, without duplicates."""
    seen, out = set(), []
    for btn in _question_buttons(doc):
        if any(a.tag in _SKIP_ANCESTORS for a in btn.iterancestors()):
            continue
        q = _question(btn)
        if not q.endswith('?') or len(q) > 300 or q.lower() in seen:
            continue
        a = _answer(btn)
        if not a:
            continue
        seen.add(q.lower())
        out.append((q, a))
    return out


def faq_page_jsonld(faqs):
    data = {
        '@context': 'https://schema.org',
        '@type': 'FAQPage',
        'mainEntity': [{'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}} for q, a in faqs],
    }
    # '</' inside the JSON would end the <script> early.
    return json.dumps(data, ensure_ascii=False).replace('</', '<\\/')


def _faq_tag(html):
    if not any(m in html for m in _FAQ_MARKERS) or any('FAQPage' in b for b in _LD_RE.findall(html)):
        return ''
    faqs = extract_faqs(lxml.html.fromstring(html))
    return f'<script type="application/ld+json">{faq_page_jsonld(faqs)}</script>\n' if faqs else ''


# ---------------------------------------------------------------------------- hero as og:image

_DEFAULT_OG = seo_builder.DEFAULT_OG_IMAGE
_BG_STYLE = re.compile(r'background(?:-image)?\s*:[^;]*url\(\s*([\'"]?)([^\'")]+)\1\s*\)', re.I)
_BG_CLASS = re.compile(r'bg-\[url\(([\'"]?)([^\'")\]]+)\1\)\]')
_IMG_OK = re.compile(r'\.(?:webp|jpe?g|png)(?:\?|$)', re.I)
_HERO_SKIP = {'script', 'style', 'noscript', 'template', 'svg', 'form', 'nav', 'footer', 'header'}


def _cms_hero_banner():
    """The banner page.css gives CMS hero sections without their own image ('' if not found)."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'static', 'css', 'page.css')
    try:
        with open(path, encoding='utf-8') as f:
            css = f.read()
    except OSError:
        return ''
    m = re.search(r'#tv-page-content-root\s+section\[class\*="hero"\]:not\(\[class\*="bg-\[url"\]\)\s*\{([^}]*)\}', css)
    u = re.search(r'url\(\s*([\'"]?)([^\'")]+)\1\s*\)', m.group(1)) if m else None
    return u.group(2).strip() if u else ''


_CMS_HERO_BANNER = _cms_hero_banner()


def _usable(src):
    src = (src or '').strip()
    return src if src and not src.startswith('data:') and _IMG_OK.search(src) else ''


_PRELOAD_RE = re.compile(r'<link\b[^>]*>', re.I)
_MAIN_SLICE = 60000  # the hero is at the top of <main>; parsing the whole page would cost up to ~40 ms


def find_hero(html, head):
    """URL of the page's hero image as written in the HTML, or ''."""
    for tag in _PRELOAD_RE.findall(head):
        if re.search(r'rel="preload"', tag) and re.search(r'as="image"', tag) and re.search(r'fetchpriority="high"', tag, re.I):
            href = re.search(r'href="([^"]*)"', tag)
            if href and _usable(html_lib.unescape(href.group(1))):
                return html_lib.unescape(href.group(1)).strip()
    start = html.find('<main')
    if start < 0:
        return ''
    mains = lxml.html.fromstring(html[start:start + _MAIN_SLICE]).xpath('//main')
    if not mains:
        return ''
    stack = [mains[0]]
    while stack:  # document order, skipping whole subtrees of _HERO_SKIP
        el = stack.pop()
        if not isinstance(el.tag, str) or el.tag in _HERO_SKIP:
            continue
        cls = el.get('class') or ''
        m = _BG_STYLE.search(el.get('style') or '') or _BG_CLASS.search(cls)
        if m and _usable(m.group(2)):
            return m.group(2).strip()
        if (_CMS_HERO_BANNER and el.tag == 'section' and 'hero' in cls and 'bg-[url' not in cls
                and any(a.get('id') == 'tv-page-content-root' for a in el.iterancestors())):
            return _CMS_HERO_BANNER
        if el.tag == 'img':
            src = _usable(el.get('src')) or _usable(el.get('data-src'))
            if src:
                return src
        stack.extend(reversed(list(el)))
    return ''


def _absolute(src):
    if src.startswith(('http://', 'https://')):
        return src
    if src.startswith('//'):
        return 'https:' + src
    return seo_builder.SITE_URL + ('' if src.startswith('/') else '/') + src


def _meta_re(attr, name):
    return re.compile(r'<meta\s+' + attr + r'="' + re.escape(name) + r'"\s+content="[^"]*"\s*/?>\n?')


def _set_meta(head, attr, name, value):
    """Sets the content of <meta attr="name">; value None removes the tag."""
    pat = _meta_re(attr, name)
    if value is None:
        return pat.sub('', head, count=1)
    return pat.sub(lambda _m: f'<meta {attr}="{name}" content="{html_lib.escape(str(value), quote=True)}">\n', head, count=1)


def _hero_og(html, head):
    """head with the hero as og:image, or head unchanged."""
    if f'content="{_DEFAULT_OG}"' not in head:
        return head
    hero = find_hero(html, head)
    if not hero:
        return head
    url = _absolute(hero)
    local = url[len(seo_builder.SITE_URL):].split('?')[0] if url.startswith(seo_builder.SITE_URL) else ''
    width, height = seo_builder.get_image_dimensions(local) if local else (None, None)
    head = _set_meta(head, 'property', 'og:image', url)
    head = _set_meta(head, 'property', 'og:image:secure_url', url)
    head = _set_meta(head, 'property', 'og:image:type', seo_builder.get_image_mime_type(url))
    head = _set_meta(head, 'property', 'og:image:width', width if width and height else None)
    head = _set_meta(head, 'property', 'og:image:height', height if width and height else None)
    head = _set_meta(head, 'name', 'twitter:image', url)
    return head


# ---------------------------------------------------------------------------- hook

@site_bp.after_request
def finish_page_head(response):
    try:
        if (response.status_code != 200 or response.mimetype != 'text/html' or response.direct_passthrough
                or response.is_streamed):
            return response
        html = response.get_data(as_text=True)
        end = html.find('</head>')
        if end < 0:
            return response
        head = _hero_og(html, html[:end])
        head += _faq_tag(html)
        if head != html[:end]:
            response.set_data(head + html[end:])
    except Exception:
        logger.exception('Page head not finished (FAQPage / hero og:image)')
    return response
