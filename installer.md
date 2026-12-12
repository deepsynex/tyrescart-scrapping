# Tyres Vision – sync fitting centres (Store Locator) through GraphQL (for the Python developer)

Read-only. Returns Magento's **Stores > Store Locator** rows (outlets, mobile van per emirate, delivery row)
so the Tyres Vision admin can keep its own list in step. Module: `Klever_StoreLocatorGraphql` (QA, 2026-12-12).

| | |
|---|---|
| Endpoint (QA) | `https://qa.tyrescart.ae/graphql` (basic auth on QA) |
| Method | `POST`, JSON `{"query": "...", "variables": {...}}` |
| Headers | `Content-Type: application/json`, **`Store: tyresvision`**, **`X-Klever-Api-Key: <key>`** (given separately) |

Without the key: `Invalid or missing API key.`

## Query
```graphql
query ($f: KleverFittingCentreFilterInput) {
  kleverFittingCentres(filter: $f) {
    id type service_type
    name name_ar address address_ar city city_ar region country postcode
    phone email latitude longitude url_key image_url external_link
    is_active coming_soon allow_checkout
    shipping_amount courier_charge sort_order skip_days skip_hours cutoff_time
    opening_hours { day slots { from to } }
    store_view_ids created_at updated_at
  }
}
```

### Filter (all optional)
| Field | Meaning |
|---|---|
| `ids: [Int]` | only these ids |
| `updated_after: "YYYY-MM-DD HH:MM:SS"` | only rows changed after this time (UTC): incremental sync |
| `include_inactive: true` | also disabled rows (`is_active: false`), so you can disable them on your side |
| `all_store_views: true` | ignore the `Store` header, rows of every store view |

Default: active rows assigned to the store view in the `Store` header (Tyres Vision = 27 rows on QA).

## Fields
- `id`: Store Locator id. Keep it: it is the id Magento stores on an order as the fitting centre.
- `type`: `outlet`, `mobile_van`, `delivery` or `pickup`. `service_type`: the text an order gets
  (`Install at Outlet`, `Mobile Van Service`, `Delivery - Without Fitment`).
- Mobile van: one row per emirate (`city`), with its own fee in `shipping_amount` (AED).
- `opening_hours`: 7 days Sunday → Saturday, each with slots `{from, to}` (`HH:MM`); no slots = closed.
- `skip_days` / `skip_hours`: booking lead time. `allow_checkout`: shown in the checkout installer picker.
- `image_url`: full URL, or null.

## Python example (full sync, then incremental)
```python
import requests

URL = "https://qa.tyrescart.ae/graphql"
HEADERS = {"Content-Type": "application/json", "Store": "tyresvision", "X-Klever-Api-Key": "<key>"}
AUTH = None  # QA basic auth: ("user", "pass")

QUERY = """query ($f: KleverFittingCentreFilterInput) {
  kleverFittingCentres(filter: $f) {
    id type service_type name name_ar address city region phone email latitude longitude
    image_url external_link is_active allow_checkout shipping_amount sort_order skip_days skip_hours
    opening_hours { day slots { from to } } updated_at
  } }"""

def fetch_centres(updated_after=None):
    f = {"include_inactive": True}
    if updated_after:
        f["updated_after"] = updated_after          # e.g. last max(updated_at) you stored
    r = requests.post(URL, json={"query": QUERY, "variables": {"f": f}},
                      headers=HEADERS, auth=AUTH, timeout=60)
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(data["errors"])
    return data["data"]["kleverFittingCentres"]

for c in fetch_centres():
    print(c["id"], c["type"], c["name"], c["is_active"])
    # upsert into your table by c["id"]; set inactive when c["is_active"] is False
```
Note: a row removed from the Tyres Vision store view no longer comes back with the default filter;
a full sync (no `updated_after`) once a day catches that.
