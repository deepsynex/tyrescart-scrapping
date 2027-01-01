# Offer Banners & Offer Pages

VisionAdmin → **Marketing → Offer Banners** replaces the Magento Mageplaza Banner Slider and its
custom offer-page fields. Each offer is one row with a "Display on Page" multi-select, instead of
up to five copies of the same offer.

The storefront is English-only, so every banner belongs to the `en` store view. The `store_code`
column is kept so another store view can be added later.

## What is where

| Part | File |
|---|---|
| Tables, validation (the banner "schema"), database access, display rules | `app/services/offer_banners.py` |
| Image storage (relative paths, Magento folders, file checks) | `app/services/banner_images.py` |
| Page Content cleaner (allowed tags only) | `app/services/html_clean.py` |
| Migration | `app/migrate_offer_banners.py` (also run by `app/init_db.py`) |
| Admin routes | `app/visionadmin/offer_banner_routes.py` |
| Admin templates | `templates/visionadmin/offer_banners.html` (list), `templates/visionadmin/offer_banner_form.html` (form) |
| Storefront routes | `app/siteapp/offer_pages.py` |
| Storefront templates | `templates/Client/special-offers.html` (list), `templates/Client/offers/offer.html`, `_banner_section.html` |
| Magento import | `app/import_magento_banners.py` |
| The two offers the static /special-offers page showed | `app/seed_offer_banners.py` |
| Tests | `tests/test_offer_banners.py` |

The spec's stack (FastAPI, SQLAlchemy, Alembic, Pydantic) was adapted to this app: Flask + PyMySQL.
The migration is an idempotent `CREATE TABLE IF NOT EXISTS` script, like `init_db.py`, and the form
schema is `BannerForm` in `services/offer_banners.py`.

## Setup

1. Create the tables, once per database. This is safe to run again.
   ```
   python app/migrate_offer_banners.py          # or: python app/migrate_offer_banners.py --sql  (print the SQL only)
   ```
   Until the tables exist, the admin page shows a notice and `/special-offers` shows "no offers right now".
2. Create the two offers the old static `/special-offers` page showed (New Arrival 2026 Tyres; Buy Now, Pay Later
   with Tabby). Their images are copied from `static/assets/images/` into the banner image folder. Safe to run again.
   ```
   python app/seed_offer_banners.py --dry-run
   python app/seed_offer_banners.py
   ```
3. Optional settings in `.env`:

   | Setting | Default | Meaning |
   |---|---|---|
   | `OFFER_BANNER_IMAGE_ROOT` | `<project>/static/uploads/offer-banners` | Folder on disk for banner images (IMAGE_ROOT) |
   | `OFFER_BANNER_IMAGE_BASE_URL` | `/static/uploads/offer-banners/` | URL prefix of that folder (IMAGE_BASE_URL). Can be a CDN URL |
   | `OFFER_BANNER_MAX_UPLOAD_MB` | `5` | Largest image upload |
   | `OFFER_BANNER_LOCAL_DOMAINS` | `tyrescart.com,tyrescart.ae,tyresvision.com` | Banner Links to these domains are shown as paths on the current store |

   The database connection is the app's usual one (`DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`,
   `DB_NAME` in `.env`), which stands in for the spec's `DATABASE_URL`.
4. Rebuild Tailwind after deploying the templates (`npm run build:css`, or `npm run watch:css` on a
   server that is already running it). The new pages use classes that the current `tailwind.css` may not have yet.

## Images

* Only JPG, JPEG, PNG, GIF and WEBP are accepted.
  * The file's first bytes must match its type, so a renamed `.php` is rejected.
  * Files over the size limit are rejected.
* File names are cleaned: lowercase, and every character outside `[a-z0-9_.-]` becomes `_`.
* Files are saved Magento-style under `IMAGE_ROOT/<1st char>/<2nd char>/`, with `.` replaced by `_` in those folder names.
  * Example: `b/u/buy3-get1-free-roadx-tyres-offer-uae.webp`.
  * A name that already exists gets `_1`, `_2` and so on.
* The database stores only that relative path, never a domain. The public URL is `IMAGE_BASE_URL` + the path.
* When an image is replaced or removed, or its banner is deleted, the old file is deleted unless another banner still uses it.
* The mobile image is optional. When it is empty, the desktop image is used.

## Storefront

* `/special-offers` lists the live banners that have **Special Offers Page** ticked, as cards linking to their offer pages.
  * With none live, it says there are no offers right now. The page no longer has any hard-coded offers.
* `/special-offers/<page-url>` shows one offer:
  * H1: the Banner title, or the Name without any "- en special_offers" style suffix;
  * then the banner image (`<picture>` with the mobile source), the Page Content and **Shop Now** (the Banner Link);
  * meta title, meta description and canonical tags;
  * a 404 when the offer is missing, disabled or outside its display dates.
* "Live" means: Status enabled, and today is within Display From / Display To when they are set. Those are whole days, in UAE time.
* Banner sections for the other display pages (Homepage Offers, Services Page, Home USP Slider) are ready but not yet placed on those pages. To show one, add:
  ```jinja
  {% from 'Client/offers/_banner_section.html' import offer_banner_section %}
  {{ offer_banner_section(offer_banners_for('homepage')) }}   {# or 'services', 'home_usp' #}
  ```
  A section renders nothing when no banner is live, so it is safe to add before any banners exist.

## Importing the Magento banners

```
# preview (writes nothing)
python app/import_magento_banners.py --csv banners.csv --media /path/to/magento/pub/media/mageplaza/bannerslider/banner/image --dry-run
# or straight from the Magento database
python app/import_magento_banners.py --magento-db mysql://user:password@host:3306/magento --media ... --dry-run
# run it for real: the same command without --dry-run
```

* **Store view:** read from the name suffix.
  * A record with no suffix is imported as `en` and listed for review.
  * `- ar` records are listed and not imported, because the storefront is English-only.
* **Merging:** records with the same Page URL and store view are merged into one banner.
  * Their display pages are combined, from the suffix or from a `display_pages` / `page_code` column.
  * The banner is enabled if any copy was enabled, and gets the lowest sort order.
  * The suffix is removed from the Name and from the Banner title.
* **Images:** paths are kept exactly as they are. Files are copied from `--media` into `IMAGE_ROOT`, and a file already there is never overwritten.
* **Page URL clashes are listed, not overwritten.** This covers two different offers on one URL key (such as "tyrescart-uae-special-offer") and a key that is already in the `banner` table.
* **Banner Links** are imported as they are. Links to tyrescart.com / .ae are shown on the site as paths on the current store (see `OFFER_BANNER_LOCAL_DOMAINS`).

## Tests

```
venv\Scripts\python.exe -m pip install pytest      # once
venv\Scripts\python.exe -m pytest tests/test_offer_banners.py -q
```

The tests write no database rows. Images go to a temporary folder, and the offer-page route tests use a fake banner.
