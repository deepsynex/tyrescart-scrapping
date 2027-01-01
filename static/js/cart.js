/* TyresVision cart — an Alpine.js store (Alpine is loaded by templates/Client/layout.html).
 *
 * Markup: templates/Client/components/cart_drawer.html (drawer), the header cart button,
 * product cards, the product page and the quick-view modal all talk to `$store.cart`.
 * Outside Alpine (e.g. client.js) use `Alpine.store('cart')` or the `window.TVCart` alias.
 *
 * Items are kept in localStorage so the cart survives page loads and stays in sync across tabs.
 * Place order: `checkout()` posts to /api/checkout/place-order (app/siteapp/checkout.py), which prices
 * everything again on the server, and goes to the order's success page. For an online gateway (Tamara, Tabby,
 * Stripe, TotalPay) the answer carries `redirect` (the gateway's checkout): the cart is kept until the customer is
 * back on the payment success page (PAYING_KEY); a cancelled / failed payment lands on
 * /checkout/payment/cancelled|failed/<number>, whose "Back to Checkout" (/#checkout) reopens the cart at the
 * Contact step. Under the chosen method: Tabby's card widget or text (Description type) and Tamara's cart widget
 * (Tamara Widgets), see payWidget().
 */
(function () {
  'use strict';

  var STORAGE_KEY = 'tv_cart';
  var FITTING_KEY = 'tv_cart_fitting';
  var CONTACT_KEY = 'tv_cart_contact';
  var PAYING_KEY = 'tv_cart_paying';   // order number being paid online: empty the cart once it is paid
  var MAX_QTY = 20;
  var STEPS = ['Cart', 'Fitting', 'Contact', 'Confirm'];
  // Checked when leaving the Contact step (vehicle details are optional, as on the checkout).
  var CONTACT_FIELDS = ['email', 'firstName', 'lastName', 'phone', 'city', 'companyName', 'trn', 'address', 'payment'];
  var CITIES = ['Abu Dhabi', 'Dubai', 'Sharjah', 'Ajman', 'Umm Al Quwain', 'Ras Al Khaimah', 'Fujairah', 'Al Ain'];
  var BOOL_FIELDS = ['company', 'terms'];

  // ---- Tabby / Tamara widgets under the payment method (scripts loaded once, on first use) ----
  var scripts = {};
  function loadScript(src, before) {
    if (!scripts[src]) {
      scripts[src] = new Promise(function (resolve, reject) {
        if (before) before();
        var el = document.createElement('script');
        el.src = src; el.async = true; el.onload = resolve; el.onerror = reject;
        document.head.appendChild(el);
      });
    }
    return scripts[src];
  }
  var tabbyCards = 0;
  function tabbyCard(el, m, total) {
    loadScript('https://checkout.tabby.ai/tabby-card.js').then(function () {
      if (!window.TabbyCard || !el.isConnected) return;
      // A new element each time: Tabby draws nothing when it is started again in one it already used
      // (the box went blank after a quantity change).
      var box = document.createElement('div');
      box.id = 'tvTabbyCard' + (++tabbyCards);
      el.innerHTML = '';
      el.appendChild(box);
      new window.TabbyCard({ selector: '#' + box.id, currency: 'AED', lang: 'en', price: total.toFixed(2),
                             size: 'wide', theme: m.theme || 'black', header: false,
                             publicKey: m.public_key || '', merchantCode: m.merchant_code || '' });
    }).catch(function () { el.textContent = m.note || ''; });
  }
  function tamaraWidget(el, m, total) {
    var w = m.widget;
    loadScript(w.script, function () {
      window.tamaraWidgetConfig = { lang: 'en', country: 'AE', publicKey: w.public_key };
    }).then(function () {
      var tw = el.querySelector('tamara-widget');
      if (!tw) {
        tw = document.createElement('tamara-widget');
        tw.setAttribute('type', 'tamara-summary');
        tw.setAttribute('inline-type', '2');
        el.innerHTML = '';
        el.appendChild(tw);
      }
      tw.setAttribute('amount', total.toFixed(2));
      if (window.TamaraWidgetV2 && window.TamaraWidgetV2.refresh) window.TamaraWidgetV2.refresh();
    }).catch(function () { el.textContent = m.note || ''; });
  }

  function emptyContact() {
    return { email: '', firstName: '', lastName: '', phone: '', city: '', company: false, companyName: '', trn: '',
             make: '', makeSlug: '', model: '', modelSlug: '', year: '', plate: '', address: '',
             pickupLat: '', pickupLng: '',   // the van's pickup point from the map (tvPickup)
             payment: 'cod', notes: '', terms: false, date: '', slot: '' };
  }

  function loadContact() {
    var c = emptyContact();
    try {
      var saved = JSON.parse(localStorage.getItem(CONTACT_KEY) || 'null');
      if (saved && typeof saved === 'object') {
        Object.keys(c).forEach(function (k) {
          if (saved[k] == null) return;
          c[k] = BOOL_FIELDS.indexOf(k) !== -1 ? !!saved[k] : String(saved[k]);
        });
        // Details saved before first/last name were separate fields.
        if (saved.name && !c.firstName && !c.lastName) {
          var parts = String(saved.name).trim().split(/\s+/);
          c.firstName = parts.shift() || '';
          c.lastName = parts.join(' ');
        }
      }
    } catch (e) { /* private mode */ }
    return c;
  }

  function load() {
    try {
      var raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
      return Array.isArray(raw) ? raw.filter(function (i) { return i && i.key && i.qty > 0; }) : [];
    } catch (e) {
      return [];
    }
  }

  function loadFitting() {
    try {
      var f = JSON.parse(localStorage.getItem(FITTING_KEY) || 'null');
      return f && f.mode ? f : null;
    } catch (e) {
      return null;
    }
  }

  function clampQty(q) {
    q = parseInt(q, 10);
    if (!isFinite(q) || q < 1) return 1;
    return Math.min(q, MAX_QTY);
  }

  function toPrice(v) {
    var n = typeof v === 'number' ? v : parseFloat(String(v || '').replace(/[^0-9.]/g, ''));
    return isFinite(n) ? n : 0;
  }

  document.addEventListener('alpine:init', function () {
    Alpine.store('cart', {
      items: [],
      isOpen: false,
      /* The drawer's contents (components/cart_drawer.html) are only built on first open: keeps ~500
         hidden elements out of every page's initial DOM. Stays true afterwards so closing animates. */
      rendered: false,
      opening: false,
      /* On the full checkout page (/checkout, templates/Client/checkout.html) the steps are part of the page:
         there is no drawer to open (show() / hide() do nothing). That page is fixed to the screen by its own
         CSS and only its step panel scrolls, so the drawer's scroll lock is never used there. */
      pageMode: false,
      /* Klever Settings > Checkout Config is "Checkout Page": the drawer only reviews the cart, then /checkout. */
      usePage: false,
      notice: '',
      lastAddedKey: '',
      /* Chosen fitting option: {mode: 'outlet'|'van'|'shipping', id, name, address, city}. */
      fitting: null,
      /* Steps: 1 Cart, 2 Fitting, 3 Contact & vehicle, 4 Confirm. */
      steps: STEPS,
      step: 1,
      stepError: '',
      /* Checkout page: everything is on one screen (it always sits at step 4), so a problem is marked by the
         step whose fields need fixing (2 Fitting, 3 Contact) instead of by moving to that step. */
      errorStep: 0,
      showErrors: false,
      /* Customer and vehicle details plus the preferred fitting date / time slot. */
      contact: emptyContact(),
      /* Signed-in storefront customer (siteapp/account.py), or null for a guest. */
      customer: null,
      /* true once the account is known: from the page (window.TV_ACCOUNT) at once, else after /api/account/me. */
      accountLoaded: false,
      accountCsrf: '',
      googleEnabled: false,
      accountError: '',
      /* Place order in progress, and the key that stops a double click / retry from ordering twice. */
      placing: false,
      orderKey: '',
      orderKeyFor: '',

      init: function () {
        this.pageMode = !!window.TV_CHECKOUT_PAGE;
        this.usePage = this.pageMode || window.TV_CHECKOUT_TYPE === 'page';
        if (this.pageMode) this.step = this.firstStep();
        this.items = load();
        this.fitting = loadFitting();
        this.contact = loadContact();
        var self = this;
        // Back from Tamara: on the payment success page the order is paid, so the cart can go; on the
        // cancelled / failed page it stays for the next try.
        try {
          var paying = localStorage.getItem(PAYING_KEY);
          var path = location.pathname;
          if (paying && (path === '/checkout/payment/success/' + paying || path === '/checkout/success/' + paying)) {
            localStorage.removeItem(PAYING_KEY);
            this.items = [];
            this.save();
            this.contact.notes = ''; this.contact.terms = false; this.contact.date = ''; this.contact.slot = '';
          } else if (paying && /^\/checkout\/payment\/(cancelled|failed)\//.test(path)) {
            localStorage.removeItem(PAYING_KEY);
          }
        } catch (e) { /* private mode */ }
        // Keep the customer's details across page loads, like the cart itself.
        Alpine.effect(function () {
          var json = JSON.stringify(self.contact);
          try { localStorage.setItem(CONTACT_KEY, json); } catch (e) { /* private mode */ }
        });
        this.loadAccount();
        // Payment methods depend on the total, the fitting option, the city and the SKUs (COD rules) and on
        // the email / mobile (Tabby's pre-check): reload them on the Contact step whenever one of those
        // changes, after a short pause so typing does not send a request per key.
        var payKey = '', payTimer = null;
        Alpine.effect(function () {
          var c = self.contact;
          var key = (self.step === 3 || self.pageMode) ? [self.total.toFixed(2), self.fitting && self.fitting.mode, c.city, c.email,
                                       c.phone, self.items.map(function (i) { return i.sku; }).join(',')].join('|') : '';
          clearTimeout(payTimer);
          if (key && key !== payKey) {
            var first = !payKey;
            payKey = key;
            payTimer = setTimeout(function () { self.loadPaymentMethods(); }, first ? 0 : 600);
          }
          if (!key) payKey = '';
        });
        // Back from Sign in with Google (or a link to the checkout): open the cart at the Contact step.
        var params = new URLSearchParams(location.search);
        if (params.get('account_error')) this.accountError = params.get('account_error');
        if (location.hash === '#checkout' || params.get('account_error')) {
          if (this.usePage && !this.pageMode && this.items.length) {   // the checkout runs on its own page
            location.replace('/checkout' + location.search + '#checkout');
            return;
          }
          params.delete('account_error');
          var qs = params.toString();
          history.replaceState(null, '', location.pathname + (qs ? '?' + qs : ''));
          if (this.items.length) {
            // The checkout page already shows every field; the drawer opens at the Contact step.
            if (!self.pageMode) setTimeout(function () { self.show(); self.goStep(3); }, 50);
          }
        }
        var self = this;
        // Back from a payment page with the browser's Back button: the page comes back from the back/forward
        // cache exactly as it was left, still "Placing order…". Unlock it; that unpaid order stays pending and the
        // next Place order makes a new one (new key).
        window.addEventListener('pageshow', function (e) {
          if (!e.persisted) return;
          self.placing = false;
          self.orderKey = '';
          self.items = load();
          self.contact = loadContact();
        });
        // Another tab changed the cart.
        window.addEventListener('storage', function (e) {
          if (e.key === STORAGE_KEY) self.items = load();
        });
      },

      // ---- derived values ----
      get count() {
        return this.items.reduce(function (n, i) { return n + i.qty; }, 0);
      },
      /* Before promotions. */
      get subtotal() {
        return this.items.reduce(function (sum, i) { return sum + i.price * i.qty; }, 0);
      },
      get savings() {
        var self = this;
        return this.items.reduce(function (sum, i) { return sum + self.lineSaving(i); }, 0);
      },
      /* The tyres after offers: prices already include 5% VAT. */
      get total() {
        return this.subtotal - this.savings;
      },
      /* Payment fee of the chosen method (Cash on Delivery charges), once the Contact step is reached. */
      get fee() {
        var m = this.step >= 3 ? this.paymentMethod : null;
        return m && m.fee ? Number(m.fee) : 0;
      },
      get feeLabel() {
        return (this.paymentMethod && this.paymentMethod.fee_label) || 'COD fee';
      },
      /* Price of the chosen outlet / mobile van (storelocator shipping_amount, VAT-inclusive; Free Shipping = 0).
         The server charges the same amount, looked up again from the database. */
      get shippingFee() {
        var f = this.step >= 2 ? this.fitting : null;   // not on the Cart step: only once a fitting option is being chosen
        return f && f.mode !== 'shipping' && Number(f.fee) > 0 ? Math.round(Number(f.fee) * 100) / 100 : 0;
      },
      /* Text under "Shipping Fee" in the order summary: the chosen option. */
      get shippingFeeLabel() {
        var f = this.step >= 2 ? this.fitting : null;
        if (!f) return '';
        return f.mode === 'van' ? 'Mobile Van Service' : f.mode === 'outlet' ? 'Install at Outlet' : 'Free Shipping - Without Fitting';
      },
      /* The VAT row of the summary: the Shipping Fee is shown with its VAT included, so its VAT is left out
         here and Subtotal (excl. tax) + Shipping Fee + payment fee (excl. tax) + VAT = Grand Total exactly. */
      get vatShown() {
        return Math.round((this.tax - (this.shippingFee - this.shippingExTax)) * 100) / 100;
      },
      get shippingExTax() {
        return Math.round(this.shippingFee / 1.05 * 100) / 100;
      },
      /* Grand total: tyres + outlet / van price + payment fee. */
      get grandTotal() {
        return Math.round((this.total + this.shippingFee + this.fee) * 100) / 100;
      },
      /* Tax = the 5% VAT already inside the Grand Total (Grand Total - Grand Total / 1.05). */
      get tax() {
        return Math.round((this.grandTotal - Math.round(this.grandTotal / 1.05 * 100) / 100) * 100) / 100;
      },
      /* The payment fee without its VAT (the fee itself is VAT-inclusive). */
      get feeExTax() {
        return Math.round(this.fee / 1.05 * 100) / 100;
      },
      /* Subtotal (excl. tax) = the tyres without VAT, so Subtotal + delivery + fee (excl. tax) + Tax = Grand Total exactly. */
      get subtotalExTax() {
        return Math.round((this.grandTotal - this.tax - this.feeExTax - this.shippingExTax) * 100) / 100;
      },

      // ---- promotions ----
      /* Price for `qty` of a product with this offer. Uses client.js calculateSetPrice() — the same
         rule the product cards and quick view use for their "Set of 4" prices (Buy 3 Get 1 Free:
         every 4th tyre free; Buy 2 Get 2 Free: 2 of every 4 free) — so the cart always matches. */
      linePrice: function (item, qty) {
        var q = qty == null ? item.qty : qty;
        if (item.offer && typeof window.calculateSetPrice === 'function') {
          var v = parseFloat(window.calculateSetPrice(item.price, q, item.offer));
          if (isFinite(v)) return v;
        }
        return item.price * q;
      },
      /* Names of the offers that currently give a discount, e.g. "Buy 3 Get 1 Free". */
      get discountLabels() {
        var self = this, seen = [];
        this.items.forEach(function (i) {
          if (self.lineSaving(i) > 0) {
            var label = String(i.offer || '').toLowerCase().replace(/\b\w/g, function (c) { return c.toUpperCase(); });
            if (label && seen.indexOf(label) === -1) seen.push(label);
          }
        });
        return seen.join(', ');
      },
      lineSaving: function (item) {
        return Math.max(0, Math.round((item.price * item.qty - this.linePrice(item)) * 100) / 100);
      },
      freeQty: function (item) {
        return item.price > 0 ? Math.round(this.lineSaving(item) / item.price) : 0;
      },
      /* Short status line under an item that has an offer. */
      offerHint: function (item) {
        if (!item.offer) return '';
        var free = this.freeQty(item);
        var isQtyDeal = /BUY\s*\d+\s*GET\s*\d+/i.test(item.offer);
        if (isQtyDeal) {
          if (free > 0) return free + (free === 1 ? ' tyre free' : ' tyres free') + ' with this offer';
          var need = 4 - (item.qty % 4);
          return 'Add ' + need + ' more to get the offer';
        }
        // Perks such as Free Wheel Alignment come with a set of 4.
        return item.qty >= 4 ? 'Included with this set' : 'Add ' + (4 - item.qty) + ' more to get it';
      },
      offerMet: function (item) {
        if (!item.offer) return false;
        return /BUY\s*\d+\s*GET\s*\d+/i.test(item.offer) ? this.freeQty(item) > 0 : item.qty >= 4;
      },
      fmt: function (n) {
        return Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      },
      tyreLabel: function (n) {
        return n + (n === 1 ? ' tyre' : ' tyres');
      },

      // ---- mutations ----
      save: function () {
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(this.items)); } catch (e) { /* private mode */ }
      },

      /* item: {sku, slug, name, brand, size, year, image, price, offer}; qty defaults to 1.
         offer is the product's promotion banner text, e.g. "BUY 3 GET 1 FREE". */
      add: function (item, qty) {
        if (!item) return;
        var key = String(item.sku || item.slug || item.name || '').trim();
        if (!key) return;
        var amount = clampQty(qty || 1);
        var existing = this.items.find(function (i) { return i.key === key; });
        if (existing) {
          existing.qty = clampQty(existing.qty + amount);
          if (item.offer !== undefined) existing.offer = String(item.offer || '').trim();
          if (item.price !== undefined && toPrice(item.price) > 0) existing.price = toPrice(item.price);
        } else {
          this.items.push({
            key: key,
            sku: item.sku || '',
            slug: item.slug || '',
            name: item.name || 'Tyre',
            brand: item.brand || '',
            size: item.size || '',
            year: item.year || '',
            image: item.image || '/static/assets/images/no-image-available.svg',
            price: toPrice(item.price),
            offer: String(item.offer || '').trim(),
            qty: amount
          });
        }
        this.lastAddedKey = key;
        this.save();
        this.step = this.firstStep();  // show the cart with the tyre just added
        this.stepError = '';
        this.show();
      },

      /* Front / rear bundle card (product list): its Add to Cart button carries both tyres in data-pair
         (JSON list, each with its qty, 2 + 2 = the set of 4). */
      addPair: function (el) {
        var items = [];
        try { items = JSON.parse((el && el.dataset.pair) || '[]'); } catch (e) { items = []; }
        var self = this;
        items.forEach(function (it) { if (it) self.add(it, it.qty || 2); });
      },

      /* Product cards carry their product data as data-* attributes on .tv-product-card. */
      addFromCard: function (el, qty) {
        var card = el && el.closest('.tv-product-card');
        if (!card) return;
        var d = card.dataset;
        // The product list card has a quantity select (1-8); other cards add a set of 4.
        var qtySel = card.querySelector('.tv-card-qty');
        if (!qty && qtySel) qty = parseInt(qtySel.value, 10) || 4;
        var banner = card.querySelector('.tv-card-top-banner, .tv-offer-ribbon-text');
        this.add({
          offer: d.offer || (banner ? banner.textContent.trim() : ''),
          sku: d.sku,
          slug: d.slug,
          name: d.fullTitle || [d.brandName, d.pattern].filter(Boolean).join(' '),
          brand: d.brandName,
          size: d.fullSpec || d.size,
          year: d.year,
          image: d.image,
          price: d.price
        }, qty || 4);
      },

      setQty: function (key, qty) {
        var item = this.items.find(function (i) { return i.key === key; });
        if (!item) return;
        item.qty = clampQty(qty);
        this.save();
      },
      stepQty: function (key, delta) {
        var item = this.items.find(function (i) { return i.key === key; });
        if (item) this.setQty(key, item.qty + delta);
      },
      remove: function (key) {
        this.items = this.items.filter(function (i) { return i.key !== key; });
        this.save();
        if (!this.items.length) this.step = this.firstStep();
      },
      clear: function () {
        this.items = [];
        this.save();
        this.step = this.firstStep();
      },
      setFitting: function (f) {
        this.fitting = f || null;
        try {
          if (f) localStorage.setItem(FITTING_KEY, JSON.stringify(f));
          else localStorage.removeItem(FITTING_KEY);
        } catch (e) { /* private mode */ }
      },

      // ---- drawer ----
      /* Scroll lock: the shared client.js manager (locks <html>, pads <body> by the scrollbar width
         so nothing shifts, restores the scroll position). Never overflow:hidden on <body>: that
         breaks the sticky header. */
      show: function () {
        this.notice = '';
        // The checkout page has no drawer and never scrolls: its steps are already on screen.
        if (this.pageMode) return;
        if (this.rendered) {
          this.isOpen = true;
        } else {
          // First open: let the browser draw the new contents first, then slide, so the motion does not stutter.
          var self = this;
          this.rendered = true;
          this.opening = true;
          requestAnimationFrame(function () {
            requestAnimationFrame(function () {
              if (self.opening) self.isOpen = true;
              self.opening = false;
            });
          });
        }
        if (typeof window.lockMainPageScroll === 'function') window.lockMainPageScroll('cart-drawer');
      },
      hide: function () {
        this.opening = false;
        this.isOpen = false;
        if (this.pageMode) return;
        if (typeof window.unlockMainPageScroll === 'function') window.unlockMainPageScroll('cart-drawer');
      },
      toggle: function () {
        this.isOpen ? this.hide() : this.show();
      },

      // ---- steps ----
      cities: CITIES,
      /* Enabled methods from Klever Settings > Payment Gateways, for this order total. */
      paymentMethods: [],
      paymentsLoaded: false,
      loadPaymentMethods: function () {
        var self = this;
        var c = this.contact;
        var q = new URLSearchParams({ total: this.total.toFixed(2), fitting: (this.fitting && this.fitting.mode) || '',
                                      city: c.city || '', email: c.email || '', phone: c.phone || '',
                                      skus: this.items.map(function (i) { return i.sku || ''; }).filter(Boolean).join(',') });
        return fetch('/api/checkout/payment-methods?' + q.toString(), { headers: { Accept: 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) { self.paymentMethods = (d && d.methods) || []; })
          .catch(function () { self.paymentMethods = []; })
          .finally(function () {
            self.paymentsLoaded = true;
            var ids = self.paymentMethods.map(function (m) { return m.id; });
            if (ids.indexOf(self.contact.payment) === -1) self.contact.payment = ids[0] || '';
          });
      },
      get paymentMethod() {
        var c = this.contact;
        return this.paymentMethods.find(function (x) { return x.id === c.payment; }) || null;
      },
      /* Fills the box under the chosen Tabby / Tamara method (x-effect in cart_drawer.html). */
      payWidget: function (el, m) {
        if (!m) return;
        if (m.id === 'tabby' && m.description === 'promocard') tabbyCard(el, m, this.total);
        else if (m.id === 'tamara' && m.widget) tamaraWidget(el, m, this.total);
      },
      get paymentLabel() {
        return this.paymentMethod ? this.paymentMethod.label : '';
      },
      /* The "Shipping Method" box on the Contact step: what was chosen on the Fitting step. */
      get shippingTitle() {
        var f = this.fitting;
        if (!f) return '';
        if (f.mode === 'shipping') return 'Delivery - Without Fitment';
        return (f.mode === 'van' ? 'Mobile Van Service' : 'Install at Outlet') + (f.name ? ' - ' + f.name : '');
      },
      get fullName() {
        return [this.contact.firstName, this.contact.lastName].map(function (x) { return x.trim(); }).filter(Boolean).join(' ');
      },
      /* Mobile van and shipping need the customer's address; outlet and van book a date and time slot
         (Shipping books none). */
      get needsAddress() { return !!this.fitting && this.fitting.mode !== 'outlet'; },
      get needsSchedule() { return !!this.fitting && this.fitting.mode !== 'shipping'; },

      /* Checkout page "Full Name": first word = first name, the rest = last name (the order needs both). */
      setFullName: function (full) {
        var parts = String(full || '').trim().split(/\s+/).filter(Boolean);
        this.contact.firstName = parts[0] || '';
        this.contact.lastName = parts.slice(1).join(' ');
      },
      isPhone: function (v) {
        return /^(?:971|0)?5\d{8}$/.test(String(v || '').replace(/\D/g, ''));
      },
      isEmail: function (v) {
        return /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(String(v || '').trim());
      },
      fmtDate: function (iso) {
        if (!iso) return '';
        var d = new Date(iso + 'T00:00:00');
        return isNaN(d) ? iso : d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
      },

      /* What's wrong with one Contact & vehicle field ('' when fine). */
      fieldProblem: function (field) {
        var c = this.contact;
        switch (field) {
          case 'email':
            if (!c.email.trim()) return 'Enter your email address.';
            return this.isEmail(c.email) ? '' : 'Enter a valid email address, e.g. name@example.com.';
          case 'firstName': return c.firstName.trim() ? '' : 'Enter your first name.';
          case 'lastName': return c.lastName.trim() ? '' : 'Enter your last name.';
          case 'phone': return this.isPhone(c.phone) ? '' : 'Enter a UAE mobile number, e.g. 5XXXXXXXX.';
          case 'city': return CITIES.indexOf(c.city) !== -1 ? '' : 'Select your city.';
          case 'companyName': return c.company && !c.companyName.trim() ? 'Enter the company name.' : '';
          case 'trn':
            var trn = String(c.trn || '').replace(/\D/g, '');
            return c.company && c.trn.trim() && trn.length !== 15 ? 'A TRN has 15 digits.' : '';
          case 'payment':
            if (!this.paymentsLoaded) return '';
            if (!this.paymentMethods.length) return 'No payment method is available for this order. Please contact us on WhatsApp.';
            return this.paymentMethod ? '' : 'Choose a payment method.';
          case 'address':
            if (!this.needsAddress || c.address.trim().length >= 5) return '';
            return this.fitting.mode === 'van' ? 'Enter the address where the van should come.' : 'Enter your delivery address.';
        }
        return '';
      },
      /* Shown under a field only after the customer tried to continue. */
      fieldError: function (field) {
        return this.showErrors ? this.fieldProblem(field) : '';
      },
      /* Why step n can't be left yet ('' when it's complete). */
      stepProblem: function (n) {
        var self = this;
        if (n === 1) return this.items.length ? '' : 'Your cart is empty.';
        if (n === 2) {
          var f = this.fitting;
          if (!f) return 'Select a service location.';
          if (f.mode === 'shipping') return '';  // delivered to the door, no slot to book
          if (!f.id) return f.mode === 'van' ? 'Choose a mobile van.' : 'Choose a fitting outlet.';
          if (f.mode === 'van' && (this.contact.address || '').trim().length < 5) return 'Enter the pickup location for the mobile van.';
          if (!this.contact.date) return 'Choose a fitting date.';   // only dates the installer offers are listed
          if (!this.contact.slot) return 'Choose a time slot.';
          return '';
        }
        if (n === 3) {
          var bad = CONTACT_FIELDS.some(function (field) { return self.fieldProblem(field); });
          return bad ? 'Check the details marked in red.' : '';
        }
        return '';
      },
      /* The drawer starts at the Cart. The checkout page shows Fitting, Contact and the order summary side
         by side, so it is always at step 4 (Confirm): Place order checks every step at once. */
      firstStep: function () {
        return this.pageMode ? 4 : 1;
      },
      /* Go to step n; stops at the first earlier step that isn't complete and says why. */
      goStep: function (n) {
        n = Math.max(this.firstStep(), Math.min(STEPS.length, n));
        for (var s = 1; s < n; s++) {
          var problem = this.stepProblem(s);
          if (problem) {
            this.step = Math.max(s, this.firstStep());
            this.stepError = problem;
            this.errorStep = s;
            if (s === 3) this.showErrors = true;
            return false;
          }
        }
        this.step = n;
        this.stepError = '';
        this.errorStep = 0;
        this.notice = '';
        return true;
      },
      next: function () {
        if (this.usePage && !this.pageMode && this.step === 1) {   // drawer -> the full checkout page
          var problem = this.stepProblem(1);
          if (problem) { this.stepError = problem; return false; }
          location.href = '/checkout';
          return true;
        }
        return this.goStep(this.step + 1);
      },
      back: function () {
        this.stepError = '';
        this.notice = '';
        this.step = Math.max(this.firstStep(), this.step - 1);
      },

      // ---- customer account ----
      loadAccount: function () {
        var self = this;
        // The page already has the account (layout.html window.TV_ACCOUNT): use it, no request.
        var d0 = window.TV_ACCOUNT;
        if (d0 && !this.accountLoaded) {
          this.accountCsrf = d0.csrf || '';
          this.googleEnabled = !!d0.google;
          this.setCustomer(d0.customer);
          this.accountLoaded = true;
          return Promise.resolve();
        }
        return fetch('/api/account/me', { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.accountCsrf = d.csrf || '';
            self.googleEnabled = !!d.google;
            self.setCustomer(d.customer);
            self.accountLoaded = true;
          })
          .catch(function () { self.accountLoaded = true; /* the cart still works as a guest */ });
      },
      /* Signed in: remember the customer and fill any empty checkout fields from the account. */
      setCustomer: function (c) {
        this.customer = c || null;
        if (!c) return;
        var k = this.contact;
        if (!k.email.trim()) k.email = c.email || '';
        if (!k.firstName.trim()) k.firstName = c.first_name || '';
        if (!k.lastName.trim()) k.lastName = c.last_name || '';
        if (!k.phone.trim() && c.phone) k.phone = c.phone;
        if (!k.city && c.city) k.city = c.city;
      },
      accountPost: function (url, body) {
        var self = this;
        return fetch(url, {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': this.accountCsrf },
          body: JSON.stringify(body || {})
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d.csrf) self.accountCsrf = d.csrf;
          return d;
        });
      },
      signOut: function () {
        var self = this;
        return this.accountPost('/api/account/logout').then(function (d) {
          if (d.success) self.customer = null;
        });
      },
      get googleUrl() {
        return '/account/google?next=' + encodeURIComponent(location.pathname + location.search);
      },

      checkout: function () {
        var self = this;
        if (!this.items.length || this.placing) return;
        if (!this.goStep(4)) {  // every earlier step still complete
          if (this.pageMode) this.showProblem();
          return;
        }
        if (!this.contact.terms) {
          this.stepError = 'Please read and agree to the T&Cs to place your order.';
          return;
        }
        var c = this.contact;
        var body = {
          items: this.items.map(function (i) { return { sku: i.sku || i.key, qty: i.qty, price: i.price, offer: i.offer || '' }; }),
          fitting: this.fitting,
          contact: c,
          terms: !!c.terms
        };
        // Same order details as the last try -> same key, so the server never makes the order twice.
        var sig = JSON.stringify(body);
        if (!this.orderKey || this.orderKeyFor !== sig) {
          this.orderKey = 'ck' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
          this.orderKeyFor = sig;
        }
        body.request_key = this.orderKey;
        this.placing = true;
        this.stepError = '';
        this.notice = '';
        fetch('/api/checkout/place-order', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': this.accountCsrf },
          body: JSON.stringify(body)
        }).then(function (r) {
          return r.json().catch(function () { return {}; });
        }).then(function (d) {
          if (d.success && d.order && d.redirect) {
            // Pay on Tamara. A new key for the next try: this order is cancelled if the customer comes back.
            try { localStorage.setItem(PAYING_KEY, d.order.number); } catch (e) { /* private mode */ }
            self.orderKey = '';
            window.location.href = d.redirect;
            return;
          }
          if (d.success && d.order) {
            self.items = [];
            self.save();
            c.notes = ''; c.terms = false; c.date = ''; c.slot = '';
            self.orderKey = '';
            window.location.href = d.order.url;
            return;
          }
          self.placing = false;
          self.orderFailed(d);
        }).catch(function () {
          self.placing = false;
          self.stepError = 'Could not reach the server. Check your connection and place the order again.';
        });
      },
      /* Checkout page: bring the first field marked in red into view (all steps are on one screen). */
      showProblem: function () {
        setTimeout(function () {
          var el = document.querySelector('#tvCheckoutPage [aria-invalid="true"]');
          if (!el) return;
          // Scroll only the column it sits in (scrollIntoView would also move the fixed page itself).
          for (var box = el.parentElement; box && box.id !== 'tvCheckoutPage'; box = box.parentElement) {
            var oy = getComputedStyle(box).overflowY;
            if ((oy === 'auto' || oy === 'scroll') && box.scrollHeight > box.clientHeight) {
              var r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
              box.scrollTo({ top: box.scrollTop + (r.top - b.top) - (box.clientHeight - r.height) / 2, behavior: 'smooth' });
              break;
            }
          }
          try { el.focus({ preventScroll: true }); } catch (e) { /* not focusable */ }
        }, 60);
      },
      /* Go to step s to fix a problem (drawer); the checkout page stays put and marks that step's fields. */
      failAt: function (s, msg) {
        if (this.pageMode) { this.errorStep = s; this.showProblem(); }
        else this.step = s;
        this.stepError = msg;
      },
      /* Show why the order wasn't placed, on the step where it can be fixed. */
      orderFailed: function (d) {
        var msg = d.error || 'We could not place your order. Please try again, or call or WhatsApp us.';
        if (d.code === 'payment_failed') this.orderKey = '';   // that order is cancelled: the next try is a new one
        if (d.code === 'cart_changed' && Array.isArray(d.items)) {
          var byKey = {};
          d.items.forEach(function (x) { byKey[x.sku] = x; });
          this.items.forEach(function (i) {
            var x = byKey[i.sku || i.key];
            if (x) { i.price = x.price; i.offer = x.offer || ''; }
          });
          this.save();
          this.loadPaymentMethods();
          this.stepError = msg;
          return;
        }
        if (d.code === 'unavailable') { this.step = this.firstStep(); this.stepError = msg; return; }
        var f = d.field;
        if (f === 'fitting' || f === 'date' || f === 'slot') { this.failAt(2, msg); return; }
        // Payment problems go back to the Contact step, where another method can be chosen. A notice, not
        // stepError: the Contact step clears stepError as soon as its own fields are valid.
        if (f === 'payment') { if (!this.pageMode) this.step = 3; this.notice = msg; this.loadPaymentMethods(); return; }
        if (f && f !== 'terms') {
          this.showErrors = true; this.failAt(3, msg);
          if (f === 'payment') this.loadPaymentMethods();
          return;
        }
        this.stepError = msg;
      }
    });

    // Plain-JS alias for code outside Alpine templates (client.js, inline onclick handlers).
    window.TVCart = Alpine.store('cart');

    /* Installer network in the cart drawer: pick Install at Outlet / Mobile Van / Shipping and,
       for the first two, a partner from /api/store-locator. The choice is kept in $store.cart.fitting. */
    /* Searchable dropdowns (macros pick_button / pick_panel in cart_checkout.html). A card's fields share one panel:
       a search box over the list. The card's own data says what is in it:
         pickItems(kind)   rows [{name, slug, group?, find?, starts?}]: find = texts searched instead of the name,
                           starts = same, but only from their beginning; group = heading shown over the rows
         pickChosen(kind)  slug of the chosen row       pickShown(kind)  text on the closed field
         pickReady(kind)   false = field switched off   pickSet(kind, row)  row picked (slug '' = cleared) */
    function pickNorm(v) {
      return String(v || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]/g, '');
    }
    function searchPick(data) {
      return Object.defineProperties(data, Object.getOwnPropertyDescriptors({
        pickOpen: '',        // which field is open
        pickQuery: '',
        pickActive: -1,      // marked row
        pickBtn: null,
        pickStyle: '',
        pickListStyle: '',

        /* Rows for the text typed. Spaces, dashes and accents don't matter ("3series" finds "3-Series"); names
           starting with the text come first. With no text, the first row clears the choice. */
        get pickRows() {
          if (!this.pickOpen) return [];
          var list = this.pickItems(this.pickOpen), q = pickNorm(this.pickQuery);
          if (!q) {
            if (this.pickQuery.trim()) return [];
            return this.pickChosen(this.pickOpen) ? [{ name: 'Clear ' + this.pickOpen, slug: '' }].concat(list) : list;
          }
          var first = [], rest = [];
          list.forEach(function (o) {
            if (o.starts) {
              if (o.starts.some(function (x) { return pickNorm(x).indexOf(q) === 0; })) first.push(o);
              return;
            }
            var at = (o.find || [o.name]).map(function (x) { return pickNorm(x).indexOf(q); });
            if (Math.max.apply(null, at) < 0) return;
            (o.group || at[0] === 0 ? first : rest).push(o);   // grouped rows stay under their heading
          });
          return first.concat(rest);
        },
        pickToggle: function (kind, btn) {
          if (this.pickOpen === kind) { this.pickShut(); return; }
          var self = this;
          this.pickOpen = kind; this.pickBtn = btn; this.pickQuery = '';
          var at = this.pickChosen(kind);
          this.pickActive = this.pickRows.findIndex(function (o) { return o.slug === at; });
          this.pickPlace();
          this.$nextTick(function () {
            if (!self.pickOpen) return;
            var p = self.$refs.pickPanel;
            // Top layer where the browser has it, so no card or drawer cuts the list off.
            if (p.showPopover && !p.matches(':popover-open')) p.showPopover();
            self.$refs.pickSearch.focus({ preventScroll: true });
            self.pickReveal();
          });
        },
        pickShut: function (refocus) {
          if (!this.pickOpen) return;
          var p = this.$refs.pickPanel;
          this.pickOpen = '';
          if (p.hidePopover && p.matches(':popover-open')) p.hidePopover();
          if (refocus && this.pickBtn) this.pickBtn.focus({ preventScroll: true });
        },
        pickOutside: function (e) {
          if (!this.pickOpen || this.$refs.pickPanel.contains(e.target)) return;
          var btn = e.target.closest && e.target.closest('[data-pick-btn]');
          if (!btn || !this.$root.contains(btn)) this.pickShut();   // this card's own fields switch the panel themselves
        },
        /* Under the field, or above it when there is more room there. */
        pickPlace: function () {
          if (!this.pickOpen || !this.pickBtn) return;
          var r = this.pickBtn.getBoundingClientRect();
          var vh = window.visualViewport ? window.visualViewport.height : window.innerHeight;
          var vw = document.documentElement.clientWidth;
          var below = vh - r.bottom - 12;
          var up = below < 240 && r.top - 12 > below;
          var w = Math.min(Math.max(r.width, 220), vw - 24);
          var left = Math.max(12, Math.min(r.left, vw - w - 12));
          // Opened upwards the list keeps its height, so the search box stays put while the rows get fewer.
          this.pickListStyle = (up ? 'height:' : 'max-height:') + Math.max(110, Math.min(260, (up ? r.top - 12 : below) - 66)) + 'px';
          this.pickStyle = 'position:fixed;right:auto;width:' + w + 'px;left:' + left + 'px;' +
            (up ? 'top:auto;bottom:' + (window.innerHeight - r.top + 4) + 'px' : 'bottom:auto;top:' + (r.bottom + 4) + 'px');
        },
        pickReveal: function () {
          var self = this;
          this.$nextTick(function () {
            var row = self.$refs.pickList.querySelectorAll('[role="option"]')[self.pickActive];
            if (row) row.scrollIntoView({ block: 'nearest' });
          });
        },
        pickKey: function (e) {
          var n = this.pickRows.length;
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (n) this.pickActive = e.key === 'ArrowDown' ? (this.pickActive + 1) % n : (this.pickActive < 1 ? n : this.pickActive) - 1;
            this.pickReveal();
          } else if (e.key === 'Enter') {
            e.preventDefault();
            if (this.pickRows[this.pickActive]) this.pickChoose(this.pickRows[this.pickActive]);
          } else if (e.key === 'Escape') {
            e.preventDefault(); e.stopPropagation();   // closes the list, not the cart drawer
            this.pickShut(true);
          } else if (e.key === 'Tab') {
            this.pickShut(true);   // the browser then moves on from the field itself
          }
        },
        pickChoose: function (o) {
          var kind = this.pickOpen;
          this.pickShut(true);
          this.pickSet(kind, o);
        }
      }));
    }

    Alpine.data('tvInstallers', function () {
      return searchPick({
        open: true,
        loading: false,
        loaded: false,
        failed: false,
        cities: ['All'],
        branches: [],
        vans: [],
        slots: [],
        city: 'All',
        query: '',
        applied: '',
        mode: 'outlet',
        locating: false,
        located: false,
        locateMsg: '',

        init: function () {
          var self = this;
          var f = this.$store.cart.fitting;
          if (f && f.mode) this.mode = f.mode;
          // Load the partners the first time the drawer opens with tyres in it (on the checkout page: at once).
          this.$watch('$store.cart.isOpen', function (isOpen) {
            if (isOpen && self.$store.cart.items.length) self.load();
          });
          this.$watch('$store.cart.items.length', function (n) {
            if (n && self.$store.cart.pageMode) self.load();
          });
          if ((this.$store.cart.isOpen || this.$store.cart.pageMode) && this.$store.cart.items.length) this.load();
          // Keep the chosen date / time valid for the chosen installer (its opening hours, skip days, cutoff).
          Alpine.effect(function () { self.syncSchedule(); });
        },
        syncSchedule: function () {
          var c = this.$store.cart.contact, p = this.chosenPartner;
          if (!this.loaded || this.mode === 'shipping' || !p) return;
          var day = (p.availability || []).find(function (a) { return a[0] === c.date; });
          if (!day) { if (c.date) c.date = ''; if (c.slot) c.slot = ''; return; }
          if (c.slot && this.daySlots.indexOf(c.slot) === -1) c.slot = '';
        },

        load: function (lat, lng) {
          var self = this;
          var byLocation = lat != null && lng != null;
          if (this.loading || (this.loaded && !byLocation)) return;
          this.loading = true;
          this.failed = false;
          var url = '/api/store-locator' + (byLocation ? '?lat=' + lat + '&lng=' + lng : '');
          return fetch(url, { headers: { Accept: 'application/json' } })
            .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(function (d) {
              self.cities = (d.cities && d.cities.length) ? d.cities : ['All'];
              self.branches = d.branches || [];
              self.vans = d.mobileVans || [];
              self.slots = d.timeSlots || [];
              self.loaded = true;
              // A saved outlet / van choice: refresh its price from the latest data.
              var f = self.$store.cart.fitting;
              if (f && f.mode !== 'shipping' && f.id) {
                var cur = (f.mode === 'van' ? self.vans : self.branches).find(function (x) { return x.id === f.id; });
                if (cur && Number(cur.fee || 0) !== Number(f.fee || 0)) {
                  self.$store.cart.setFitting(Object.assign({}, f, { fee: Number(cur.fee || 0) }));
                }
              }
              self.located = byLocation;
            })
            .catch(function () { self.failed = true; })
            .finally(function () { self.loading = false; });
        },

        get partners() {
          var city = this.city;
          var q = this.applied.toLowerCase();
          return (this.mode === 'van' ? this.vans : this.branches).filter(function (p) {
            if (city !== 'All' && p.city !== city) return false;
            if (!q) return true;
            return [p.name, p.address, p.city].join(' ').toLowerCase().indexOf(q) !== -1;
          });
        },
        /* Any partners at all for this option, before the city / search filters. */
        get hasAny() {
          return (this.mode === 'van' ? this.vans : this.branches).length > 0;
        },
        get summary() {
          var f = this.$store.cart.fitting;
          if (!f) return 'Select fitting option & partner';
          if (f.mode === 'shipping') return 'Free shipping, delivery without fitting';
          return (f.mode === 'van' ? 'Mobile van: ' : 'Outlet: ') + f.name;
        },

        search: function () {
          this.applied = this.query.trim();
          // Typing a city name also selects its pill.
          var q = this.applied.toLowerCase();
          var match = this.cities.find(function (c) { return c !== 'All' && c.toLowerCase() === q; });
          if (match) { this.city = match; this.applied = ''; this.query = ''; }
        },
        setCity: function (c) {
          this.city = c;
        },
        reset: function () {
          this.city = 'All';
          this.query = '';
          this.applied = '';
        },
        setMode: function (m) {
          this.mode = m;
          this.$store.cart.stepError = '';
          var f = this.$store.cart.fitting;
          if (m === 'shipping') {
            this.$store.cart.setFitting({ mode: 'shipping', id: 'shipping', name: 'Shipping', address: '', city: '' });
          } else if (f && f.mode !== m) {
            this.$store.cart.setFitting(null);  // an outlet isn't a van: pick again for this option
          }
        },
        choose: function (p) {
          this.$store.cart.stepError = '';
          this.$store.cart.setFitting({ mode: this.mode, id: p.id, name: p.name, address: p.address || '', city: p.city || '',
                                        fee: Number(p.fee || 0) });
        },
        /* ---- "Select Installer" dropdowns ---- */
        /* Id of the outlet / van chosen for the current mode, as the Service Location select's value. */
        get chosenId() {
          var f = this.$store.cart.fitting;
          return f && f.mode === this.mode && this.mode !== 'shipping' && f.id != null ? String(f.id) : '';
        },
        get chosenPartner() {
          var id = this.chosenId;
          if (!id) return null;
          return (this.mode === 'van' ? this.vans : this.branches).find(function (p) { return String(p.id) === id; }) || null;
        },
        chooseById: function (id) {
          var list = this.mode === 'van' ? this.vans : this.branches;
          var p = list.find(function (x) { return String(x.id) === String(id); });
          if (p) this.choose(p);
          else { this.$store.cart.setFitting(null); this.$store.cart.stepError = ''; }
        },
        /* " (+ AED 399.00)" after a Mode of Delivery option when its outlets / vans charge; "from" when prices differ. */
        modeFeeText: function (m) {
          var fees = (m === 'van' ? this.vans : m === 'outlet' ? this.branches : []).map(function (p) { return Number(p.fee || 0); });
          var paid = fees.filter(function (x) { return x > 0; });
          if (!paid.length) return '';
          var lo = Math.min.apply(null, fees), hi = Math.max.apply(null, fees);
          var fmt = this.$store.cart.fmt.bind(this.$store.cart);
          if (lo === hi) return ' (+ AED ' + fmt(lo) + ')';
          return lo > 0 ? ' (from AED ' + fmt(lo) + ')' : ' (up to AED ' + fmt(hi) + ')';
        },
        partnerLabel: function (p) {
          return p.name + (Number(p.fee) > 0 ? ' (+ AED ' + this.$store.cart.fmt(Number(p.fee)) + ')' : '');
        },
        /* Service locations grouped by city (select optgroups). */
        get partnerGroups() {
          var groups = [];
          var byCity = {};
          this.partners.forEach(function (p) {
            var c = p.city || 'Other';
            if (!byCity[c]) { byCity[c] = { city: c, items: [] }; groups.push(byCity[c]); }
            byCity[c].items.push(p);
          });
          return groups;
        },
        /* Preferred Date options: only the dates the chosen outlet / van offers (next 30 days), from the
           store-locator API's availability (its opening hours, Skip Days, Cutoff Time, Skip Hours). */
        get dates() {
          var p = this.chosenPartner;
          return ((p && p.availability) || []).map(function (a) {
            var ymd = a[0].split('-');
            var d = new Date(Number(ymd[0]), Number(ymd[1]) - 1, Number(ymd[2]));
            return { value: a[0], label: d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }) };
          });
        },
        /* Time options: the slots the chosen outlet / van has on the chosen date. */
        get daySlots() {
          var p = this.chosenPartner, date = this.$store.cart.contact.date, all = this.slots;
          var day = p && date ? (p.availability || []).find(function (a) { return a[0] === date; }) : null;
          return day ? day[1].map(function (i) { return all[i]; }).filter(Boolean) : [];
        },
        /* Red border on a required field once Continue was pressed with this step incomplete. */
        missing: function (field) {
          var cart = this.$store.cart;
          if (!cart.stepError || (cart.pageMode ? cart.errorStep !== 2 : cart.step !== 2) || this.mode === 'shipping') return false;
          var c = cart.contact;
          if (field === 'location') return !this.chosenId;
          if (field === 'pickup') return this.mode === 'van' && (c.address || '').trim().length < 5;
          if (field === 'date') return !c.date;
          if (field === 'slot') return !c.slot;
          return false;
        },
        hours: function (p) {
          return (p.openingHoursByDay || []).map(function (h) { return h[0] + ': ' + h[1]; }).join(' · ');
        },
        distance: function (p) {
          return this.located && p.distance != null ? Number(p.distance).toFixed(1) + ' km away' : '';
        },

        locate: function () {
          var self = this;
          this.locateMsg = '';
          if (!navigator.geolocation) {
            this.locateMsg = 'Your browser can\'t share your location. Type your area or city instead.';
            return;
          }
          this.locating = true;
          navigator.geolocation.getCurrentPosition(function (pos) {
            self.reset();
            Promise.resolve(self.load(pos.coords.latitude.toFixed(5), pos.coords.longitude.toFixed(5)))
              .finally(function () { self.locating = false; });
          }, function () {
            self.locating = false;
            self.locateMsg = 'Location access is off. Type your area or city instead.';
          }, { timeout: 10000, maximumAge: 300000 });
        },

        // Hooks for the searchable dropdowns (searchPick): location / date / time
        pickReady: function (kind) {
          if (kind === 'location') return !this.loading && this.partners.length > 0;
          if (kind === 'date') return !!this.chosenPartner && this.dates.length > 0;
          return this.daySlots.length > 0;
        },
        pickItems: function (kind) {
          var self = this;
          if (kind === 'location') {
            var rows = [];
            this.partnerGroups.forEach(function (g) {
              g.items.forEach(function (p) {
                rows.push({ slug: String(p.id), name: self.partnerLabel(p), group: g.city, find: [p.name, p.city, p.address] });
              });
            });
            return rows;
          }
          if (kind === 'date') return this.dates.map(function (d) {
            var n = d.value.split('-').map(Number), day = new Date(n[0], n[1] - 1, n[2]);
            var part = function (o) { return day.toLocaleDateString('en-GB', o); };
            // "28", "mon", "28 dec", "december" and "28/12" all find Mon, 28 Dec 2026
            return { slug: d.value, name: d.label, starts: [d.label, part({ weekday: 'long' }), n[2] + ' ' + part({ month: 'long' }),
                     n[2] + ' ' + part({ month: 'short' }) + ' ' + n[0], part({ month: 'long' }) + ' ' + n[2], part({ month: 'short' }) + ' ' + n[2],
                     n[2] + '/' + n[1] + '/' + n[0], d.value.split('-').reverse().join('/')] };
          });
          return this.daySlots.map(function (s) {
            // "9", "9am", "09:00" and "am" find 09:00 AM - 11:00 AM
            var m = /^0?(\d+):(\d+)\s*([AP]M)/i.exec(s);
            return { slug: s, name: s, starts: m ? [s, s.replace(/^0/, ''), m[1] + m[3], m[3]] : [s] };
          });
        },
        pickChosen: function (kind) {
          var c = this.$store.cart.contact;
          return (kind === 'location' ? this.chosenId : kind === 'date' ? c.date : c.slot) || '';
        },
        pickShown: function (kind) {
          var c = this.$store.cart.contact;
          if (kind === 'location') {
            return this.loading ? 'Loading locations…' : !this.partners.length ? 'No locations available'
              : this.chosenPartner ? this.partnerLabel(this.chosenPartner) : 'Select Location';
          }
          if (this.loading) return 'Loading…';
          if (kind === 'date') {
            var d = this.dates.find(function (x) { return x.value === c.date; });
            return d ? d.label : !this.chosenPartner ? 'Select a location first' : this.dates.length ? 'Select a Date' : 'No dates available';
          }
          return !c.date ? 'Select a date first' : c.slot || 'Select Time Slot';
        },
        pickSet: function (kind, o) {
          var c = this.$store.cart.contact;
          if (kind === 'location') { this.chooseById(o.slug); return; }
          this.$store.cart.stepError = '';
          if (kind === 'date') { if (c.date !== o.slug) c.slot = ''; c.date = o.slug; }
          else c.slot = o.slug;
        }
      });
    });

    /* Sign in / Create an Account / Forgot password, shown inside the checkout's Contact Information box. */
    Alpine.data('tvAccount', function () {
      return {
        mode: '',          // '' | 'signin' | 'register' | 'forgot'
        email: '', password: '', firstName: '', lastName: '',
        error: '', field: '', info: '', busy: false,

        open: function (m) {
          this.mode = m;
          this.error = ''; this.field = ''; this.info = ''; this.password = '';
          var c = this.$store.cart.contact;
          if (!this.email) this.email = c.email || '';
          if (m === 'register') {
            if (!this.firstName) this.firstName = c.firstName || '';
            if (!this.lastName) this.lastName = c.lastName || '';
          }
          this.$store.cart.accountError = '';
        },
        close: function () { this.mode = ''; this.error = ''; this.info = ''; },
        send: function (url, body, after) {
          var self = this;
          this.busy = true; this.error = ''; this.field = ''; this.info = '';
          return this.$store.cart.accountPost(url, body).then(function (d) {
            if (!d.success) { self.error = d.error || 'Something went wrong. Please try again.'; self.field = d.field || ''; return; }
            after(d);
          }).catch(function () {
            self.error = 'Could not reach the server. Check your connection and try again.';
          }).finally(function () { self.busy = false; });
        },
        signIn: function () {
          var self = this;
          if (!this.email.trim() || !this.password) { this.error = 'Enter your email and password.'; return; }
          this.send('/api/account/login', { email: this.email, password: this.password }, function (d) {
            self.$store.cart.setCustomer(d.customer); self.close();
          });
        },
        register: function () {
          var self = this;
          this.send('/api/account/register', { email: this.email, password: this.password,
                                               first_name: this.firstName, last_name: this.lastName }, function (d) {
            self.$store.cart.setCustomer(d.customer); self.close();
          });
        },
        forgot: function () {
          var self = this;
          this.send('/api/account/forgot-password', { email: this.email }, function (d) {
            self.info = d.message || 'Check your email for a link to reset your password.';
          });
        }
      };
    });

    /* Car make / model / year dropdowns for the Contact & vehicle step, from the site's vehicle
       search API (the same one the quick payment form uses). Lists come back as [{name, slug}];
       the readable name is what the order records, the slug drives the next lookup. */
    /* Pickup Location (mobile van): Google address suggestions while typing (Places API (New)).
       Needs window.TV_MAPS_KEY (Klever Settings > Checkout Config); without it, or when Google refuses the key,
       the field is a plain text box. A chosen suggestion fills $store.cart.contact.address and pickupLat /
       pickupLng (saved on the order for the van driver). Google objects live in this closure, not in Alpine data. */
    var mapsReady = null;
    function loadMaps() {
      if (mapsReady) return mapsReady;
      if (!window.TV_MAPS_KEY) return Promise.reject(new Error('no key'));
      mapsReady = new Promise(function (resolve, reject) {
        if (window.google && google.maps && google.maps.importLibrary) { resolve(); return; }
        window.__tvMapsReady = function () { resolve(); };
        window.gm_authFailure = function () { window.dispatchEvent(new Event('tv-maps-failed')); };
        var s = document.createElement('script');
        s.src = 'https://maps.googleapis.com/maps/api/js?key=' + encodeURIComponent(window.TV_MAPS_KEY) +
                '&v=weekly&loading=async&region=AE&language=en&callback=__tvMapsReady';
        s.async = true;
        s.onerror = function () { mapsReady = null; window.dispatchEvent(new Event('tv-maps-failed')); reject(new Error('load failed')); };
        document.head.appendChild(s);
      });
      return mapsReady;
    }

    Alpine.data('tvPickup', function () {
      var token = null, timer = null, seq = 0, preds = [], chosenText = '';
      return {
        enabled: !!window.TV_MAPS_KEY,
        failed: false,
        suggestions: [],
        active: -1,
        get c() { return this.$store.cart.contact; },
        get live() { return this.enabled && !this.failed; },

        onFocus: function () {
          if (this.live) loadMaps().catch(function () {});   // load Google early, so the first suggestions are quick
        },
        onInput: function () {
          var self = this;
          this.$store.cart.stepError = '';
          // The saved point belongs to the chosen suggestion: keep it while that address is still in the field
          // (e.g. "…, Villa 5" added), drop it once the customer replaces the address.
          if (!chosenText || this.c.address.indexOf(chosenText) === -1) { this.c.pickupLat = ''; this.c.pickupLng = ''; chosenText = ''; }
          if (!this.live) return;
          clearTimeout(timer);
          var q = this.c.address.trim();
          if (q.length < 3) { this.suggestions = []; return; }
          timer = setTimeout(function () { self.search(q); }, 250);
        },
        search: function (q) {
          var self = this, mine = ++seq;
          loadMaps().then(function () { return google.maps.importLibrary('places'); }).then(function (lib) {
            if (!token) token = new lib.AutocompleteSessionToken();
            return lib.AutocompleteSuggestion.fetchAutocompleteSuggestions({ input: q, sessionToken: token, includedRegionCodes: ['ae'] });
          }).then(function (r) {
            if (mine !== seq) return;
            preds = (r.suggestions || []).filter(function (s) { return s.placePrediction; }).slice(0, 5).map(function (s) { return s.placePrediction; });
            self.suggestions = preds.map(function (p, i) {
              return { i: i, main: (p.mainText && p.mainText.text) || p.text.text,
                       sub: (p.secondaryText && p.secondaryText.text) || '' };
            });
            self.active = -1;
          }).catch(function () { if (mine === seq) self.suggestions = []; });
        },
        choose: function (s) {
          var self = this, p = preds[s.i];
          this.suggestions = [];
          if (!p) return;
          this.c.address = s.main + (s.sub ? ', ' + s.sub : '');
          var place = p.toPlace();
          token = null;   // a session ends with the place details request
          place.fetchFields({ fields: ['formattedAddress', 'location', 'displayName'] }).then(function () {
            var name = (place.displayName || '').trim(), addr = (place.formattedAddress || '').trim();
            if (addr) self.c.address = name && addr.indexOf(name) !== 0 ? name + ', ' + addr : addr;
            chosenText = self.c.address;
            if (place.location) {
              self.c.pickupLat = place.location.lat().toFixed(6);
              self.c.pickupLng = place.location.lng().toFixed(6);
            }
          }).catch(function () { /* keep the chosen text */ });
        },
        keydown: function (e) {
          if (!this.suggestions.length) return;
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            var n = this.suggestions.length;
            this.active = (this.active + (e.key === 'ArrowDown' ? 1 : n - 1 + (this.active < 0 ? 1 : 0))) % n;
          } else if (e.key === 'Enter' && this.active > -1) {
            e.preventDefault();
            this.choose(this.suggestions[this.active]);
          } else if (e.key === 'Escape') {
            this.suggestions = [];
          }
        }
      };
    });

    Alpine.data('tvVehicle', function () {
      return searchPick({
        makes: [],
        models: [],
        years: [],
        loading: '',

        init: function () {
          var self = this;
          var c = this.$store.cart.contact;
          this.fetchList('makes').then(function (list) { self.makes = list; });
          if (c.makeSlug) this.loadModels();
          if (c.makeSlug && c.modelSlug) this.loadYears();
        },

        fetchList: function (kind, params) {
          return fetch('/api/vehicle-search/' + kind + '?' + new URLSearchParams(params || {}).toString())
            .then(function (r) { return r.ok ? r.json() : {}; })
            .then(function (d) {
              return (Array.isArray(d.data) ? d.data : []).map(function (i) {
                return typeof i === 'object' ? { name: i.name, slug: i.slug } : { name: String(i), slug: String(i) };
              }).filter(function (i) { return i.name && i.slug; });
            })
            .catch(function () { return []; });
        },
        loadModels: function () {
          var self = this;
          var c = this.$store.cart.contact;
          this.loading = 'models';
          return this.fetchList('models', { make: c.makeSlug })
            .then(function (list) { self.models = list; })
            .finally(function () { self.loading = ''; });
        },
        loadYears: function () {
          var self = this;
          var c = this.$store.cart.contact;
          this.loading = 'years';
          return this.fetchList('years', { make: c.makeSlug, model: c.modelSlug })
            .then(function (list) { self.years = list; })
            .finally(function () { self.loading = ''; });
        },
        pickMake: function (slug) {
          var c = this.$store.cart.contact;
          var m = this.makes.find(function (x) { return x.slug === slug; });
          c.makeSlug = slug; c.make = m ? m.name : '';
          c.modelSlug = ''; c.model = ''; c.year = '';
          this.models = []; this.years = [];
          if (slug) this.loadModels();
        },
        pickModel: function (slug) {
          var c = this.$store.cart.contact;
          var m = this.models.find(function (x) { return x.slug === slug; });
          c.modelSlug = slug; c.model = m ? m.name : '';
          c.year = '';
          this.years = [];
          if (slug) this.loadYears();
        },

        // Hooks for the searchable dropdowns (searchPick): make / model / year
        pickReady: function (kind) { return kind === 'make' || this[kind + 's'].length > 0; },
        pickItems: function (kind) { return this[kind + 's']; },
        pickChosen: function (kind) {
          var c = this.$store.cart.contact;
          if (kind !== 'year') return c[kind + 'Slug'] || '';
          var y = this.years.find(function (x) { return x.name === c.year; });
          return y ? y.slug : '';
        },
        pickShown: function (kind) {
          if (this.loading === kind + 's' || (kind === 'make' && !this.makes.length)) return 'Loading…';
          return this.$store.cart.contact[kind] || 'Select ' + kind.charAt(0).toUpperCase() + kind.slice(1);
        },
        pickSet: function (kind, o) {
          if (kind === 'make') this.pickMake(o.slug);
          else if (kind === 'model') this.pickModel(o.slug);
          else this.$store.cart.contact.year = o.slug ? o.name : '';
        }
      });
    });
  });
})();
