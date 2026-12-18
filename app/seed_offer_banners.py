"""Create the offer banners that /special-offers used to hard-code (templates/Client/special-offers.html).

The static page showed two offers, repeated as placeholders. This creates them as Offer Banners
("Special Offers Page"), copying their images from static/assets/images/ into the banner image
folder (services/banner_images.py), so the page is built from the database from now on.

Safe to run again: a banner whose Page URL already exists is skipped (nothing is overwritten).

    python app/seed_offer_banners.py --dry-run     show what would be created
    python app/seed_offer_banners.py               create them
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from services import banner_images  # noqa: E402
from services import offer_banners as ob  # noqa: E402

ASSETS = os.path.join(banner_images.PROJECT_ROOT, 'static', 'assets', 'images')

OFFERS = [
    {
        'name': 'New Arrival 2026 Tyres',
        'url_key': 'new-arrival-2026-tyres',
        'title': 'New Arrival 2026 Tyres in the UAE: Best Product for the Best Price',
        'asset': 'new-arrival-2026-tyres-uae-new.webp',
        'url_banner': '/tyres',
        'sort_order': 1,
        'page_content': '<p>The new 2026 tyre range is in stock now, with fitting at a partner centre near you '
                        'or by mobile van at your location across the UAE.</p>',
    },
    {
        'name': 'Buy Now, Pay Later with Tabby',
        'url_key': 'buy-tyres-now-pay-later-tabby',
        'title': 'Buy Tyres Now, Pay Later with Tabby: 0% Interest, Pay in 4 Months',
        'asset': 'buy-tyres-uae-pay-in-installment-tabby.webp',
        'url_banner': '/tyres',
        'sort_order': 2,
        'page_content': '<p>Pay for your tyres in 4 monthly payments with tabby, with 0% interest.</p>',
    },
]


class _AssetUpload:
    def __init__(self, path):
        self.filename = os.path.basename(path)
        self.stream = open(path, 'rb')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry_run = '--dry-run' in argv
    created = 0
    for offer in OFFERS:
        if ob.url_key_taken(ob.DEFAULT_STORE, offer['url_key']):
            print(f'skip   /special-offers/{offer["url_key"]}: already exists')
            continue
        asset = os.path.join(ASSETS, offer['asset'])
        if not os.path.isfile(asset):
            print(f'skip   /special-offers/{offer["url_key"]}: image {asset} not found')
            continue
        if dry_run:
            print(f'would create /special-offers/{offer["url_key"]} "{offer["name"]}" from {offer["asset"]}')
            continue
        upload = _AssetUpload(asset)
        try:
            image = banner_images.save_upload(upload)
        finally:
            upload.stream.close()
        values = {'store_code': ob.DEFAULT_STORE, 'name': offer['name'], 'url_key': offer['url_key'], 'status': 1,
                  'type': ob.TYPE_IMAGE, 'image': image, 'image_mobile': None, 'title': offer['title'],
                  'url_banner': offer['url_banner'], 'newtab': 0, 'content': '', 'display_from': None,
                  'display_to': None, 'sort_order': offer['sort_order'], 'page_content': offer['page_content'],
                  'meta_title': '', 'meta_description': ''}
        try:
            banner_id = ob.save_banner(values, ['special_offers'])
        except Exception:
            banner_images.delete_if_unused(image, lambda p: False)
            raise
        created += 1
        print(f'create /special-offers/{offer["url_key"]} (id {banner_id}), image {image}')
    print('Dry run: nothing was written.' if dry_run else f'{created} banner(s) created.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
