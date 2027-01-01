"""SEO titles and descriptions for the car pages (/tyres/cars/<make> and /tyres/cars/<make>/<model>).

Car makes and models are not database rows (they come from the fitment API), so there is no admin field to hold
their SEO text. From the SEO content map: the 124 make pages are in seo_car_makes.json and the 1300 model pages in
seo_car_models.json (title, description, h1, small = text under the H1, long = long description as plain text);
a model without a row follows the fixed rule below. Their FAQs are in the page_faqs table (services/seo_content.py).
Brand and tyre-size pages are different: their SEO text is in Catalog > Categories (Meta Title / Meta Description).
"""
import json
import os

_SUFFIX = 'TyresVision'
_TITLE_MAX = 60
_DESC_MIN, _DESC_MAX = 140, 160

_makes = None
_models = None


def _load_makes():
    global _makes
    if _makes is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seo_car_makes.json')
        try:
            with open(path, encoding='utf-8') as fh:
                _makes = json.load(fh)
        except Exception:
            _makes = {}
    return _makes


def _load_models():
    global _models
    if _models is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seo_car_models.json')
        try:
            with open(path, encoding='utf-8') as fh:
                _models = json.load(fh)
        except Exception:
            _models = {}
    return _models


def car_model_meta(make_slug, model_slug):
    """{'name', 'title', 'description', 'h1', 'small', 'long'} for a car model page, or None when it has no row."""
    return _load_models().get(f"{(make_slug or '').strip().lower()}/{(model_slug or '').strip().lower()}")


def car_make_meta(make_slug):
    """{'name', 'title', 'description', 'h1', 'small', 'long'} for a car make page, or None when it has no row."""
    return _load_makes().get((make_slug or '').strip().lower())


def car_make_name(make_slug, fallback):
    """The make's approved display name (e.g. 'Mercedes-Benz' for 'mercedes'), else the fallback."""
    meta = car_make_meta(make_slug)
    return meta['name'] if meta else fallback


def car_model_title(make, model):
    """Model page title: the first of three patterns that is 60 characters or fewer."""
    name = f"{make} {model}".strip()
    options = (
        f"Buy {name} Tyres Online in Dubai & UAE | {_SUFFIX}",
        f"Buy {name} Tyres Online in UAE | {_SUFFIX}",
        f"{name} Tyres in UAE | {_SUFFIX}",
    )
    for option in options:
        if len(option) <= _TITLE_MAX:
            return option
    return options[-1]


def car_model_description(make, model, rims=(), brands=()):
    """Model page description: the first option that is 140-160 characters.

    rims: rim sizes in inches of the tyres listed on the page. brands: tyre brand names on the page, most
    products first. Without tyres on the page the general options (no sizes, no brands) are used."""
    name = f"{make} {model}".strip()
    lead = f"Need new tyres for your {name}?"
    options = []
    rim_values = sorted({int(float(r)) for r in rims if str(r).replace('.', '', 1).isdigit()})
    brand_names = [b for b in brands if b]
    if rim_values and len(brand_names) >= 2:
        sizes = (f"{rim_values[0]} inch tyres" if len(rim_values) == 1
                 else f"{rim_values[0]} to {rim_values[-1]} inch sizes")
        if len(brand_names) >= 3:
            three = f"{brand_names[0]}, {brand_names[1]}, {brand_names[2]} and more"
            options.append(f"{lead} Compare {sizes} from {three}, then buy online and book fitting in Dubai or Abu Dhabi.")
            options.append(f"{lead} Compare {sizes} from {three}, then buy online and book fitting in Dubai.")
        two = f"{brand_names[0]}, {brand_names[1]} and more"
        options.append(f"{lead} Compare {sizes} from {two}, then buy online and book fitting in Dubai, Abu Dhabi or Sharjah.")
    options.append(f"{lead} Compare tyres that fit from top brands, then buy online and book fitting in Dubai, "
                   f"Abu Dhabi, Sharjah and across the UAE.")
    last = f"{lead} Compare tyres that fit from top brands, then buy online and book fitting in Dubai and across the UAE."
    for option in options:
        if _DESC_MIN <= len(option) <= _DESC_MAX:
            return option
    return last
