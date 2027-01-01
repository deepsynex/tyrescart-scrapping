// static/visionadmin/klever_settings.js - every Klever Settings page in one file:
//   Blog Config (templates/visionadmin/settings.html)            -> runs when #reviewer-settings-form is on the page
//   Margin Config (templates/visionadmin/margin_settings.html)   -> runs when #margin_percent is on the page
//   Auto Product Sync (templates/visionadmin/auto_sync_settings.html) -> autoSyncPage(), an Alpine component
//   Checkout Config (templates/visionadmin/checkout_settings.html) -> runs when #checkout-settings-form is on the page
//   Shipping Config (templates/visionadmin/shipping_settings.html) -> runs when #shipping-settings-form is on the page

// ===================== Shared helpers =====================

function kleverCsrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute('content') : '';
}

function kleverToast(message, isError = false) {
  const toast = document.getElementById('va-toast');
  if (!toast) return;
  toast.textContent = message;
  toast.className = `fixed bottom-5 right-5 z-50 transform transition-all duration-300 translate-y-0 opacity-100 flex items-center gap-3 px-4 py-3 rounded-2xl shadow-xl border text-sm font-semibold ${
    isError ? 'bg-rose-50 border-rose-200 text-rose-800' : 'bg-blue-50 border-blue-200 text-blue-800'
  }`;
  clearTimeout(kleverToast.timer);
  kleverToast.timer = setTimeout(() => {
    toast.className = 'fixed bottom-5 right-5 z-50 transform transition-all duration-300 translate-y-20 opacity-0 pointer-events-none flex items-center gap-3 px-4 py-3 rounded-2xl shadow-xl border text-sm font-semibold';
  }, 4500);
}

// ===================== Blog Config (reviewer card) =====================

