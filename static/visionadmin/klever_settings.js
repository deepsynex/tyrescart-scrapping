// static/visionadmin/klever_settings.js - every Klever Settings page in one file:
//   Blog Config (templates/visionadmin/settings.html)            -> runs when #reviewer-settings-form is on the page
//   Margin Config (templates/visionadmin/margin_settings.html)   -> runs when #margin_percent is on the page
//   Auto Product Sync (templates/visionadmin/auto_sync_settings.html) -> autoSyncPage(), an Alpine component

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

// ===================== Auto Product Sync =====================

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
