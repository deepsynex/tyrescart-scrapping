# TyresVision → Tyrescart: what our GraphQL sends, and how

Every TyresVision order is also created on Tyrescart (Magento), in the **Tyres Vision** store, with **one**
GraphQL call: `placeTyresVisionOrder` (Kleverup's module `Klever_TyresvisionGraphql`, QA 2026-12-12). It replaced
the 7-call cart flow of `graphql.md`, which could not carry our prices, the fitting centre, slot or vehicle.

| | |
|---|---|
| Code | `app/services/tyrescart_orders.py` |
| Hook | `app/siteapp/checkout.py` → `_send_confirmation()` calls `tyrescart_orders.push_in_background(order_id)` |
| Endpoint | `TYRESCART_ORDER_GRAPHQL_URL` in `.env` (QA now: `https://qa.tyrescart.ae/graphql`) |
| Headers | `Content-Type: application/json`, **`Store: tyresvision`**, **`X-Klever-Api-Key`** (same key as the Installer Sync) |
| Needs | the Installer Sync: our fitting centres must carry Tyrescart's Store Locator id (`storelocator.tyrescart_id`) |

---

## 1. When an order is sent

| Order | Sent? |
|---|---|
| Cash on Delivery | yes, as soon as it is placed |
| Card / Tabby / Tamara | yes, once the payment went through |
| Payment failed or cancelled, or order cancelled | never |

- On a **background thread**: the customer never waits for Tyrescart.
- **Once**: the order is claimed (`tyrescart_status = 'sending'`) before the call. Tyrescart is also retry-safe:
  the same `external_order_number` returns the order already placed (`already_existed: true`), never a second one,
  so a timeout is retried automatically (after 2 s and 5 s).
- Settings, read from `.env` on every send (no restart):

```ini
TYRESCART_ORDER_SYNC=1                                    # 1 = on, 0 = off
TYRESCART_ORDER_GRAPHQL_URL=https://qa.tyrescart.ae/graphql
TYRESCART_ORDER_GRAPHQL_STORE=tyresvision                 # the Store header
# TYRESCART_ORDER_API_KEY=                                # X-Klever-Api-Key; default: INSTALLER_SYNC_API_KEY
```

---

## 2. The call

```graphql
mutation ($i: TyresVisionOrderInput!) {
  placeTyresVisionOrder(input: $i) { order_number external_order_number grand_total service_type already_existed }
}
```

Example (order **TV100085**, Install at Outlet, Cash on Delivery; email replaced):
```json
{"i": {
  "external_order_number": "TV100085",
  "customer": {"email": "customer@example.com", "firstname": "Deep", "lastname": "Patel", "telephone": "+971 569874123",
               "street": "Dubai Mall, Burj Khalifa - Downtown Dubai - Dubai", "city": "Abu Dhabi", "country_code": "AE",
               "company": null, "vat_id": null},
  "items": [{"sku": "TCKL-18431", "quantity": 4, "price": 122.0}],
  "fitting_centre_id": 19,
  "pickup_date": "2026-12-19", "pickup_time": "11:00 AM - 01:00 PM",
  "van_location": null, "van_latitude": null, "van_longitude": null,
  "vehicle": {"make": "Chery", "model": "Tiggo 4 Pro", "year": "2025", "plate": "11111", "vin": null},
  "shipping_amount": 0.0,
  "payment": {"method": "cod", "status": "pending", "reference": null},
  "grand_total": 488.0,
  "customer_comment": null,
  "send_email": false
}}
```
Answer: `{"order_number": "TV-1212263534", "external_order_number": "TV100085", "grand_total": 488,
"service_type": "Install at Outlet", "already_existed": false}`.

---

## 3. Which data goes where

| Our order | Field | Notes |
|---|---|---|
| order number | `external_order_number` | shown in Magento as "Tyres Vision Order #" |
| guest email, billing first / last name, phone, address, city | `customer.*` | `country_code` always `AE` |
| billing company / TRN (if given) | `customer.company` / `customer.vat_id` | |
| items: SKU, qty, **our** unit price (VAT incl.) | `items[]` | a discount (coupon / cart rule) is spread over the unit prices, rounded down to the cent |
| outlet / van chosen → `storelocator.tyrescart_id` | `fitting_centre_id` | decides Magento's Service Type; delivery orders use Tyrescart's "Delivery - Without Fitment" row (#4) |
| fitting date, time slot | `pickup_date` (YYYY-MM-DD), `pickup_time` | |
| van orders: the customer's location (address, lat, lng) | `van_location`, `van_latitude`, `van_longitude` | |
| vehicle make / model / year / plate | `vehicle` | |
| fitting / van / delivery fee + payment fee (+ leftover cents of a discount) | `shipping_amount` | |
| our payment method (`cod` / `stripe` / `tabby` / `tamara` / `totalpay`), paid / pending, gateway reference | `payment` | Magento books every order as Cash On Delivery and shows ours as "Tyres Vision Payment" |
| our total | `grand_total` | Magento refuses the order if Σ price × qty + shipping_amount differs by more than 0.05 |
| customer comment | `customer_comment` | |
| — | `send_email: false` | Magento does not email the customer |

Σ `price × quantity` + `shipping_amount` is always exactly our total (checked on outlet, van, delivery and
discounted orders).

---

## 4. What we store back

On our `orders` row: `tyrescart_status` (`sending` → `sent` / `failed`), `tyrescart_order_number` (e.g.
`TV-1212263534`), `tyrescart_error` (e.g. `Could not find a product with SKU "TCKL-26102".`), `tyrescart_synced_at`;
plus a history note (not shown to the customer), e.g. `Sent to Tyrescart: order TV-1212263534, Install at Outlet.`

Admin: **Sales › Orders › (order)** shows the Tyrescart order number (green), the reason it failed (red) or "Sending…".

Send again (a failed order, or a list):
```
venv\Scripts\python.exe app/services/tyrescart_orders.py TV100085 TV100086
venv\Scripts\python.exe app/services/tyrescart_orders.py --failed
```

Errors that stop an order (nothing is created on Tyrescart): a SKU missing or out of stock on Tyrescart's Tyres
Vision stock, a total mismatch, or a fitting centre not linked to Tyrescart (run the Installer Sync).

---

## 5. Checked on Tyrescart QA (12 Dec 2026)

| Our order | Type | Tyrescart | Service type | Total |
|---|---|---|---|---|
| TV100085 | Install at Outlet, Sand Dance Tyres - Ajman (#19) | TV-1212263534 | Install at Outlet | 488 = 488 ✔ |
| TV100085 again | (retry) | TV-1212263534, `already_existed: true` | — | no second order ✔ |
| TV100080 | Mobile Van (#3), fee 399 | TV-1212263248 | Mobile Van Service | 887 = 887 ✔ |
| TV100075 | Delivery (#4) | TV-1212269441 | Delivery - Without Fitment | 536 = 536 ✔ |

These three were sent with the old cart flow before too (TV-1212262887, TV-1112266645, TV-1112263995: no Service
Type, no centre, Magento's prices); those older Magento orders are still on QA.

To look at in Magento admin (not readable through GraphQL): the installer, slot and Vehicle Information sections,
the "Tyres Vision Order #" / "Tyres Vision Payment" columns (switch them on under **Columns**), and for the van
order the van location (its shipping address shows the van row's "Anywhere in UAE").