document.addEventListener('DOMContentLoaded', function() {
  const form = document.getElementById('reviewer-settings-form');
  if (!form) return;  // not the Blog Config page
  const btnSave = document.getElementById('btn-save-settings');

  const enabledSelect = document.getElementById('reviewer_enabled');
  const initialsInput = document.getElementById('reviewer_initials');
  
  const nameEnInput = document.getElementById('reviewer_name_en');
  const roleEnInput = document.getElementById('reviewer_role_en');
  const bioEnInput = document.getElementById('reviewer_bio_en');

  // Preview elements
  const previewAvatar = document.getElementById('preview-avatar');
  const previewName = document.getElementById('preview-name');
  const previewRole = document.getElementById('preview-role');
  const previewBio = document.getElementById('preview-bio');

  // Update Live Preview
  function updatePreview() {
    const initials = (initialsInput.value || 'SK').toUpperCase().trim();
    const name = nameEnInput ? nameEnInput.value.trim() || 'Sharvil Kumar' : 'Sharvil Kumar';
    const role = roleEnInput ? roleEnInput.value.trim() || 'Tyre Selection Specialist, TyresVision' : 'Tyre Selection Specialist, TyresVision';
    const bio = bioEnInput ? bioEnInput.value.trim() || 'Sharvil Kumar oversees operations at TyresVision, helping customers find tyres that match their vehicle and budget.' : '';

    if (previewAvatar) previewAvatar.textContent = initials;
    if (previewName) previewName.textContent = name;
    if (previewRole) previewRole.textContent = role;
    if (previewBio) previewBio.textContent = bio;
  }

  // Listen for input changes to update preview in real-time
  [initialsInput, nameEnInput, roleEnInput, bioEnInput].forEach(el => {
    if (el) el.addEventListener('input', updatePreview);
  });

  // Load Settings from Server
  async function loadSettings() {
    try {
      const res = await fetch('/visionadmin/api/settings/reviewer');
      if (res.status === 401 || res.status === 403) {
        window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
        return;
      }
      if (!res.ok) throw new Error('Failed to load settings');
      const data = await res.json();
      if (data.success && data.settings) {
        const s = data.settings;
        
        enabledSelect.value = s.enabled ? 'Yes' : 'No';
        initialsInput.value = s.initials || 'SK';

        if (s.name && nameEnInput) {
          nameEnInput.value = typeof s.name === 'object' ? (s.name.en || '') : s.name;
        }

        if (s.role && roleEnInput) {
          roleEnInput.value = typeof s.role === 'object' ? (s.role.en || '') : s.role;
        }

        if (s.bio && bioEnInput) {
          bioEnInput.value = typeof s.bio === 'object' ? (s.bio.en || '') : s.bio;
        }

        updatePreview();
      }
    } catch (err) {
      console.error('Error loading reviewer settings:', err);
      kleverToast('Could not load reviewer settings.', true);
    }
  }

  // Save Settings to Server
  async function saveSettings() {
    const isEnabled = enabledSelect.value === 'Yes';
    const nameVal = nameEnInput ? nameEnInput.value.trim() : '';
    const roleVal = roleEnInput ? roleEnInput.value.trim() : '';
    const bioVal = bioEnInput ? bioEnInput.value.trim() : '';

    const payload = {
      enabled: isEnabled,
      initials: initialsInput.value.trim() || 'SK',
      name_en: nameVal,
      name_ar: nameVal,
      role_en: roleVal,
      role_ar: roleVal,
      bio_en: bioVal,
      bio_ar: bioVal
    };

    btnSave.disabled = true;
    const origHtml = btnSave.innerHTML;
    btnSave.innerHTML = `
      <svg class="animate-spin -ml-1 mr-2 h-4 w-4 text-white inline-block" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
      </svg>
      Saving...
    `;

    try {
      const res = await fetch('/visionadmin/api/settings/reviewer', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': kleverCsrfToken()
        },
        body: JSON.stringify(payload)
      });

      const data = await res.json();
      if (res.ok && data.success) {
        kleverToast('Blog config saved successfully!');
        updatePreview();
      } else {
        throw new Error(data.error || 'Failed to save configuration.');
      }
    } catch (err) {
      console.error('Save error:', err);
      kleverToast(err.message || 'Error saving settings.', true);
    } finally {
      btnSave.disabled = false;
      btnSave.innerHTML = origHtml;
    }
  }

  if (btnSave) {
    btnSave.addEventListener('click', saveSettings);
  }

  // Initialize
  loadSettings();
});

// ===================== Margin Config =====================

