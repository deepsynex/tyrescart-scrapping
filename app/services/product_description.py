"""Automatic product descriptions (the "About This Tyre" text of the product page) and product FAQs (faqs()).

Most products come from the sync with only their own name as description. For those the page builds a text from one
of five samples (SAMPLES), filled with the product's own facts. Nothing is stored, so new products get a text at
once and it follows the product when its data changes. A description written by hand is always shown instead.

The rules follow the SEO content guide (TyresVision_SEO_Content_Guide.md):
- only facts from the product row and the fitment data; a missing fact drops its sentence, it is never guessed;
- no prices, stock, offers, superlatives, tyre pressures or top speeds;
- cars: product_fitment_cars.json (Appendix B: factory sizes with years, UAE cars, most popular first), else the
  Wheel-API index without years. Vans need C tyres, so they are listed for C sizes only.
"""

import html as html_lib
import json
import logging
import os
import re

logger = logging.getLogger(__name__)

MAX_CARS = 5
_CARS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'product_fitment_cars.json')
# Cars that take commercial (C) tyres in these sizes; other cars are not listed for a C tyre.
_VANS = {'Toyota Hiace', 'Hyundai Staria'}
_COMMERCIAL = {'Toyota Hiace', 'Toyota Hilux', 'Isuzu D-MAX', 'Mitsubishi L200', 'Nissan Navara'}

_H = '<h4 class="mt-5 mb-2 font-bold text-theme-primary">%s</h4>'
_UL = '<ul class="list-disc space-y-2 pl-5">%s</ul>'
_LINK = 'font-semibold text-theme-primary underline underline-offset-2 transition-colors hover:text-theme-secondary'

# Load index -> kg per tyre (standard table, 60-126)
_LOAD_KG = dict(zip(range(60, 127), (
    250, 257, 265, 272, 280, 290, 300, 307, 315, 325, 335, 345, 355, 365, 375, 387, 400, 412, 425, 437, 450, 462, 475,
    487, 500, 515, 530, 545, 560, 580, 600, 615, 630, 650, 670, 690, 710, 730, 750, 775, 800, 825, 850, 875, 900, 925,
    950, 975, 1000, 1030, 1060, 1090, 1120, 1150, 1180, 1215, 1250, 1285, 1320, 1360, 1400, 1450, 1500, 1550, 1600,
    1650, 1700)))

# The one-sample text saved in bulk through the admin on QA (29 Dec 2026). It is treated as "no description", so the
# five samples show instead. The match is strict: once somebody edits such a text, it counts as handwritten.
_BULK_TEXT_RE = re.compile(
    r'<h2 class="text-2xl font-bold text-gray-900">[^<]+ in [^<]+</h2><p class="text-sm leading-7 text-gray-600">'
    r'This [^<]+</p>(?:<p class="text-sm leading-7 text-gray-600">[^<]+</p>)*'
    r'<h3 class="text-lg font-bold text-gray-900">Will it fit your car\?</h3><ul class="[^"]+">(?:<li>[^<]+</li>)+</ul>'
    r'(?:<p class="text-sm leading-7 text-gray-600">Compare <a class="font-semibold underline" '
    r'href="/tyres/size/[^"]+">all [^<]+ tyres</a>\.</p>)?')

_cars = None


def _words(text):
    text = re.sub(r'<[^>]+>|\\[rnt]', ' ', html_lib.unescape(text or ''))   # some rows hold a literal \\r\\n
    return set(re.findall(r'[a-z0-9]+', text.lower()))


def is_only_name(description, *names):
    """True when a description says nothing beyond the product's own name(s): empty, only words of the name, or the
    bulk one-sample text."""
    if _BULK_TEXT_RE.fullmatch((description or '').strip()):
        return True
    return not (_words(description) - set().union(*[_words(str(n or '')) for n in names]))


def _an(number):
    return 'an' if str(number).startswith('8') or str(number) in ('11', '18') else 'a'


def _and(items):
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


