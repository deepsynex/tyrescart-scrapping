"""The blog listing (published posts, search, category filter, pagination), shared by the public JSON API
(/api/blogs, api.py) and the /blog page, which renders the first page into the HTML so it shows without an
AJAX round trip ("Loading articles"); Blog.html only calls /api/blogs when the category or page changes."""

import math

from i18n import translate
from models.blog import Blog

PER_PAGE_CHOICES = (4, 6, 8, 12, 16, 24)
DEFAULT_PER_PAGE = 12
DEFAULT_IMAGE = '/static/assets/images/online-tyres-shop-dubai.webp'


def _card(b, locale):
    short_desc = b.get_short_desc(locale)
    prefix = f'/{locale}' if locale and locale != 'en' else ''
    return {
        'id': b.id,
        'slug': b.slug,
        'title': b.get_title(locale),
        'short_description': short_desc or '',
        'excerpt': short_desc or '',
        'content': b.get_content(locale) or '',
        'image': b.image or DEFAULT_IMAGE,
        'cover_image_url': b.image or DEFAULT_IMAGE,
        'published_at': b.published_at.strftime('%d-%m-%Y') if b.published_at else (b.created_at.strftime('%d-%m-%Y') if b.created_at else '2026'),
        'published_at_raw': b.published_at.isoformat() if b.published_at else (b.created_at.isoformat() if b.created_at else None),
        'category': b.get_category_name(locale) or translate('Blog', locale),
        'thumb_class': 't-buying' if 'choose' in (b.slug or '') else 't-maint',
        'read_time': translate('4 min read', locale),
        'url': f'{prefix}/blog/{b.slug}',
    }


def listing(locale, page=1, per_page=DEFAULT_PER_PAGE, query='', category='', with_content=True):
    """-> {'blogs': [...one page...], 'pagination': {...}}. with_content=False leaves out the full article
    text (the page only needs the cards)."""
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(per_page)
    except (TypeError, ValueError):
        per_page = DEFAULT_PER_PAGE
    if per_page not in PER_PAGE_CHOICES:
        per_page = DEFAULT_PER_PAGE
    query = (query or '').strip().lower()
    category = (category or '').strip().lower()

    blogs = [_card(b, locale) for b in (Blog.published() or [])]
    if query:
        blogs = [b for b in blogs if query in b['title'].lower() or query in b['short_description'].lower()]
    if category:
        blogs = [b for b in blogs
                 if category == (b.get('category') or '').strip().lower()
                 or category in (b.get('category') or '').strip().lower()
                 or category == Blog.slugify(b.get('category') or '')]

    total = len(blogs)
    num_pages = max(1, math.ceil(total / per_page))
    page = min(page, num_pages)
    start = (page - 1) * per_page
    end = min(start + per_page, total)
    page_blogs = blogs[start:end]
    if not with_content:
        page_blogs = [{k: v for k, v in b.items() if k != 'content'} for b in page_blogs]
    return {
        'blogs': page_blogs,
        'pagination': {
            'page': page, 'per_page': per_page, 'total': total, 'num_pages': num_pages,
            'start': start + 1 if total > 0 else 0, 'end': end,
            'has_prev': page > 1, 'has_next': page < num_pages,
            'prev_num': page - 1, 'next_num': page + 1,
        },
    }