document.addEventListener('DOMContentLoaded', function () {
  const marginInput = document.getElementById('margin_percent');
  if (!marginInput) return;  // not the Margin Config page
  const marginError = document.getElementById('margin-error');
  const btnSave = document.getElementById('btn-save-margin');
  const examplePrice = document.getElementById('example_price');

  const MIN = 0;
  const MAX = 500;

  // Returns the margin as a number, or null with an error message shown.
  function readMargin() {
    const raw = marginInput.value.trim();
    const value = raw === '' ? 0 : Number(raw);
    let error = '';
    if (!Number.isFinite(value)) error = 'Margin must be a number.';
    else if (value < MIN || value > MAX) error = `Margin must be between ${MIN}% and ${MAX}%.`;

    marginError.textContent = error;
    marginError.classList.toggle('hidden', !error);
    marginInput.classList.toggle('border-rose-400', !!error);
    return error ? null : Math.round(value * 100) / 100;
  }

  const aed = (n) => 'AED ' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // Mirrors product_sync._local_price: ceil(price x (1 + margin%)). Prices already include VAT.
  function updateExample() {
    const margin = readMargin();
    const base = Math.max(0, Number(examplePrice.value) || 0);
    const pct = margin === null ? 0 : margin;
    const withMargin = base * (1 + pct / 100);
    const finalPrice = Math.ceil(Math.round(withMargin * 1e6) / 1e6);

    document.getElementById('ex-margin-pct').textContent = pct;
    document.getElementById('ex-with-margin').textContent = aed(withMargin);
    document.getElementById('ex-final').textContent = 'AED ' + finalPrice.toLocaleString('en-US');
  }

  async function loadSettings() {
    try {
      const res = await fetch('/visionadmin/api/settings/margin');
      if (res.status === 401 || res.status === 403) {
        window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
        return;
      }
      if (!res.ok) throw new Error('Failed to load margin settings');
      const data = await res.json();
      if (data.success && data.settings) {
        marginInput.value = data.settings.margin_percent;
      }
    } catch (err) {
      console.error('Error loading margin settings:', err);
      kleverToast('Could not load margin settings.', true);
    } finally {
      updateExample();
    }
  }

  async function saveSettings() {
    const margin = readMargin();
    if (margin === null) {
      marginInput.focus();
      return;
    }

    btnSave.disabled = true;
    const origHtml = btnSave.innerHTML;
    btnSave.innerHTML = `
      <svg class="animate-spin -ml-1 mr-2 h-4 w-4 text-white inline-block" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
      </svg>
      Saving...
    `;

    try {
      const res = await fetch('/visionadmin/api/settings/margin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
        body: JSON.stringify({ margin_percent: margin })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        marginInput.value = data.settings.margin_percent;
        updateExample();
        kleverToast(data.message || 'Margin settings saved.');
      } else {
        throw new Error(data.error || 'Failed to save margin settings.');
      }
    } catch (err) {
      console.error('Save error:', err);
      kleverToast(err.message || 'Error saving margin settings.', true);
    } finally {
      btnSave.disabled = false;
      btnSave.innerHTML = origHtml;
    }
  }

  marginInput.addEventListener('input', updateExample);
  examplePrice.addEventListener('input', updateExample);
  document.getElementById('margin-settings-form').addEventListener('submit', (e) => {
    e.preventDefault();
    saveSettings();
  });
  btnSave.addEventListener('click', saveSettings);

  loadSettings();
});

// ===================== Checkout Config (drawer or full page) =====================

document.addEventListener('DOMContentLoaded', function() {
  const form = document.getElementById('checkout-settings-form');
  if (!form) return;  // not the Checkout Config page
  const btnSave = document.getElementById('btn-save-checkout');
  const errorEl = document.getElementById('checkout-error');
  const radios = () => form.querySelectorAll('input[name="checkout_type"]');
  const setValue = (v) => radios().forEach((r) => { r.checked = r.value === v; });
  // Product Button: which button(s) product cards / pages show (cart / whatsapp / enquiry / both)
  const setButton = (v) => form.querySelectorAll('input[name="product_button"]').forEach((r) => { r.checked = r.value === v; });
  const showError = (msg) => { errorEl.textContent = msg || ''; errorEl.classList.toggle('hidden', !msg); };

  async function loadSettings() {
    try {
      const res = await fetch('/visionadmin/api/settings/checkout');
      if (res.status === 401 || res.status === 403) {
        window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
        return;
      }
      if (!res.ok) throw new Error('Failed to load checkout settings');
      const data = await res.json();
      if (data.success && data.settings) {
        setValue(data.settings.checkout_type);
        setButton(data.settings.product_button || 'cart');
        document.getElementById('google_maps_key').value = data.settings.google_maps_key || '';
      }
    } catch (err) {
      console.error('Error loading checkout settings:', err);
      kleverToast('Could not load checkout settings.', true);
    }
  }

  async function saveSettings() {
    const chosen = form.querySelector('input[name="checkout_type"]:checked');
    if (!chosen) { showError('Choose Cart Drawer or Checkout Page.'); return; }
    const button = form.querySelector('input[name="product_button"]:checked');
    const buttonErr = document.getElementById('product-button-error');
    buttonErr.classList.toggle('hidden', !!button);
    if (!button) { buttonErr.textContent = 'Choose which button products show.'; return; }
    showError('');
    btnSave.disabled = true;
    const origHtml = btnSave.innerHTML;
    btnSave.innerHTML = 'Saving...';
    try {
      const res = await fetch('/visionadmin/api/settings/checkout', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
        body: JSON.stringify({ checkout_type: chosen.value, product_button: button.value,
                               google_maps_key: document.getElementById('google_maps_key').value.trim() })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        setValue(data.settings.checkout_type);
        setButton(data.settings.product_button);
        document.getElementById('google_maps_key').value = data.settings.google_maps_key || '';
        kleverToast(data.message || 'Checkout settings saved.');
      } else {
        throw new Error(data.error || 'Failed to save checkout settings.');
      }
    } catch (err) {
      console.error('Save error:', err);
      showError(err.message);
      kleverToast(err.message || 'Error saving checkout settings.', true);
    } finally {
      btnSave.disabled = false;
      btnSave.innerHTML = origHtml;
    }
  }

  form.addEventListener('change', () => showError(''));
  form.addEventListener('submit', (e) => { e.preventDefault(); saveSettings(); });
  btnSave.addEventListener('click', saveSettings);
  loadSettings();
});

