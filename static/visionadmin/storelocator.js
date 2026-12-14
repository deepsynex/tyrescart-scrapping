/**
 * static/visionadmin/storelocator.js
 * Store Locator & Fitment Centers management controller for VisionAdmin
 */

function visionStoreLocatorApp() {
  return {
    items: [],
    metrics: { total: 0, active: 0, inactive: 0, trash: 0 },
    cities: [],
    loading: false,
    activeTab: 'active', // 'active' | 'trash'
    isTrash: 0,

    searchQuery: '',
    selectedCity: 'all',
    statusFilter: 'all',
    sourceFilter: 'all',   // all | tyrescart (Installer Sync) | own

    currentPage: 1,
    perPage: 20,
    totalItems: 0,
    totalPages: 1,

    // Installer Sync (Sync from Tyrescart): pick = Tyrescart ids to create / update, disable = our ids to disable
    sync: { open: false, loading: false, importing: false, error: '', data: null, pick: [], disable: [] },

    initData() {
      this.loadData(1);
    },

    openSync() {
      this.sync.open = true;
      this.fetchSync();
    },

    async fetchSync() {
      Object.assign(this.sync, { loading: true, error: '', data: null, pick: [], disable: [] });
      try {
        const res = await fetch('/visionadmin/api/storelocator/sync/preview');
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Could not fetch from Tyrescart.');
        this.sync.data = data;
        // everything ticked by default, like Product Sync
        this.sync.pick = [...data.new, ...data.update].map(r => r.tyrescart_id);
        this.sync.disable = data.missing.map(r => r.id);
      } catch (e) {
        this.sync.error = e.message || 'Network error while fetching from Tyrescart.';
      } finally {
        this.sync.loading = false;
      }
    },

    _syncIds(group) {
      const rows = (this.sync.data && this.sync.data[group]) || [];
      return rows.map(r => group === 'missing' ? r.id : r.tyrescart_id);
    },

    allTicked(group) {
      const ids = this._syncIds(group), list = group === 'missing' ? this.sync.disable : this.sync.pick;
      return ids.length > 0 && ids.every(id => list.includes(id));
    },

    tickAll(group, on) {
      const ids = this._syncIds(group), key = group === 'missing' ? 'disable' : 'pick';
      const rest = this.sync[key].filter(id => !ids.includes(id));
      this.sync[key] = on ? rest.concat(ids) : rest;
    },

    syncedAgo(s) {
      if (s === null || s === undefined) return 'never';
      if (s < 60) return 'just now';
      if (s < 3600) return Math.floor(s / 60) + ' min ago';
      if (s < 86400) return Math.floor(s / 3600) + ' h ago';
      return Math.floor(s / 86400) + ' days ago';
    },

    short(text) {
      text = String(text ?? '');
      return text.length > 140 ? text.slice(0, 140) + '…' : text;
    },

    async importSync() {
      this.sync.importing = true;
      try {
        const res = await fetch('/visionadmin/api/storelocator/sync/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json',
                     'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '' },
          body: JSON.stringify({ tyrescart_ids: this.sync.pick, disable_ids: this.sync.disable })
        });
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Import failed.');
        this.showToast(data.message, 'success');
        this.loadData(1);
        await this.fetchSync();
      } catch (e) {
        this.showToast(e.message || 'Network error during import.', 'error');
      } finally {
        this.sync.importing = false;
      }
    },

    async loadData(page = 1) {
      this.loading = true;
      this.currentPage = page;

      try {
        const params = new URLSearchParams({
          page: this.currentPage,
          per_page: this.perPage,
          trash: this.isTrash ? '1' : '0'
        });

        if (this.searchQuery && this.searchQuery.trim()) {
          params.append('query', this.searchQuery.trim());
        }
        if (this.selectedCity && this.selectedCity !== 'all') {
          params.append('city', this.selectedCity);
        }
        if (this.statusFilter !== 'all') {
          params.append('status', this.statusFilter);
        }
        if (this.sourceFilter !== 'all') {
          params.append('source', this.sourceFilter);
        }

        const res = await fetch(`/visionadmin/api/storelocator?${params.toString()}`);
        const data = await res.json();

        if (data.success || data.items) {
          this.items = data.items || [];
          this.totalItems = data.total || 0;
          this.totalPages = data.total_pages || 1;
          if (data.metrics) {
            this.metrics = data.metrics;
          }
          if (data.cities && Array.isArray(data.cities)) {
            this.cities = data.cities;
          }
        } else {
          this.showToast(data.error || 'Failed to load store locations.', 'error');
        }
      } catch (err) {
        console.error('Error fetching store locations:', err);
        this.showToast('Network error while loading store locations.', 'error');
      } finally {
        this.loading = false;
      }
    },

    resetFilters() {
      this.searchQuery = '';
      this.selectedCity = 'all';
      this.statusFilter = 'all';
      this.loadData(1);
    },

    async toggleStatus(item) {
      const nextStatus = item.status ? 0 : 1;
      const originalStatus = item.status;
      item.status = nextStatus; // optimistic UI

      try {
        const res = await fetch(`/visionadmin/api/storelocator/${item.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: nextStatus })
        });
        const data = await res.json();
        if (data.success) {
          this.showToast(nextStatus ? `Store "${item.name}" enabled.` : `Store "${item.name}" disabled.`, 'success');
          // refresh metrics
          if (this.metrics) {
            if (nextStatus) {
              this.metrics.active++;
              this.metrics.inactive = Math.max(0, this.metrics.inactive - 1);
            } else {
              this.metrics.inactive++;
              this.metrics.active = Math.max(0, this.metrics.active - 1);
            }
          }
        } else {
          item.status = originalStatus;
          this.showToast(data.error || 'Failed to update status.', 'error');
        }
      } catch (err) {
        item.status = originalStatus;
        this.showToast('Network error updating status.', 'error');
      }
    },

    async moveToTrash(item) {
      if (!confirm(`Are you sure you want to move "${item.name}" to trash?`)) {
        return;
      }

      try {
        const res = await fetch(`/visionadmin/api/storelocator/${item.id}`, {
          method: 'DELETE'
        });
        const data = await res.json();
        if (data.success) {
          this.showToast(data.message || 'Store moved to trash.', 'success');
          this.loadData(this.currentPage);
        } else {
          this.showToast(data.error || 'Failed to move store to trash.', 'error');
        }
      } catch (err) {
        this.showToast('Network error deleting store.', 'error');
      }
    },

    async restoreItem(item) {
      try {
        const res = await fetch(`/visionadmin/api/storelocator/${item.id}/restore`, {
          method: 'POST'
        });
        const data = await res.json();
        if (data.success) {
          this.showToast(data.message || 'Store restored successfully.', 'success');
          this.loadData(this.currentPage);
        } else {
          this.showToast(data.error || 'Failed to restore store.', 'error');
        }
      } catch (err) {
        this.showToast('Network error restoring store.', 'error');
      }
    },

    async purgeItem(item) {
      if (!confirm(`Permanently delete "${item.name}"? This action CANNOT be undone.`)) {
        return;
      }

      try {
        const res = await fetch(`/visionadmin/api/storelocator/${item.id}?purge=1`, {
          method: 'DELETE'
        });
        const data = await res.json();
        if (data.success) {
          this.showToast(data.message || 'Store permanently deleted.', 'success');
          this.loadData(this.currentPage);
        } else {
          this.showToast(data.error || 'Failed to permanently delete store.', 'error');
        }
      } catch (err) {
        this.showToast('Network error purging store.', 'error');
      }
    },

    showToast(message, type = 'info') {
      if (window.AdminShared && window.AdminShared.showToast) {
        window.AdminShared.showToast(message, type);
      } else if (window.showToast) {
        window.showToast(message, type);
      } else {
        alert(message);
      }
    }
  };
}