def _parse_size(label):
    s = re.sub(r'\s+', '', str(label or '').upper())
    m = re.match(r'^(\d{3})/(\d{2,3})Z?R(\d{2}(?:\.\d)?)(C?)$', s)
    if m:
        w, p, rim = int(m[1]), int(m[2]), m[3]
        return {'key': f'{w}/{p} R{rim}', 'width': w, 'profile': p, 'rim': rim, 'c': bool(m[4]),
                'sidewall': int(w * p / 100 + 0.5), 'height': int(float(rim) * 25.4 + 2 * w * p / 100 + 0.5)}
    m = re.match(r'^(\d{3})Z?R(\d{2}(?:\.\d)?)(C?)$', s)
    if m:
        return {'key': f'{m[1]} R{m[2]}', 'width': int(m[1]), 'rim': m[2], 'c': bool(m[3])}
    m = re.match(r'^(\d{2})X/?(\d{1,2}(?:\.\d+)?)Z?R(\d{2})$', s)
    if m:
        return {'key': f'{m[1]}X{float(m[2]):g} R{m[3]}', 'inch_height': m[1], 'inch_width': f'{float(m[2]):g}',
                'rim': m[3], 'c': False}
    return None


def _cars_for(size):
    global _cars
    if _cars is None:
        try:
            with open(_CARS_PATH, encoding='utf-8') as f:
                _cars = json.load(f)
        except Exception:
            logger.exception('product fitment cars could not be read')
            _cars = {}
    rows = [c for c in _cars.get(size['key'], [])
            if (c['name'] in _COMMERCIAL if size['c'] else c['name'] not in _VANS)]
    if rows or size['c'] or 'profile' not in size:
        return rows[:MAX_CARS]
    from services import vehicle_fitment
    return [{'name': n} for n in vehicle_fitment.stock_cars(size['key'], MAX_CARS)]


def _car_html(car, years=True):
    name = html_lib.escape(car['name'])
    if car.get('url'):
        name = f'<a href="{html_lib.escape(car["url"], quote=True)}" class="{_LINK}">{name}</a>'
    if years and car.get('years'):
        name += ', listed for ' + _and(car['years'].split(', '))
    if car.get('axle') in ('front', 'rear'):
        name += f' ({car["axle"]} tyres only)'
    return name


