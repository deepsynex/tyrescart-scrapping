"""POST /graphql: the partner GraphQL API (services/graphql_api.py). Partner guide: tyresvision_graphql_api.md"""
from flask import Blueprint, jsonify, request

from services import graphql_api

graphql_bp = Blueprint('graphql_api', __name__)


def _reply(body, status=200):
    resp = jsonify(body)
    resp.status_code = status
    resp.headers['Cache-Control'] = 'private, no-store, max-age=0'      # prices and stock; never at Cloudflare
    if status == 401:
        resp.headers['WWW-Authenticate'] = 'Basic realm="TyresVision API"'
    return resp


def _error(message, status):
    return _reply({'errors': [{'message': message}]}, status)


@graphql_bp.route('/graphql', methods=['GET', 'POST'], strict_slashes=False)
def graphql_endpoint():
    if not graphql_api.is_configured():
        return _error('The API is not enabled on this site.', 503)
    if not graphql_api.is_authorized(request.headers):
        return _error('Wrong or missing login: send HTTP Basic auth or the X-Klever-Api-Key header.', 401)
    if request.method != 'POST':
        return _error('Send the query with POST, as JSON: {"query": "...", "variables": {...}}', 405)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get('query'), str) or not body['query'].strip():
        return _error('The body must be JSON with a "query" text.', 400)
    variables = body.get('variables')
    if variables is not None and not isinstance(variables, dict):
        return _error('"variables" must be a JSON object.', 400)
    return _reply(graphql_api.run(body['query'], variables, body.get('operationName')))
