"""Image storage for Offer Banners (banner.image / banner.image_mobile).

The database keeps only a path RELATIVE to the image root, Magento style:
    buy3-get1-free-roadx-tyres-offer-uae.webp  ->  b/u/buy3-get1-free-roadx-tyres-offer-uae.webp
The file itself lives on disk at IMAGE_ROOT/b/u/..., and its public URL is IMAGE_BASE_URL + path.
The domain is never stored, so the same rows work on local, QA and live.

Settings (.env, read on every call so tests can change them):
    OFFER_BANNER_IMAGE_ROOT       folder on disk          default <project>/static/uploads/offer-banners
    OFFER_BANNER_IMAGE_BASE_URL   URL prefix of that dir  default /static/uploads/offer-banners/
    OFFER_BANNER_MAX_UPLOAD_MB    largest upload          default 5
"""
import os
import re

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ALLOWED_EXTENSIONS = ('jpg', 'jpeg', 'png', 'gif', 'webp')


class ImageError(ValueError):
    """An upload that is not accepted (wrong type, too big, not really an image)."""


def image_root():
    return os.path.abspath(os.environ.get('OFFER_BANNER_IMAGE_ROOT')
                           or os.path.join(PROJECT_ROOT, 'static', 'uploads', 'offer-banners'))


def image_base_url():
    base = os.environ.get('OFFER_BANNER_IMAGE_BASE_URL') or '/static/uploads/offer-banners/'
    return base if base.endswith('/') else base + '/'


def max_upload_bytes():
    try:
        mb = float(os.environ.get('OFFER_BANNER_MAX_UPLOAD_MB') or 5)
    except ValueError:
        mb = 5
    return int(mb * 1024 * 1024)


def public_url(path):
    """IMAGE_BASE_URL + relative path; '' for no image."""
    path = (path or '').strip().lstrip('/')
    return image_base_url() + path if path else ''


def clean_filename(name):
    """Lowercase, and every character outside [a-z0-9_.-] becomes '_'. Any folder part is dropped,
    and a name with no usable stem becomes 'image'."""
    name = os.path.basename((name or '').replace('\\', '/')).lower()
    name = re.sub(r'[^a-z0-9_.-]', '_', name)
    stem, dot, ext = name.rpartition('.')
    if not dot:
        stem, ext = name, ''
    stem = stem.strip('.') or 'image'           # no hidden files such as ".webp"
    return f'{stem}.{ext}' if ext else stem


def dispersion_dir(filename):
    """Magento folder for a file name: its 1st and 2nd characters, '.' replaced with '_'.
    'buy3.webp' -> 'b/u', 'a.png' -> 'a/_'."""
    chars = (filename + '__')[:2].replace('.', '_')
    return f'{chars[0]}/{chars[1]}'


def _extension(filename):
    return filename.rpartition('.')[2] if '.' in filename else ''


def _looks_like_image(head, ext):
    """True when the first bytes match the declared type, so a renamed script is not accepted."""
    if ext in ('jpg', 'jpeg'):
        return head[:3] == b'\xff\xd8\xff'
    if ext == 'png':
        return head[:8] == b'\x89PNG\r\n\x1a\n'
    if ext == 'gif':
        return head[:6] in (b'GIF87a', b'GIF89a')
    if ext == 'webp':
        return head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    return False


def _read_limited(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ImageError(f'The image is larger than {limit // (1024 * 1024)} MB.')
    return data


def save_upload(file_storage):
    """Save an uploaded image (werkzeug FileStorage or anything with .filename and .stream/.read)
    under IMAGE_ROOT/x/y/<clean name>, adding _1, _2 ... when that name is taken.
    Returns the relative path to store in the database."""
    filename = clean_filename(getattr(file_storage, 'filename', '') or '')
    ext = _extension(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise ImageError('Only JPG, JPEG, PNG, GIF and WEBP images can be uploaded.')
    stream = getattr(file_storage, 'stream', None) or file_storage
    data = _read_limited(stream, max_upload_bytes())
    if not data:
        raise ImageError('The image file is empty.')
    if not _looks_like_image(data[:16], ext):
        raise ImageError('The file is not a valid image of its type.')

    folder = dispersion_dir(filename)
    target_dir = os.path.join(image_root(), *folder.split('/'))
    os.makedirs(target_dir, exist_ok=True)
    stem = filename[:-(len(ext) + 1)]
    candidate, n = filename, 0
    while True:
        try:
            # 'xb' fails if the name exists, so two uploads at once never overwrite each other
            with open(os.path.join(target_dir, candidate), 'xb') as fh:
                fh.write(data)
            break
        except FileExistsError:
            n += 1
            candidate = f'{stem}_{n}.{ext}'
    return f'{folder}/{candidate}'


def absolute_path(rel_path):
    """Disk path of a stored relative path; None when it would point outside IMAGE_ROOT."""
    rel_path = (rel_path or '').strip().replace('\\', '/').lstrip('/')
    if not rel_path:
        return None
    root = image_root()
    full = os.path.abspath(os.path.join(root, *rel_path.split('/')))
    if os.path.commonpath([root, full]) != root:
        return None
    return full


def delete_if_unused(rel_path, is_used):
    """Delete the file of `rel_path` unless is_used(rel_path) says another banner still uses it.
    Returns True when a file was deleted."""
    full = absolute_path(rel_path)
    if not full or is_used(rel_path):
        return False
    try:
        os.remove(full)
        return True
    except FileNotFoundError:
        return False
