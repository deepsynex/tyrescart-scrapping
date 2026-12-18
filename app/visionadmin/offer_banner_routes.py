"""VisionAdmin > Marketing > Offer Banners: the "Manage Banners" grid and the New / Edit Banner form.

Pages
    GET  /visionadmin/marketing/offer-banners                  list (grid filled from the JSON API)
    GET  /visionadmin/marketing/offer-banners/new              form
    GET  /visionadmin/marketing/offer-banners/<id>/edit        form
JSON API (mutations need the X-CSRF-Token header = session csrf_token)
    GET  /visionadmin/api/offer-banners                        search, filters, sort, paging
    POST /visionadmin/api/offer-banners                        create (multipart form)
    POST /visionadmin/api/offer-banners/<id>                   update (multipart form)
    POST /visionadmin/api/offer-banners/<id>/delete            delete one
    POST /visionadmin/api/offer-banners/bulk                   {"action": enable|disable|delete, "ids": [...]}

Validation is in services/offer_banners.BannerForm; images in services/banner_images.
"""
import logging
import secrets

from flask import abort, jsonify, render_template, request, session

from services import banner_images
from services import offer_banners as ob

logger = logging.getLogger(__name__)

LIST_URL = '/visionadmin/marketing/offer-banners'


def _csrf_ok():
    token = session.get('csrf_token')
    return bool(token) and secrets.compare_digest(token, request.headers.get('X-CSRF-Token', ''))


def _ensure_csrf_token():
    if not session.get('csrf_token'):
        session['csrf_token'] = secrets.token_hex(16)


def _fmt(dt):
    return dt.strftime('%d %b %Y, %H:%M') if dt else ''


def _grid_row(b):
    return {
        'id': b['id'],
        'thumb': ob.image_url(b) if b.get('image') else '',
        'name': b['name'],
        'url_key': b['url_key'],
        'type': ob.TYPE_LABELS.get(b['type'], b['type']),
        'status': bool(b['status']),
        'live': ob.is_live(b),
        'display_pages': [ob.PAGE_CODES[c] for c in b.get('display_pages', []) if c in ob.PAGE_CODES],
        'created_at': _fmt(b.get('created_at')),
        'updated_at': _fmt(b.get('updated_at')),
        'edit_url': f"{LIST_URL}/{b['id']}/edit",
        'offer_url': ob.offer_path(b['url_key']),
    }


def _form_values(b):
    """The banner as the form's Alpine state."""
    b = b or {}
    return {
        'id': b.get('id'),
        'name': b.get('name') or '',
        'store_code': b.get('store_code') or ob.DEFAULT_STORE,
        'url_key': b.get('url_key') or '',
        'status': '1' if b.get('status', 1) else '0',
        'type': str(b.get('type') or 0),
        'image_url': ob.image_url(b) if b.get('image') else '',
        'image_mobile_url': banner_images.public_url(b.get('image_mobile')) if b.get('image_mobile') else '',
        'image_path': b.get('image') or '',
        'image_mobile_path': b.get('image_mobile') or '',
        'title': b.get('title') or '',
        'url_banner': b.get('url_banner') or '',
        'newtab': '1' if b.get('newtab') else '0',
        'content': b.get('content') or '',
        'display_pages': b.get('display_pages') or [],
        'display_from': b['display_from'].strftime('%Y-%m-%d') if b.get('display_from') else '',
        'display_to': b['display_to'].strftime('%Y-%m-%d') if b.get('display_to') else '',
        'sort_order': b.get('sort_order') or 0,
        'page_content': b.get('page_content') or '',
        'meta_title': b.get('meta_title') or '',
        'meta_description': b.get('meta_description') or '',
    }


def _uploaded(name):
    f = request.files.get(name)
    return f if f and f.filename else None


def save_from_request(banner_id=None):
    """Validate the posted form, store new images, save the row and clear replaced images.
    Returns (json_dict, http_status)."""
    existing = None
    if banner_id:
        existing = ob.get_banner(banner_id)
        if not existing:
            return {'success': False, 'message': 'This banner no longer exists.'}, 404
    up_desktop, up_mobile = _uploaded('image'), _uploaded('image_mobile')
    form = ob.BannerForm(request.form, existing, new_image=bool(up_desktop), new_image_mobile=bool(up_mobile),
                         url_key_taken=ob.url_key_taken, store_host=request.host)
    if not form.validate():
        return {'success': False, 'message': 'Please fix the highlighted fields.', 'errors': form.errors}, 422
    d = form.data

    new_files = []
    for field, upload in (('image', up_desktop), ('image_mobile', up_mobile)):
        if not upload:
            continue
        try:
            new_files.append(banner_images.save_upload(upload))
        except banner_images.ImageError as e:
            for path in new_files:          # the desktop file saved a moment ago
                banner_images.delete_if_unused(path, lambda p: False)
            return {'success': False, 'message': 'Please fix the highlighted fields.', 'errors': {field: str(e)}}, 422

    old = existing or {}
    image = new_files[0] if up_desktop else (None if d['remove_image'] else old.get('image'))
    image_mobile = (new_files[-1] if up_mobile
                    else (None if d['remove_image_mobile'] else old.get('image_mobile')))
    values = {k: d[k] for k in ob.COLUMNS if k in d}
    values.update(image=image, image_mobile=image_mobile)
    try:
        saved_id = ob.save_banner(values, d['display_pages'], banner_id)
    except Exception:
        logger.exception('Offer banner save failed')
        for path in new_files:
            banner_images.delete_if_unused(path, lambda p: False)
        return {'success': False, 'message': 'The banner could not be saved. Please try again.'}, 500

    # Files this banner no longer uses: delete them unless another banner still does.
    for path in {old.get('image'), old.get('image_mobile')} - {image, image_mobile, None, ''}:
        banner_images.delete_if_unused(path, lambda p: ob.image_in_use(p))

    return {'success': True, 'id': saved_id, 'warnings': form.warnings,
            'message': 'The banner has been saved.',
            'edit_url': f'{LIST_URL}/{saved_id}/edit', 'list_url': LIST_URL}, 200


