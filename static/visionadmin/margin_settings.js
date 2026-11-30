// static/visionadmin/margin_settings.js - Klever Settings > Margin Config controller

document.addEventListener('DOMContentLoaded', function () {
  const marginInput = document.getElementById('margin_percent');
  const marginError = document.getElementById('margin-error');
  const btnSave = document.getElementById('btn-save-margin');
  const examplePrice = document.getElementById('example_price');

  const MIN = 0;
  const MAX = 500;

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function showToast(message, isError = false) {
    const toast = document.getElementById('va-toast');
    if (!toast) return;
    toast.textContent = message;
    toast.className = `fixed bottom-5 right-5 z-50 transform transition-all duration-300 translate-y-0 opacity-100 flex items-center gap-3 px-4 py-3 rounded-2xl shadow-xl border text-sm font-semibold ${
      isError ? 'bg-rose-50 border-rose-200 text-rose-800' : 'bg-blue-50 border-blue-200 text-blue-800'
    }`;
    setTimeout(() => {
      toast.className = 'fixed bottom-5 right-5 z-50 transform transition-all duration-300 translate-y-20 opacity-0 pointer-events-none flex items-center gap-3 px-4 py-3 rounded-2xl shadow-xl border text-sm font-semibold';
    }, 4000);
  }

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
      showToast('Could not load margin settings.', true);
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
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrfToken() },
        body: JSON.stringify({ margin_percent: margin })
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.success) {
        marginInput.value = data.settings.margin_percent;
        updateExample();
        showToast(data.message || 'Margin settings saved.');
      } else {
        throw new Error(data.error || 'Failed to save margin settings.');
      }
    } catch (err) {
      console.error('Save error:', err);
      showToast(err.message || 'Error saving margin settings.', true);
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