// ===================== Auto Product Sync =====================

// ===================== Shipping Config =====================
// Each fitting choice (outlet / van / shipping) -> Magento shipping code + title (services/shipping_methods.py).
document.addEventListener('DOMContentLoaded', function () {
  const form = document.getElementById('shipping-settings-form');
  if (!form) return;  // not the Shipping Config page
  const btnSave = document.getElementById('btn-save-shipping');
  const btnReset = document.getElementById('btn-reset-shipping');
  const errorEl = document.getElementById('shipping-error');
  const FIELDS = ['option', 'shipping_method', 'shipping_description'];
  let defaults = {};
  const rows = () => form.querySelectorAll('tr[data-fitting]');
  const showError = (msg) => { errorEl.textContent = msg || ''; errorEl.classList.toggle('hidden', !msg); };

  function fill(methods) {
    rows().forEach((tr) => {
      const row = (methods || {})[tr.dataset.fitting] || {};
      FIELDS.forEach((f) => { tr.querySelector(`[name="${f}"]`).value = row[f] || ''; });
    });
  }

  function read() {
    const methods = {};
    rows().forEach((tr) => {
      methods[tr.dataset.fitting] = {};
      FIELDS.forEach((f) => { methods[tr.dataset.fitting][f] = tr.querySelector(`[name="${f}"]`).value.trim(); });
    });
    return methods;
  }

  async function loadSettings() {
    try {
      const res = await fetch('/visionadmin/api/settings/shipping');
      if (res.status === 401 || res.status === 403) {
        window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
        return;
      }
      if (!res.ok) throw new Error('Failed to load shipping settings');
      const data = await res.json();
      defaults = data.defaults || {};
      fill(data.methods);
    } catch (err) {
      console.error('Error loading shipping settings:', err);
      kleverToast('Could not load shipping settings.', true);
    }
  }

  async function saveSettings() {
    showError('');
    btnSave.disabled = true;
    const origHtml = btnSave.innerHTML;
    btnSave.innerHTML = 'Saving...';
    try {
      const res = await fetch('/visionadmin/api/settings/shipping', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
        body: JSON.stringify({ methods: read() })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        fill(data.methods);
        kleverToast(data.message || 'Shipping config saved.');
      } else {
        throw new Error(data.error || 'Failed to save shipping settings.');
      }
    } catch (err) {
      console.error('Save error:', err);
      showError(err.message);
      kleverToast(err.message || 'Error saving shipping settings.', true);
    } finally {
      btnSave.disabled = false;
      btnSave.innerHTML = origHtml;
    }
  }

  form.addEventListener('input', () => showError(''));
  form.addEventListener('submit', (e) => { e.preventDefault(); saveSettings(); });
  btnSave.addEventListener('click', saveSettings);
  btnReset.addEventListener('click', () => { fill(defaults); showError(''); kleverToast('Defaults filled in. Save to apply them.'); });
  loadSettings();
});

