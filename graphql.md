# Tyres Vision – place an order in Magento with ONE GraphQL call (for the Python developer)

`placeTyresVisionOrder` creates the order in the **Tyres Vision** store with **your prices** (not Magento's),
your fee, the service type (outlet / mobile van / delivery), slot, vehicle, your order number and payment
status. The order appears in Magento admin **Sales > Orders** (number `TV-…`), with Service Type, installer
and Vehicle Information filled like a Tyrescart checkout order.
Module: `Klever_TyresvisionGraphql` (QA, 2026-12-12). Replaces the 7-call flow in `TYRESVISION_GRAPHQL_ORDER_API.md`.

| | |
|---|---|
| Endpoint (QA) | `https://qa.tyrescart.ae/graphql` (basic auth on QA) |
| Method | `POST`, JSON `{"query": "...", "variables": {...}}` |
| Headers | `Content-Type: application/json`, **`Store: tyresvision`**, **`X-Klever-Api-Key: <key>`** (same key as `kleverFittingCentres`) |

## Mutation
```graphql
mutation ($i: TyresVisionOrderInput!) {
  placeTyresVisionOrder(input: $i) {
    order_number external_order_number grand_total service_type already_existed
  }
}
```
```json
{"i": {
  "external_order_number": "TV100083",
  "customer": {
    "email": "customer@example.com", "firstname": "Deep", "lastname": "Patel",
    "telephone": "+971 500000000", "street": "Dubai Mall, Downtown", "city": "Dubai",
    "country_code": "AE", "company": null, "vat_id": null
  },
  "items": [{"sku": "TCKL-25627", "quantity": 4, "price": 395.85}],
  "fitting_centre_id": 279,
  "pickup_date": "2026-12-27",
  "pickup_time": "09:00 AM - 11:00 AM",
  "van_location": null, "van_latitude": null, "van_longitude": null,
  "vehicle": {"make": "Chery", "model": "Tiggo 4 Pro", "year": "2025", "plate": "11111", "vin": null},
  "shipping_amount": 25,
  "payment": {"method": "tabby", "status": "paid", "reference": "<gateway ref>"},
  "grand_total": 1608.40,
  "customer_comment": "text the customer typed",
  "send_email": false
}}
```
Answer:
```json
{"order_number": "TV-1212269389", "external_order_number": "TV100083", "grand_total": 1608.4,
 "service_type": "Install at Outlet", "already_existed": false}
```

## Rules
- **Prices are yours, VAT included**: `items[].price` is the unit price the customer paid; Magento uses it as is
  (no Magento price, no Magento discount). `shipping_amount` is your fitting / van / delivery fee, VAT included,
  with every extra fee (small-order fee, COD fee…) added in. Magento total = Σ price × qty + shipping_amount.
- **`grand_total`** (recommended): if Magento's total differs by more than 0.05 the order is **not** placed and the
  error says both totals (`Total mismatch: Magento 1608.40, Tyres Vision 1500.00…`).
- **`fitting_centre_id`**: an `id` from `kleverFittingCentres` (outlet, mobile van row of the emirate, or 4 =
  Delivery - Without Fitment). It decides the Service Type. `van_location` / lat / long are used for van rows only.
- **`pickup_date`**: `YYYY-MM-DD` or `MM/DD/YYYY`. `pickup_time`: the slot text.
- **Payment**: the order shows the normal Magento payment method, like a Tyrescart order. Magento only records
  it and never calls Tabby, Tamara or Stripe for these orders (even though the merchant accounts are shared).
  - `method`: `cod` → Cash On Delivery, `tabby` → Tabby - Pay in installments, `tamara` → Tamara - Pay in
    installments, `stripe` → Credit/Debit Card - Online Payment, `totalpay`, `applepay`. An exact Magento code
    (e.g. `tamara_pay_by_instalments_4`) is also accepted. Anything else is refused.
  - `status: "paid"` → order **Processing** with an invoice (Total Paid = Grand Total, Total Due 0).
    `status: "pending"` is only for `cod` → order **Pending**, no invoice.
  - Call this API only **after** the gateway confirms the payment (Tabby/Tamara authorised webhook, Stripe
    `payment_intent.succeeded`). Failed or cancelled payments: do not call it.
  - Capture and refunds stay on your side / the gateway dashboard. In Magento staff only do an offline credit
    memo or cancel, to keep records matching.
  - Send each payment once: one `reference` per order.
- **Retry-safe**: sending the same `external_order_number` again returns the order already placed
  (`already_existed: true`), never a second order. So it is safe to retry on a timeout.
- **Email**: Magento does not email the customer unless `send_email: true`.
- **Stock**: Magento's Tyres Vision stock is used. A SKU that is missing or out of stock is refused, e.g.
  `Could not find a product with SKU "TCKL-26102".` or `TCKL-24861: Not enough items for sale`.

Errors come back in `errors[0].message`; nothing is created when there is an error.

## Python example
```python
import requests

URL = "https://qa.tyrescart.ae/graphql"
HEADERS = {"Content-Type": "application/json", "Store": "tyresvision", "X-Klever-Api-Key": "<key>"}
AUTH = None  # QA basic auth: ("user", "pass")

MUTATION = """mutation ($i: TyresVisionOrderInput!) {
  placeTyresVisionOrder(input: $i) { order_number grand_total service_type already_existed } }"""

def push_order(order_input):
    r = requests.post(URL, json={"query": MUTATION, "variables": {"i": order_input}},
                      headers=HEADERS, auth=AUTH, timeout=120)
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(data["errors"][0]["message"])
    return data["data"]["placeTyresVisionOrder"]   # store order_number on your order
```

## In Magento admin
Only standard Magento order data is shown: the order is in **Sales > Orders** under Purchase Point / website
**Tyres Vision** (number `TV-…`), with Service Type, installer, slot, Vehicle Information and the customer comment in
their usual places, and the normal payment method (Tabby, Tamara, Card, Cash On Delivery…). Your order number is stored but not shown (it is what makes a retry return the
existing order).