def _facts(row, run_flat, ev):
    """Every sentence the samples use, '' when the product has no such fact."""
    e = html_lib.escape
    size = _parse_size(row.get('tire_size_label'))
    brand, pattern = (row.get('brand_name') or '').strip(), (row.get('tire_pattern') or '').strip()
    if not (size and brand and pattern):
        return None
    name = pattern if pattern.lower().startswith(brand.lower() + ' ') else f'{brand} {pattern}'
    label = re.sub(r'(?i)^(\d{2})X/', r'\1X', str(row['tire_size_label']).strip())
    rim = size['rim']
    f = {'name': e(name), 'pattern': e(pattern), 'brand': e(brand), 'size': e(label), 'rim': rim, 'a_rim': _an(rim)}

    if 'sidewall' in size:
        f['measure'] = (f"It is {size['width']} mm wide with a sidewall of about {size['sidewall']} mm. It fits "
                        f"{_an(rim)} {rim}-inch wheel and stands roughly {size['height']} mm tall.")
        f['meaning'] = (f"{size['width']} is the width in millimetres, {size['profile']} is the sidewall height as a "
                        f"percentage of that width, and {rim} is the wheel size in inches.")
    elif 'inch_height' in size:
        f['measure'] = (f"It stands about {size['inch_height']} inches tall, is {size['inch_width']} inches wide and "
                        f"fits {_an(rim)} {rim}-inch wheel.")
        f['meaning'] = (f"{size['inch_height']} is the overall height, {size['inch_width']} is the width and {rim} is "
                        f"the wheel size, all in inches.")
    else:
        f['measure'] = f"It is {size['width']} mm wide and fits {_an(rim)} {rim}-inch wheel."
        f['meaning'] = f"{size['width']} is the width in millimetres and {rim} is the wheel size in inches."

    wall = size.get('sidewall')
    f['ride'] = ''
    if wall and wall >= 140:
        f['ride'] = 'The deep sidewall gives some cushioning over speed bumps and rough edges.'
    elif wall and wall <= 105:
        f['ride'] = 'The sidewall is fairly short, so take extra care around kerbs and potholes.'

    li, sr = str(row.get('tire_load_index') or '').strip(), str(row.get('tire_speed_rating') or '').strip()
    m = re.match(r'^(\d{2,3}(?:/\d{2,3})?)([A-Z]?)$', li)      # van tyres: '106/104R', single / twin wheels
    li, letter = m.groups() if m else ('', '')
    sr = sr if re.match(r'^[A-Z]$', sr) else letter
    kg = _LOAD_KG.get(int(li.split('/')[0])) if li else None
    f['load'] = ''
    if li:
        f['load'] = f'The load index is {li}' + (f', which means up to {kg:,} kg per tyre{" on single wheels" if "/" in li else ""}' if kg else '') + \
                    (f', and the speed rating is {sr}.' if sr else '.')
    f['match'] = (f'Match the load index and speed rating. This tyre is {li}{sr}, and both must be at least equal to '
                  "your car maker's requirement." if li and sr else
                  "Match the load index and speed rating on your car maker's sticker.")

    year, country = row.get('year'), (row.get('country_of_origin') or '').strip()
    country = {'united states': 'the United States', 'united kingdom': 'the United Kingdom', 'great britain':
               'Great Britain', 'netherlands': 'the Netherlands', 'philippines': 'the Philippines',
               'czech republic': 'the Czech Republic'}.get(country.lower(), country)
    f['made'] = ''
    if year and country:
        f['made'] = f'This one is from production year {year} and is made in {e(country)}.'
    elif year:
        f['made'] = f'This one is from production year {year}.'
    elif country:
        f['made'] = f'It is made in {e(country)}.'
    f['dot'] = 'Read the DOT code. Its last four digits show the week and year of production.'

    months = row.get('warranty_months') or 0
    f['warranty'] = ''
    if months > 0:
        f['warranty'] = f'It comes with a {months // 12}-year warranty.' if months % 12 == 0 else \
                        f'It comes with a {months}-month warranty.'

    extra = []
    if run_flat:
        extra.append('This is a run-flat tyre. Fit it only on a car designed for run-flats with a tyre-pressure monitor.')
    if ev:
        extra.append('It is marked for electric cars.')
    if size['c']:
        extra.append('The C in the size marks a commercial tyre, the type vans and pick-ups need, with the correct load rating.')
    if re.search(r'(?<![A-Za-z])(A/T|AT\d?)(?![A-Za-z])', pattern):
        extra.append('This is an all-terrain pattern, which suits mixed road and sand use. Expect a little more road noise.')
    elif re.search(r'(?<![A-Za-z])(H/T|HT\d?)(?![A-Za-z])', pattern):
        extra.append('This is a highway-terrain pattern, which suits 4x4s on tarmac.')
    f['extra'] = ' '.join(extra)

    cars = _cars_for(size)
    f['cars_ul'] = _UL % ''.join(f'<li>{_car_html(c)}</li>' for c in cars) if cars else ''
    f['cars_line'] = _and([_car_html(c, years=False) for c in cars[:3]]) if cars else ''
    f['cars_plain'] = _and([c['name'] + (f" ({c['axle']} tyres only)" if c.get('axle') in ('front', 'rear') else '')
                            for c in cars[:3]]) if cars else ''
    f.update(code=f'{li}{sr}' if li and sr else '', li=li, sr=sr, kg=kg, commercial=size['c'], run_flat=bool(run_flat),
             year=year, all_terrain='all-terrain pattern' in f['extra'])
    f['others'] = ', among others' if len(cars) > 3 else ''

    from services import internal_links
    href = internal_links.size_href_for(label)
    f['all'] = f'Compare <a href="{e(href, quote=True)}" class="{_LINK}">all {f["size"]} tyres</a>.' if href else ''
    return f


def _p(*parts):
    text = ' '.join(x for x in parts if x)
    return f'<p>{text}</p>' if text else ''


def _list(*items):
    return _UL % ''.join(f'<li>{x}</li>' for x in items if x)


_PAIR = 'If you replace only two tyres, fit them as a pair on the same axle.'
_PHOTO = 'Not sure what your sidewall says? Send a photo on WhatsApp and the size can be confirmed for you.'