def register_offer_banner_routes(app, login_required):

    @app.route(LIST_URL, methods=['GET'])
    @app.route('/visionadmin/offer-banners', methods=['GET'])
    @login_required
    def visionadmin_offer_banners():
        _ensure_csrf_token()
        try:
            ready = ob.tables_exist()
        except Exception:
            ready = False
        return render_template('visionadmin/offer_banners.html', page='offer_banners', section='marketing',
                               tables_ready=ready, types=ob.TYPE_LABELS,
                               page_codes=ob.PAGE_CODES, per_page_choices=ob.PER_PAGE_CHOICES)

    @app.route('/visionadmin/api/offer-banners', methods=['GET'])
    @login_required
    def visionadmin_offer_banners_data():
        a = request.args
        try:
            per_page = int(a.get('per_page') or 20)
            page = int(a.get('page') or 1)
        except ValueError:
            per_page, page = 20, 1
        try:
            rows, total = ob.list_banners(q=(a.get('q') or '').strip(), status=a.get('status', ''),
                                          type_=a.get('type', ''),
                                          page_code=a.get('page_code', ''), sort=a.get('sort', 'id'),
                                          direction=a.get('dir', 'desc'), page=page, per_page=per_page)
        except Exception:
            logger.exception('Offer banner list failed')
            return jsonify({'success': False, 'message': 'Banners could not be loaded.'}), 500
        return jsonify({'success': True, 'rows': [_grid_row(r) for r in rows], 'total': total})

    @app.route('/visionadmin/api/offer-banners/bulk', methods=['POST'])
    @login_required
    def visionadmin_offer_banners_bulk():
        if not _csrf_ok():
            return jsonify({'success': False, 'message': 'Your session has expired. Reload the page.'}), 403
        body = request.get_json(silent=True) or {}
        try:
            ids = [int(i) for i in body.get('ids') or []]
        except (TypeError, ValueError):
            ids = []
        action = body.get('action')
        if not ids or action not in ('enable', 'disable', 'delete'):
            return jsonify({'success': False, 'message': 'Choose banners and an action.'}), 400
        if action == 'delete':
            n = ob.delete_banners(ids)
            return jsonify({'success': True, 'message': f'{n} banner(s) deleted.'})
        ob.set_status(ids, action == 'enable')
        return jsonify({'success': True, 'message': f'{len(ids)} banner(s) {action}d.'})

    @app.route(f'{LIST_URL}/new', methods=['GET'])
    @login_required
    def visionadmin_offer_banner_new():
        _ensure_csrf_token()
        return render_template('visionadmin/offer_banner_form.html', page='offer_banners', section='marketing',
                               banner=_form_values(None), mode='new', **_form_lookups())

    @app.route(f'{LIST_URL}/<int:banner_id>/edit', methods=['GET'])
    @login_required
    def visionadmin_offer_banner_edit(banner_id):
        _ensure_csrf_token()
        banner = ob.get_banner(banner_id)
        if not banner:
            abort(404)
        return render_template('visionadmin/offer_banner_form.html', page='offer_banners', section='marketing',
                               banner=_form_values(banner), mode='edit', **_form_lookups())

    @app.route('/visionadmin/api/offer-banners', methods=['POST'])
    @app.route('/visionadmin/api/offer-banners/<int:banner_id>', methods=['POST'])
    @login_required
    def visionadmin_offer_banner_save(banner_id=None):
        if not _csrf_ok():
            return jsonify({'success': False, 'message': 'Your session has expired. Reload the page.'}), 403
        body, status = save_from_request(banner_id)
        return jsonify(body), status

    @app.route('/visionadmin/api/offer-banners/<int:banner_id>/delete', methods=['POST'])
    @login_required
    def visionadmin_offer_banner_delete(banner_id):
        if not _csrf_ok():
            return jsonify({'success': False, 'message': 'Your session has expired. Reload the page.'}), 403
        n = ob.delete_banners([banner_id])
        if not n:
            return jsonify({'success': False, 'message': 'This banner no longer exists.'}), 404
        return jsonify({'success': True, 'message': 'The banner has been deleted.', 'list_url': LIST_URL})


def _form_lookups():
    return {'types': ob.TYPE_LABELS, 'page_codes': ob.PAGE_CODES,
            'image_types': ', '.join(e.upper() for e in banner_images.ALLOWED_EXTENSIONS),
            'max_upload_mb': banner_images.max_upload_bytes() // (1024 * 1024),
            'meta_title_limit': ob.META_TITLE_LIMIT, 'meta_description_limit': ob.META_DESCRIPTION_LIMIT}
