# TyresVision GraphQL API

Read-only. Products with prices, stock and links, and which tyre size fits a car. Query and field names follow the
Tyrescart (Magento) API. Code: `app/services/graphql_api.py`, `app/siteapp/graphql_routes.py`.

## 1. Access

| | |
|---|---|
| Live endpoint | `https://www.tyresvision.com/graphql` |
| QA endpoint | `https://qa.tyresvision.com/graphql` |
| Method | `POST` with JSON `{"query": "...", "variables": {...}}` |
| Login | HTTP Basic (username + password), **or** the `X-Klever-Api-Key: <key>` header. One is enough; sending both is fine |
| Same login for | products and vehicle fitment |
| QA only | the whole QA site is behind its own site login (HTTP Basic). Send that login as Basic auth **and** our key as `X-Klever-Api-Key` |
| IP whitelist | none in the application |
| Rate limit | none enforced; please stay under 60 requests a minute and keep the 5-minute cache |

Use the address with `www.`: without it the site redirects and most clients then lose the POST.
Wrong login: HTTP 401. Query errors: HTTP 200 with an `errors` list, as in Magento.

## 2. Products

```graphql
{
  products(search: "245/40 R18",
           filter: { width: { eq: "245" }, height: { eq: "40" }, rim: { eq: "18" }, tyres_category: { eq: "Premium" } },
           sort: { price: ASC }, pageSize: 100) {
    total_count
    page_info { current_page page_size total_pages }
    items {
      sku name url_key url stock_status brand tyre_size tyres_category year offer
      price_range { minimum_price {
        regular_price { value } final_price { value currency } discount { percent_off } } }
    }
  }
}
```

- `search` or `filter` is required. `pageSize`: 20 by default, 200 at most.
- **search**: a tyre size in the text is matched exactly, rim included (`245/40 R18`, `245/40R18`, `245/40ZR18`,
  `245-40-18`, `195 R14C`). Every other word must be in the product name.
- **Filters** (each takes `eq` or `in`): `width`, `height`, `rim`, `brand`, `tyres_category`, `year`, `sku`, `url_key`.
  `price` takes `from` / `to`.
- `brand` is the brand **name** (`"Michelin"`), not an option ID. `tyres_category`: `Budget`, `Quality`, `Premium`.
- **Sort**: `price` or `name`, `ASC` / `DESC`. Without it: cheapest first.
- Names contain the size as `245/40 R18`. Van sizes end in C (`235/65 R16C`), some have no height (`195 R14C`),
  off-road sizes look like `31X/10.5 R15`.
- Only tyres shown on the site are returned.

New compared with Tyrescart: `rim` and `price` filters, price sort, `url`, `brand`, `tyre_size`, `tyres_category`, `year`, `offer`.

## 3. Prices

AED, per tyre, fully fitted: VAT and fitting included. `final_price` is the price on the product page.
`offer` names a promotion such as "Buy 3 Get 1 Free"; it is **not** taken off `final_price`.

## 4. Vehicle fitment

```graphql
{ kleverVehicleMakes { data { name slug } } }
{ kleverVehicleModels(make: "toyota") { data { name slug } } }
{ kleverVehicleYears(make: "toyota", model: "camry") { data { name slug } } }
{ kleverVehicleModifications(make: "toyota", model: "camry", year: 2022) {
    data { name trim is_stock front_wheel { tire_full } rear_wheel { tire_full } } } }
```

- `year` is a number. One row for each wheel size of each engine variant, so a variant appears more than once.
- `is_stock: true` = factory size; those come first.
- `rear_wheel.tire_full` is empty when the rear is the same as the front.
- `tire_full` is like `205/65R16 95H` (no space before R); `products(search:)` accepts `205/65R16`.
- An unknown car gives an empty list. If the vehicle data source is down you get an error, not an empty list.
- The first request for a car can take about 2 seconds, then it is cached for a day.

## 5. Product links

`https://www.tyresvision.com/tyres/<url_key>`, or use the `url` field. It always points to the live site, also on QA.

## 6. Test examples

- Sizes: `245/40 R18`, `205/65 R16`, `225/45 R17`, `265/70 R16`, `195 R14C`
- Cars: `toyota` / `camry` / 2022 (205/65R16, 215/55R17, 235/45R18), `bmw` / `3-series` / 2021 (has different front and rear sizes),
  `nissan` / `patrol` / 2023

## Setup on a server (TyresVision team)

1. `venv/bin/pip install "graphql-core>=3.2.6,<3.3"`
2. In `.env`, then restart the app. Use different values on QA and live:
   ```
   GRAPHQL_API_USER=
   GRAPHQL_API_PASSWORD=
   GRAPHQL_API_KEY=
   ```
   With none of them set the API answers 503 (off).
