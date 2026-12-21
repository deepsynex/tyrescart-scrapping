"""Page texts and FAQs from the SEO content map (TyresVision-Category-SEO-Content-Map.xlsx).

text_to_html() turns a "Long Description" cell into the same HTML as the category descriptions written in the
admin (title, paragraphs, a heading with bullet points), so it looks the same in the .contant-block section.
parse_faq() splits a "FAQ" cell ("Q1. ...\\nA. ...") into question / answer pairs.
page_faqs() reads the FAQs of a page from the page_faqs table (init_db.py).
"""
import html
import logging
import re

logger = logging.getLogger(__name__)

_BULLET = '\u2022 '
_WRAP_OPEN = '<div class="w-full space-y-6 text-gray-700">'
_SECTION_OPEN = '<section class="space-y-3">'
_H2 = '<h2 class="text-2xl font-bold text-gray-900">{}</h2>'
_H3 = '<h3 class="text-lg font-bold text-gray-900">{}</h3>'
_P = '<p class="text-sm leading-7 text-gray-600">{}</p>'
_UL = '<ul class="list-disc space-y-2 pl-5 text-sm leading-7">{}</ul>'


def text_to_html(text):
    """Plain long description -> HTML. Blocks are separated by a blank line: the first one-line block is the title
    (h2), a block whose next lines are all bullets is a heading (h3, or a paragraph when it is a sentence) with a
    list, any other block is a paragraph."""
    text = (text or '').replace('\r\n', '\n').strip()
    if not text:
        return ''
    blocks = [b.strip('\n') for b in re.split(r'\n\s*\n', text) if b.strip()]
    sections, current = [], []
    for i, block in enumerate(blocks):
        lines = [ln.strip() for ln in block.split('\n') if ln.strip()]
        bullets = [ln for ln in lines if ln.startswith(_BULLET)]
        if i == 0 and len(lines) == 1 and not lines[0].startswith(_BULLET):
            current.append(_H2.format(html.escape(lines[0])))
        elif bullets and len(bullets) >= len(lines) - 1:
            head = lines[0] if not lines[0].startswith(_BULLET) else ''
            items = ''.join(f'<li>{html.escape(ln[len(_BULLET):].strip())}</li>' for ln in bullets)
            if head and not head.endswith(('.', ':', '?', '!')):
                if current:
                    sections.append(current)
                current = [_H3.format(html.escape(head))]
            elif head:
                current.append(_P.format(html.escape(head)))
            current.append(_UL.format(items))
            sections.append(current)
            current = []
        else:
            current.append(_P.format('<br>'.join(html.escape(ln) for ln in lines)))
    if current:
        sections.append(current)
    return _WRAP_OPEN + ''.join(_SECTION_OPEN + ''.join(s) + '</section>' for s in sections) + '</div>'


def parse_faq(text):
    """'Q1. Question\\nA. Answer\\n\\nQ2. ...' -> [{'question', 'answer'}] in order."""
    faqs = []
    for m in re.finditer(r'(?ms)^Q\d+\.\s*(.+?)\n\s*A\.\s*(.+?)(?=^\s*Q\d+\.|\Z)', (text or '').replace('\r\n', '\n')):
        question, answer = m.group(1).strip(), re.sub(r'\s+', ' ', m.group(2)).strip()
        if question and answer:
            faqs.append({'question': question, 'answer': answer})
    return faqs


def faq_block(faqs):
    """FAQs -> what Client/components/page_faq.html needs: {'items': answers HTML-escaped, 'schema': FAQPage
    JSON-LD (safe inside a script tag)}, or None when there are none."""
    if not faqs:
        return None
    import json
    schema = {
        '@context': 'https://schema.org',
        '@type': 'FAQPage',
        'mainEntity': [{'@type': 'Question', 'name': f['question'],
                        'acceptedAnswer': {'@type': 'Answer', 'text': f['answer']}} for f in faqs],
    }
    return {
        'items': [{'question': f['question'], 'answer': html.escape(f['answer'])} for f in faqs],
        'schema': json.dumps(schema, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026'),
    }


def page_faqs(page_type, page_key):
    """Active FAQs of one page from the page_faqs table: [{'question', 'answer'}] by sort_order, [] when none."""
    if not page_type or not page_key:
        return []
    try:
        import db
        conn = db.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT question, answer FROM page_faqs WHERE page_type = %s AND page_key = %s "
                    "AND is_active = 1 AND deleted_at IS NULL ORDER BY sort_order, id",
                    (page_type, str(page_key).strip().lower()),
                )
                rows = cur.fetchall() or []
        finally:
            conn.close()
        return [{'question': r['question'], 'answer': r['answer']} for r in rows if r.get('question')]
    except Exception:
        logger.exception('FAQs of %s %s could not be read', page_type, page_key)
        return []