function autoSyncPage() {
  const API = '/visionadmin/api/products/sync/auto';

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) throw new Error(data.error || `Request failed (HTTP ${res.status}).`);
    return data;
  }

  return {
    loaded: false,
    loadError: '',
    canEdit: false,
    saving: false,
    starting: false,
    running: false,
    margin: null,
    nextRunIn: null,
    fields: [],
    categories: [],
    runs: [],
    open: null,
    saved: { enabled: false, schedule: 'interval', interval_minutes: 5, daily_times: ['13:00'] },
    form: { enabled: false, schedule: 'interval', interval_minutes: 5, daily_times: ['13:00'], categories: [],
            add_new: true, update_changed: true, delete_missing: true, delete_limit: 50, fields: [] },
    timer: null,
    // Sync log table (server-side filters and paging)
    log: { runs: [], total: 0, page: 1, pages: 1, perPage: 20, sort: 'desc', loading: false,
           f: { id_from: '', id_to: '', date_from: '', date_to: '', status: '', method: '' } },

    get last() { return this.runs[0] || null; },

    async init() {
      await this.refresh(true);
      await this.loadLog(1);
    },

    async loadLog(page) {
      const params = new URLSearchParams({ page: String(page || this.log.page), per_page: String(this.log.perPage), sort: this.log.sort });
      Object.entries(this.log.f).forEach(([k, v]) => { if (String(v || '').trim()) params.set(k, String(v).trim()); });
      this.log.loading = true;
      try {
        const res = await fetch(`${API}/runs?${params}`);
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Could not load the sync log.');
        Object.assign(this.log, { runs: data.runs, total: data.total, page: data.page, pages: data.pages });
      } catch (err) {
        kleverToast(err.message, true);
      } finally {
        this.log.loading = false;
      }
    },
    resetLogFilters() {
      this.log.f = { id_from: '', id_to: '', date_from: '', date_to: '', status: '', method: '' };
      this.log.sort = 'desc';
      this.loadLog(1);
    },
    // Runs from before the CSV log existed have no record totals; fall back to their counts.
    totalRecords(r) { return r.total_records || r.fetched || 0; },
    successRecords(r) { return r.total_records ? r.success_records : (r.created || 0) + (r.updated || 0) + (r.deleted || 0); },
    failedRecords(r) { return r.total_records ? r.failed_records : (r.failed || 0); },
    logStatus(s) {
      return { running: 'Running', success: 'Success', partial: 'Success, with warnings', failed: 'Failed', interrupted: 'Interrupted' }[s] || s;
    },
    statusText(s) {
      return { running: 'text-blue-700', success: 'text-emerald-700', partial: 'text-amber-700', failed: 'text-rose-700', interrupted: 'text-slate-500' }[s] || '';
    },

    // Poll every 4s while a run is going, every 30s otherwise.
    schedule() {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.refresh(false), this.running ? 4000 : 30000);
    },

    async refresh(withForm) {
      try {
        const res = await fetch(API);
        if (res.status === 401 || res.status === 403) {
          window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
          return;
        }
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Could not load the sync status.');
        const wasRunning = this.running;
        this.canEdit = !!data.can_edit;
        this.margin = data.margin_percent;
        this.fields = data.fields || [];
        this.categories = data.categories || [];
        this.runs = data.runs || [];
        this.running = !!data.running;
        this.nextRunIn = data.next_run_in_s;
        this.saved = data.settings;
        if (withForm) this.form = JSON.parse(JSON.stringify(data.settings));
        if (!withForm && (this.running || wasRunning)) this.loadLog(this.log.page);
        if (wasRunning && !this.running && this.last) {
          kleverToast(`Sync finished: ${this.last.message}`, this.last.status === 'failed');
        }
        this.loadError = '';
        this.loaded = true;
      } catch (err) {
        this.loadError = err.message || 'Could not load the sync status.';
      } finally {
        this.schedule();
      }
    },

    defaultFields() {
      return this.fields.filter((f) => f.default_on).map((f) => f.key);
    },

    validate() {
      const f = this.form;
      if (f.schedule === 'daily') {
        if (!f.daily_times.length) return 'Every day at: add at least one time.';
        if (f.daily_times.some((t) => !/^([01]\d|2[0-3]):[0-5]\d$/.test(t || ''))) return 'Every day at: fill in every time, or remove the empty one.';
      } else if (!Number.isInteger(f.interval_minutes) || f.interval_minutes < 5 || f.interval_minutes > 1440) {
        return 'Run every: choose between 5 and 1440 minutes.';
      }
      if (!f.categories.length) return 'Choose at least one category to sync.';
      if (!f.add_new && !f.update_changed && !f.delete_missing) return 'Turn on at least one of add, update or delete.';
      if (f.update_changed && !f.fields.length) return 'Choose at least one field to update, or turn off "Update changed products".';
      if (f.delete_missing && (!Number.isInteger(f.delete_limit) || f.delete_limit < 0)) return 'Delete limit: enter a whole number, 0 or more.';
      return '';
    },

    async save() {
      const problem = this.validate();
      if (problem) { kleverToast(problem, true); return; }
      this.saving = true;
      try {
        const data = await postJson(`${API}/settings`, this.form);
        this.form = JSON.parse(JSON.stringify(data.settings));
        kleverToast(data.message || 'Saved.');
        await this.refresh(false);
      } catch (err) {
        kleverToast(err.message, true);
      } finally {
        this.saving = false;
      }
    },

    async runNow(dryRun) {
      if (!dryRun && !confirm('Run Product Sync now with the saved settings? It can add, update and delete products.')) return;
      this.starting = true;
      try {
        const data = await postJson(`${API}/run`, { dry_run: dryRun });
        kleverToast(data.message);
        this.running = true;
        setTimeout(() => { this.refresh(false); this.loadLog(1); }, 1500);
      } catch (err) {
        kleverToast(err.message, true);
      } finally {
        this.starting = false;
      }
    },

    // ---- display helpers ----
    num(n) { return Number(n || 0).toLocaleString('en-US'); },
    ago(s) {
      if (s == null) return '';
      if (s < 60) return 'just now';
      if (s < 3600) return Math.round(s / 60) + ' min ago';
      if (s < 86400) return Math.round(s / 3600) + ' h ago';
      return Math.round(s / 86400) + ' days ago';
    },
    duration(s) {
      if (s == null) return '';
      return s < 60 ? s + 's' : Math.floor(s / 60) + 'm ' + (s % 60) + 's';
    },
    // "13:00" -> "1:00 PM"
    clock(t) {
      const [h, m] = String(t).split(':').map(Number);
      return `${(h % 12) || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`;
    },
    scheduleText() {
      const s = this.saved;
      if (!s.enabled) return 'Off';
      if (s.schedule === 'daily') return 'On, every day at ' + (s.daily_times || []).map((t) => this.clock(t)).join(', ');
      return 'On, every ' + s.interval_minutes + ' min';
    },
    nextRunText() {
      if (this.running) return 'A sync is running now.';
      if (!this.saved.enabled) return 'Turn it on below to sync on a schedule.';
      if (this.nextRunIn == null) return '';
      if (this.nextRunIn <= 30) return 'Next run: within a minute.';
      const mins = Math.ceil(this.nextRunIn / 60);
      const when = mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${mins % 60} min`;
      return `Next run: in about ${when}` + (this.saved.schedule === 'daily' ? ' (UAE time).' : '.');
    },
    statusLabel(s) {
      return { running: 'Running', success: 'Done', partial: 'Done, with warnings', failed: 'Failed', interrupted: 'Interrupted' }[s] || s;
    },
    statusClass(s) {
      return {
        running: 'bg-blue-50 text-blue-700',
        success: 'bg-emerald-50 text-emerald-700',
        partial: 'bg-amber-50 text-amber-800',
        failed: 'bg-rose-50 text-rose-700',
        interrupted: 'bg-slate-100 text-slate-600',
      }[s] || 'bg-slate-100 text-slate-600';
    },
  };
}

// ===================== Payment Gateways (one schema, every gateway) =====================
// Values are stored in the payment_gateway_config table (/visionadmin/api/settings/payments).

function paymentConfigPage(gateways) {
  const API = '/visionadmin/api/settings/payments';
  const flags = (ids, value) => Object.fromEntries(ids.map((id) => [id, value]));
  const groupIds = gateways.flatMap((g) => g.groups.map((grp) => grp.id));
  const fieldsOf = (fn) => gateways.forEach((g) => g.groups.forEach((grp) => grp.fields.forEach((f) => fn(grp, f))));

  function defaults() {
    const form = {};
    fieldsOf((grp, f) => { (form[grp.id] = form[grp.id] || {})[f.key] = f.default; });
    return form;
  }
  // Secret fields' saved state and "Remove" ticks, present from the start so the page can render before loading.
  function secretState() {
    const saved = {}, clear = {};
    fieldsOf((grp, f) => {
      if (f.type !== 'secret') return;
      (saved[grp.id] = saved[grp.id] || {})[f.key] = { set: false, masked: '' };
      (clear[grp.id] = clear[grp.id] || {})[f.key] = false;
    });
    return { saved, clear };
  }

  const revealed = {};   // field id -> saved key shown by the eye button, until it is hidden again

  return {
    gateways,
    loaded: false, loadError: '', canEdit: false, saving: false,
    form: defaults(),
    saved: secretState().saved,   // secrets as {set, masked} from the server
    clear: secretState().clear,   // secrets ticked "Remove the saved key"
    openGw: flags(gateways.map((g) => g.id), false),
    openGrp: flags(groupIds, true),
    logoErr: flags(groupIds, ''),
    logoName: flags(groupIds, ''),

    async init() {
      try {
        const res = await fetch(API);
        if (res.status === 401 || res.status === 403) {
          window.location.href = `/visionadmin/login?next=${encodeURIComponent(window.location.pathname)}`;
          return;
        }
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Could not load the payment settings.');
        this.canEdit = !!data.can_edit;
        this.apply(data.values);
        this.loaded = true;
      } catch (err) {
        this.loadError = err.message || 'Could not load the payment settings.';
      }
    },

    // Server values -> form. Secret inputs start empty (empty keeps the saved key).
    apply(values) {
      const form = defaults(), saved = {}, clear = {};
      fieldsOf((grp, f) => {
        const v = (values[grp.id] || {})[f.key];
        if (f.type === 'secret') {
          (saved[grp.id] = saved[grp.id] || {})[f.key] = v || { set: false, masked: '' };
          (clear[grp.id] = clear[grp.id] || {})[f.key] = false;
          form[grp.id][f.key] = '';
        } else if (v !== undefined) {
          form[grp.id][f.key] = v;
        }
      });
      this.form = form; this.saved = saved; this.clear = clear;
      this.logoErr = flags(groupIds, ''); this.logoName = flags(groupIds, '');
    },

    fid(grp, f) { return `pg-${grp.id}-${f.key}`; },
    secretPlaceholder(grp, f) {
      const s = (this.saved[grp.id] || {})[f.key];
      return s && s.set ? `Saved ${s.masked}, leave empty to keep` : 'Not set';
    },
    // Eye button: returns whether the field is now readable. An empty field with a saved key gets that key from
    // the server (Admin / Super Admin only); hiding it empties the field again unless it was edited.
    async toggleKey(grp, f, shown) {
      const id = this.fid(grp, f), vals = this.form[grp.id];
      if (shown) {
        if (revealed[id] && vals[f.key] === revealed[id]) vals[f.key] = '';
        delete revealed[id];
        return false;
      }
      if (vals[f.key] || !this.isSet(grp, f)) return true;
      try {
        const res = await fetch(`${API}/reveal`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
          body: JSON.stringify({ group: grp.id, field: f.key }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) throw new Error(data.error || `Could not show the key (HTTP ${res.status}).`);
        vals[f.key] = revealed[id] = data.value;
        return true;
      } catch (err) {
        kleverToast(err.message, true);
        return false;
      }
    },
    isSet(grp, f) { const s = (this.saved[grp.id] || {})[f.key]; return !!(s && s.set); },
    // A gateway counts as enabled when the "Enabled" field of its checkout group is Yes.
    isOn(g) {
      return g.groups.some((grp) => grp.fields.some((f) => f.key === 'enabled' && this.form[grp.id].enabled === '1'));
    },
    modeOf(g) {
      const grp = g.groups.find((x) => x.fields.some((f) => f.key === 'mode'));
      return grp ? this.form[grp.id].mode : '';
    },
    // show_if: {otherKey: value or [values]} within the same group.
    visible(g, grp, f) {
      if (!f.show_if) return true;
      return Object.entries(f.show_if).every(([k, v]) => (Array.isArray(v) ? v : [v]).includes(this.form[grp.id][k]));
    },
    error(grp, f) {
      if (f.type !== 'number') return '';
      const raw = String(this.form[grp.id][f.key] ?? '').trim();
      if (raw === '') return f.default === '' ? '' : 'Enter a number.';
      const n = Number(raw);
      if (!Number.isFinite(n)) return 'Enter a number.';
      if (f.min != null && n < f.min) return f.max != null ? `Between ${f.min} and ${f.max}.` : `${f.min} or more.`;
      if (f.max != null && n > f.max) return `Between ${f.min} and ${f.max}.`;
      return '';
    },
    pickLogo(grp, f, event) {
      const input = event.target;
      const file = input.files && input.files[0];
      input.value = '';   // choosing the same file again still fires change
      if (!file) return;
      this.logoErr[grp.id] = '';
      const allowed = String(f.accept || '').split(',');
      if (!allowed.includes(file.type)) {
        this.logoErr[grp.id] = 'Use a PNG, JPG, WebP or SVG image.';
        return;
      }
      if (file.size > (f.max_kb || 1024) * 1024) {
        this.logoErr[grp.id] = `The logo is ${(file.size / 1024 / 1024).toFixed(1)} MB. Use one of ${(f.max_kb || 1024) / 1024} MB or less.`;
        return;
      }
      const reader = new FileReader();
      reader.onload = () => { this.form[grp.id][f.key] = reader.result; this.logoName[grp.id] = file.name; };
      reader.onerror = () => { this.logoErr[grp.id] = 'Could not read that file. Try another one.'; };
      reader.readAsDataURL(file);
    },
    expandAll(open) {
      this.openGw = flags(gateways.map((g) => g.id), open);
      this.openGrp = flags(groupIds, true);
    },
    reset() {
      // Back to the defaults in the form; saved secret keys stay unless removed, and nothing is stored until Save.
      const keep = this.form;
      this.form = defaults();
      fieldsOf((grp, f) => { if (f.type === 'secret') this.form[grp.id][f.key] = ''; });
      this.logoErr = flags(groupIds, ''); this.logoName = flags(groupIds, '');
      kleverToast('Form reset to the defaults. Click Save Config to keep it.');
      return keep;
    },
    firstError() {
      for (const g of gateways) for (const grp of g.groups) for (const f of grp.fields) {
        if (this.visible(g, grp, f) && this.error(grp, f)) return `${g.name} > ${f.label}: ${this.error(grp, f)}`;
      }
      return '';
    },
    async save() {
      const problem = this.firstError();
      if (problem) { kleverToast(problem, true); return; }
      this.saving = true;
      try {
        const res = await fetch(API, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': kleverCsrfToken() },
          body: JSON.stringify({ values: this.form, clear: this.clear }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) throw new Error(data.error || `Could not save (HTTP ${res.status}).`);
        this.apply(data.values);
        kleverToast(data.message || 'Saved.');
      } catch (err) {
        kleverToast(err.message, true);
      } finally {
        this.saving = false;
      }
    },
  };
}