def _measurements_first(f):
    return ''.join((
        _p(f"The {f['name']} in {f['size']} is made for {f['a_rim']} {f['rim']}-inch wheel.", f['extra'], f['all']),
        _H % f"What {f['size']} measures", _p(f['measure'], f['ride']),
        (_H % 'Which cars use this size?' + _p(f"{f['size']} is a factory size for these cars:") + f['cars_ul'] +
         '<p class="mt-5">A higher trim of the same car may sit on larger wheels, so treat this list as a guide and '
         'your door sticker as the answer.</p>') if f['cars_ul'] else '',
        _H % 'Check before you order', _list(f['match'], f['dot'], _PAIR),
        _H % 'Age and warranty', _p(f['made'], f['warranty'], _PHOTO)))


def _cars_first(f):
    return ''.join((
        _p(f"{f['size']} is a factory size for cars such as the {f['cars_line']}. The {f['name']} is one tyre you can "
           "choose in this size." if f['cars_line'] else
           f"The {f['name']} is a {f['size']} tyre. Check your sidewall first, because the size has to match your wheel.",
           f['all']),
        (_H % f"Cars listed with {f['size']}" + f['cars_ul']) if f['cars_ul'] else '',
        _H % 'Will it fit your car?',
        _p("Year and trim both matter, because the same model can come with other wheel sizes. Your sidewall or the "
           f"sticker inside the driver's door should show {f['size']}.", f['load']),
        _H % f"The {f['pattern']} in this size", _p(f['measure'], f['ride'], f['extra']),
        _p(f['made'], f['warranty'])))


def _code_first(f):
    return ''.join((
        _p(f"The code on your sidewall tells you if the {f['name']} is right for your car. Look for {f['size']}."),
        _H % 'What the numbers mean', _p(f['meaning'], f['load']),
        _H % 'How big is it?', _p(f['measure'], f['ride'], f['extra']),
        (_H % 'Where this size is used' + _p(f"Car makers list {f['size']} for the {f['cars_line']}{f['others']}. Some "
         'trims use another size, so go by the sticker on your own car.')) if f['cars_line'] else '',
        _H % 'How old is the tyre?',
        _p(f['made'], "You can check it yourself: the last four digits of the DOT code show the week and year of "
           'production.', f['warranty']),
        _p(f['all'])))


def _uae_driving(f):
    return ''.join((
        _p(f"The {f['name']} is a {f['size']} tyre for {f['a_rim']} {f['rim']}-inch wheel.", f['made'], f['extra']),
        _H % 'On UAE roads',
        _p(f['ride'], 'Summer heat is hard on underinflated tyres, so set the pressure from your door sticker when the '
           "tyres are cold. Replace tyres before the tread reaches 1.6 mm, the legal minimum for passenger cars. Dubai's "
           'RTA also recommends changing them no later than five years.'),
        _H % 'Size and load', _p(f['measure'], f['load']),
        (_H % 'Cars that use this size' + f['cars_ul']) if f['cars_ul'] else '',
        _H % 'Before you book',
        _list(f"Your sidewall or the sticker inside the driver's door should show {f['size']}.", _PAIR, f['warranty']),
        '<p class="mt-5">%s</p>' % f['all'] if f['all'] else ''))


def _questions(f):
    return ''.join((
        _p(f"Thinking about the {f['name']} in {f['size']}? These are the points to check first.", f['all']),
        _H % f"Will the {f['pattern']} fit my car?",
        _p(f"It is the right size if your sidewall or door sticker shows {f['size']}.",
           f"That is a factory size for the {f['cars_line']}{f['others']}." if f['cars_line'] else '',
           f"A {f['rim']}-inch tyre cannot go on any other wheel size.".replace('A ', _an(f['rim']).capitalize() + ' ', 1)),
        _H % 'What are its measurements?', _p(f['measure'], f['ride']),
        _H % 'What load and speed is it rated for?' if f['load'] else '',
        _p(f['load'], 'Both must be at least equal to your car maker\'s requirement.' if f['load'] else '', f['extra']),
        _H % 'Should I change all four tyres?',
        _p('Four matching tyres give the most even grip.', _PAIR),
        (_H % 'When was it made?' + _p(f['made'], f['warranty'])) if f['made'] else _p(f['warranty'])))


def faqs(row, run_flat=False, ev=False):
    """[{'question', 'answer'}] (plain text) for the FAQ section of the product page, [] when the facts are unknown.
    They answer what the description does not, 25-60 words each as in the content guide."""
    try:
        f = _facts(row, run_flat, ev)
        if not f:
            return []
        t = {k: html_lib.unescape(v) if isinstance(v, str) else v for k, v in f.items()}
        name, size, out = t['name'], t['size'], []

        def add(question, *answer):
            out.append({'question': question, 'answer': ' '.join(a for a in answer if a)})

        add(f'Which cars can use the {name} in {size}?',
            f"{size} is a factory size for the {t['cars_plain']}{t['others']}. The years and trims differ, so check that "
            "the sticker inside your driver's door shows this size." if t['cars_plain'] else
            f"Cars and vans with {size} on the sticker inside the driver's door. The size is also printed on the sidewall "
            'of your current tyres.',
            'If you are not sure, send a photo of your sidewall on WhatsApp before you order.')
        if t['code']:
            add(f"What does {t['code']} mean on this tyre?",
                f"{t['li']} is the load index" + (f", up to {t['kg']:,} kg per tyre{' on single wheels' if '/' in t['li'] else ''}" if t['kg'] else '') +
                f". {t['sr']} is the speed rating.", "You can fit a tyre with higher ratings than your car maker asks for, "
                'but not one with lower ratings.')
        add(f'Can I fit a different size instead of {size}?',
            'Only if your car maker lists that size for your model. A tyre with a different overall height can affect the '
            'speedometer and stability systems. The load index and speed rating must also meet the original requirement.')
        if t['run_flat']:
            add('Can I put this run-flat tyre on any car?',
                'No. Run-flats belong on cars designed for them, with a tyre-pressure monitor, because you may not notice '
                'the loss of air while driving. If your car came with standard tyres, ask a fitter before you change type.')
        elif t['commercial']:
            add('Why does this size have a C at the end?',
                'The C marks a commercial tyre. It is built for the heavier loads that vans and pick-ups carry. If your '
                'vehicle came with C tyres, replace them with C tyres that have the same or a higher load index.')
        elif t['all_terrain']:
            add(f'Is the {name} suitable for sand and gravel?',
                'It has an all-terrain pattern, which suits mixed road and sand use. If you lower the pressure for soft '
                'sand, return to the pressure on your door sticker before you rejoin the highway.')
        else:
            add(f'Is the {size} size suitable for desert driving?',
                'The size does not decide that, the tread does. A road tyre is made for tarmac. For regular sand or gravel, '
                'choose an all-terrain pattern in your size, and return to road pressure before you rejoin the highway.')
        add('How do I check when this tyre was made?',
            f"This tyre is listed as production year {t['year']}." if t['year'] else '',
            'To check it yourself, find the DOT code on the sidewall. Its last four digits are the week and year of '
            'production, so 1026 means week 10 of 2026.')
        add(f'When should I replace my {size} tyres in the UAE?',
            "Replace them before the tread reaches 1.6 mm, the legal minimum for passenger cars. Dubai's RTA also recommends "
            'changing tyres no later than five years. Cracks, bulges or cuts mean you should replace them sooner.')
        return out
    except Exception:
        logger.exception('product FAQs could not be built for product %s', row.get('id'))
        return []


SAMPLES = (_measurements_first, _cars_first, _code_first, _uae_driving, _questions)


def build(row, run_flat=False, ev=False, sample=None):
    """HTML description for a products row (with brand_name), '' when its size, brand or pattern is unknown.
    The sample depends on the product id only, so a product always keeps the same one."""
    try:
        facts = _facts(row, run_flat, ev)
        if not facts:
            return ''
        index = int(row.get('id') or 0) if sample is None else sample
        return SAMPLES[index % len(SAMPLES)](facts)
    except Exception:
        logger.exception('product description could not be built for product %s', row.get('id'))
        return ''
