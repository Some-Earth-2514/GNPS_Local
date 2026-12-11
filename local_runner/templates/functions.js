/* ── Theme ───────────────────────────────────────────────────────────────── */
(function () {
  const saved = localStorage.getItem('gnps-theme') || 'dark';
  document.documentElement.setAttribute('data-theme', saved);
  document.addEventListener('DOMContentLoaded', function () {
    const btn = document.getElementById('theme-toggle');
    if (btn) btn.textContent = saved === 'dark' ? 'LIGHT' : 'DARK';
  });
})();

function toggleTheme() {
  const root    = document.documentElement;
  const current = root.getAttribute('data-theme') || 'dark';
  const next    = current === 'dark' ? 'light' : 'dark';
  root.setAttribute('data-theme', next);
  localStorage.setItem('gnps-theme', next);
  const btn = document.getElementById('theme-toggle');
  if (btn) btn.textContent = next === 'dark' ? 'LIGHT' : 'DARK';
  if (typeof window._onThemeChange === 'function') window._onThemeChange(next);
}

/* ── HTML escaping ───────────────────────────────────────────────────────── */

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/* ── Notification History (persisted in localStorage) ────────────────────── */
const NOTIF_STORAGE_KEY = 'gnps-notif-history';
const NOTIF_MAX = 50;

function _loadNotifHistory() {
  try { return JSON.parse(localStorage.getItem(NOTIF_STORAGE_KEY) || '[]'); }
  catch { return []; }
}

function _saveNotifHistory(history) {
  try { localStorage.setItem(NOTIF_STORAGE_KEY, JSON.stringify(history)); }
  catch {}
}

function _pushNotifHistory(title, message, type) {
  const history = _loadNotifHistory();
  history.unshift({ title, message, type, time: Date.now(), unread: true });
  if (history.length > NOTIF_MAX) history.length = NOTIF_MAX;
  _saveNotifHistory(history);
  _renderNotifPanel();
  _updateNotifBadge();
}

function _fmtNotifTime(ts) {
  const diff = Math.floor((Date.now() - ts) / 1000);
  if (diff < 60)   return 'just now';
  if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
  if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
  return new Date(ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function _renderNotifPanel() {
  const listEl  = document.getElementById('notif-list');
  const emptyEl = document.getElementById('notif-empty');
  if (!listEl) return;

  const history = _loadNotifHistory();
  if (!history.length) {
    if (emptyEl) emptyEl.style.display = 'block';
    // Remove any existing items
    listEl.querySelectorAll('.notif-item').forEach(el => el.remove());
    return;
  }
  if (emptyEl) emptyEl.style.display = 'none';

  // Rebuild list
  listEl.querySelectorAll('.notif-item').forEach(el => el.remove());
  const icons = { success: '✓', warning: '⚠', error: '✕', info: 'ℹ' };
  history.forEach(n => {
    const item = document.createElement('div');
    item.className = 'notif-item' + (n.unread ? ' unread' : '');
    item.innerHTML = `
      <span class="notif-item-icon ${n.type}">${icons[n.type] || 'ℹ'}</span>
      <div class="notif-item-body">
        <div class="notif-item-title">${escapeHtml(n.title)}</div>
        <div class="notif-item-message">${escapeHtml(n.message)}</div>
      </div>
      <span class="notif-item-time">${_fmtNotifTime(n.time)}</span>
    `;
    listEl.appendChild(item);
  });
}

function _updateNotifBadge() {
  const badge = document.getElementById('notif-badge');
  if (!badge) return;
  const unread = _loadNotifHistory().filter(n => n.unread).length;
  if (unread > 0) {
    badge.textContent = unread > 9 ? '9+' : unread;
    badge.style.display = 'flex';
  } else {
    badge.style.display = 'none';
  }
}

function _markAllRead() {
  const history = _loadNotifHistory().map(n => ({ ...n, unread: false }));
  _saveNotifHistory(history);
  _updateNotifBadge();
  // Remove unread highlight without full re-render
  document.querySelectorAll('.notif-item.unread').forEach(el => el.classList.remove('unread'));
}

function toggleNotifPanel(e) {
  e.stopPropagation();
  const panel = document.getElementById('notif-panel');
  if (!panel) return;
  const isOpen = panel.style.display !== 'none';
  panel.style.display = isOpen ? 'none' : 'block';
  if (!isOpen) {
    _renderNotifPanel();
    _markAllRead();
  }
}

function clearAllNotifications() {
  _saveNotifHistory([]);
  _renderNotifPanel();
  _updateNotifBadge();
}

// Close panel when clicking outside
document.addEventListener('click', e => {
  const wrap = document.getElementById('notif-bell-wrap');
  if (wrap && !wrap.contains(e.target)) {
    const panel = document.getElementById('notif-panel');
    if (panel) panel.style.display = 'none';
  }
});

/* ── Global Notification Toast ───────────────────────────────────────────── */
let _notifAutoDismissTimer = null;

function showGlobalNotification(title, message, type = 'info', duration = 6000) {
  // Only record terminal states (success/error) — skip transient warning toasts
  if (type === 'success' || type === 'error') {
    _pushNotifHistory(title, message, type);
  }

  const notifEl = document.getElementById('global-notification');
  if (!notifEl) return;
  const content = notifEl.querySelector('.notification-content');
  const titleEl = document.getElementById('notification-title');
  const msgEl   = document.getElementById('notification-message');
  const iconEl  = document.getElementById('notification-icon');
  if (!content || !titleEl || !msgEl || !iconEl) return;

  if (_notifAutoDismissTimer) {
    clearTimeout(_notifAutoDismissTimer);
    _notifAutoDismissTimer = null;
  }

  titleEl.textContent = title;
  msgEl.textContent   = message;

  content.className = 'notification-content';
  if (type === 'success') {
    content.classList.add('success');
    iconEl.textContent = '✓';
  } else if (type === 'warning') {
    content.classList.add('warning');
    iconEl.textContent = '⚠';
  } else if (type === 'error') {
    content.classList.add('error');
    iconEl.textContent = '✕';
  } else {
    iconEl.textContent = 'ℹ';
  }

  notifEl.style.display = 'block';

  if (duration > 0) {
    _notifAutoDismissTimer = setTimeout(() => {
      notifEl.style.display = 'none';
      _notifAutoDismissTimer = null;
    }, duration);
  }
}

function closeGlobalNotification() {
  const notifEl = document.getElementById('global-notification');
  if (notifEl) notifEl.style.display = 'none';
  if (_notifAutoDismissTimer) {
    clearTimeout(_notifAutoDismissTimer);
    _notifAutoDismissTimer = null;
  }
}

/* ── Upload Task Background Poller ───────────────────────────────────────── */
let _globalUploadPollTimer = null;

function _pollUploadTaskGlobal(taskId) {
  if (_globalUploadPollTimer) clearTimeout(_globalUploadPollTimer);

  fetch(`/api/libraries/index-status/${taskId}`)
    .then(r => r.ok ? r.json() : null)
    .then(d => {
      if (!d) {
        _globalUploadPollTimer = setTimeout(() => _pollUploadTaskGlobal(taskId), 3000);
        return;
      }
      if (d.status === 'queued' || d.status === 'building') {
        showGlobalNotification(
          d.status === 'building' ? 'Building Indexes…' : 'Indexing Queued',
          `Processing ${d.files ? d.files.length : '?'} library file(s) in background`,
          'warning',
          0
        );
        _globalUploadPollTimer = setTimeout(() => _pollUploadTaskGlobal(taskId), 3000);
      } else if (d.status === 'done') {
        showGlobalNotification(
          'Libraries Indexed',
          `Successfully built indexes for ${d.files ? d.files.length : '?'} library file(s)`,
          'success',
          8000
        );
        sessionStorage.removeItem('gnps-current-upload-task');
      } else {
        showGlobalNotification(
          'Indexing Failed',
          d.error || 'Unknown error during indexing. Please retry the upload.',
          'error',
          0
        );
        sessionStorage.removeItem('gnps-current-upload-task');
      }
    })
    .catch(() => {
      _globalUploadPollTimer = setTimeout(() => _pollUploadTaskGlobal(taskId), 3000);
    });
}

function checkAndShowUploadNotification() {
  const taskId = sessionStorage.getItem('gnps-current-upload-task');
  if (!taskId) return;
  _pollUploadTaskGlobal(taskId);
}

document.addEventListener('DOMContentLoaded', () => {
  _updateNotifBadge();
  checkAndShowUploadNotification();
});

/* ── File-drop zones ─────────────────────────────────────────────────────── */
function _initDropZone(zone) {
  const input       = zone.querySelector('input[type=file]');
  const placeholder = zone.querySelector('.file-placeholder');
  const fileList    = zone.querySelector('.file-list');
  if (!input) return;

  zone.addEventListener('click', e => {
    if (e.target === input) return;
    input.click();
  });

  zone.addEventListener('dragover', e => {
    e.preventDefault();
    zone.classList.add('drag-over');
  });

  zone.addEventListener('dragleave', e => {
    if (!zone.contains(e.relatedTarget)) zone.classList.remove('drag-over');
  });

  zone.addEventListener('drop', e => {
    e.preventDefault();
    zone.classList.remove('drag-over');
    const dt = new DataTransfer();
    Array.from(e.dataTransfer.files).forEach(f => dt.items.add(f));
    input.files = dt.files;
    input.dispatchEvent(new Event('change'));
  });

  input.addEventListener('change', () => {
    const files = Array.from(input.files);
    if (placeholder) placeholder.style.display = files.length ? 'none' : 'block';
    if (fileList) {
      fileList.style.display = files.length ? 'block' : 'none';
      fileList.innerHTML     = files.map(f => `<div>${escapeHtml(f.name)}</div>`).join('');
    }
  });
}

document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.file-drop').forEach(_initDropZone);
});

/* ── MCN form helpers (submit_molecular_networking, submit_fbmn) ─────────── */

/**
 * Clamp an <input type=number> to its own min/max attributes.
 */
function clampInput(input) {
  const min = input.min !== '' ? parseFloat(input.min) : -Infinity;
  const max = input.max !== '' ? parseFloat(input.max) : Infinity;
  const val = parseFloat(input.value);
  if (isNaN(val)) return;
  if (val < min) input.value = min;
  if (val > max) input.value = max;
}

/**
 * Wire live clamping to an input while MCN is enabled.
 * mcnSelectEl — the <select name="MOLECULAR_COMMUNITY_NETWORKING"> element
 */
function attachMCNClamping(input, mcnSelectEl) {
  input.addEventListener('input', () => {
    if (mcnSelectEl.value === '1') clampInput(input);
  });
}

/**
 * Apply or revert MCN-specific constraints on the networking parameters.
 *
 * scoreInput    — <input name="SCORE_THRESHOLD">
 * topkInput     — <input name="TOPK">
 * maxCompInput  — <input name="MAX_COMPONENT_SIZE">
 * mcnSelectEl   — <select name="MOLECULAR_COMMUNITY_NETWORKING">
 * hintEl        — optional element to show/hide as MCN hint
 * sigmoidParams — optional element to show/hide sigmoid params (FBMN only)
 */
function updateMCNSettings(scoreInput, topkInput, maxCompInput, mcnSelectEl, hintEl, sigmoidParams) {
  const enabled = mcnSelectEl.value === '1';

  if (hintEl)        hintEl.style.display        = enabled ? 'block' : 'none';
  if (sigmoidParams) sigmoidParams.style.display  = enabled ? 'grid'  : 'none';

  if (enabled) {
    scoreInput.value    = 0.1;
    scoreInput.min      = 0;
    scoreInput.max      = 0.1;
    scoreInput.step     = 0.01;

    topkInput.value     = 100;
    topkInput.min       = 100;
    topkInput.max       = 10000;

    maxCompInput.value           = 0;
    maxCompInput.readOnly        = true;
    maxCompInput.style.opacity   = 0.5;

    clampInput(scoreInput);
    clampInput(topkInput);
  } else {
    scoreInput.value    = 0.7;
    scoreInput.min      = 0;
    scoreInput.max      = 1;

    topkInput.value     = 10;
    topkInput.min       = 1;
    topkInput.max       = '';

    maxCompInput.readOnly        = false;
    maxCompInput.style.opacity   = 1;
    maxCompInput.value           = 100;
  }
}

/**
 * Enforce MCN constraints at submit time (call before FormData is read).
 */
function enforceMCNOnSubmit(scoreInput, topkInput, maxCompInput, mcnSelectEl) {
  if (mcnSelectEl.value === '1') {
    clampInput(scoreInput);
    clampInput(topkInput);
    maxCompInput.value = 0;
  }
}

/* ── Duration formatting ─────────────────────────────────────────────────── */
function formatDuration(startIso, endIso) {
  if (!startIso) return '—';
  const start    = new Date(startIso);
  const end      = endIso ? new Date(endIso) : new Date();
  const totalSec = Math.floor((end - start) / 1000);
  if (totalSec < 0) return '—';
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, '0')}s`;
  return `${s}s`;
}

/** Format seconds into a short human string (1.2s, 3.4m, 1.1h). */
function fmtDur(s) {
  if (s >= 3600) return (s / 3600).toFixed(1) + 'h';
  if (s >= 60)   return (s / 60).toFixed(1)   + 'm';
  return s.toFixed(1) + 's';
}

/* ── CSS variable helper ─────────────────────────────────────────────────── */
function getCssVar(v) {
  return getComputedStyle(document.documentElement).getPropertyValue(v).trim();
}

/* ── Byte formatting ─────────────────────────────────────────────────────── */
function formatBytes(bytes) {
  if (bytes >= 1e12) return (bytes / 1e12).toFixed(1) + ' TB';
  if (bytes >= 1e9)  return (bytes / 1e9).toFixed(1)  + ' GB';
  if (bytes >= 1e6)  return (bytes / 1e6).toFixed(1)  + ' MB';
  return (bytes / 1e3).toFixed(1) + ' KB';
}

/* ── Step-track mapping (job.html + settings.html) ───────────────────────── */
const STEP_TRACKS = [
  { match: /metadata_merge|input_validation/i,                                                 cssVar: '--t-metadata',   label: 'Metadata'        },
  { match: /reformat_quant|filter_spectra/i,                                                   cssVar: '--t-spectra',    label: 'Spectra'         },
  { match: /prep_networking_params|networking_pairs|merge_pairs|filter_edges/i,                cssVar: '--t-networking', label: 'Networking'      },
  { match: /library_search_prep|library_search|merge_libsearch|libsearch_db_annot/i,           cssVar: '--t-library',    label: 'Library'         },
  { match: /clusterinfosummary_for_featurenetworks|network_edges_display|enrich_clusterinfo/i, cssVar: '--t-cluster',    label: 'Cluster & Edges' },
  { match: /graphml|convert_graph|mcn/i,                                                       cssVar: '--t-graphml',    label: 'GraphML / MCN'   },
];

function stepTrack(stepName) {
  for (const t of STEP_TRACKS) {
    if (t.match.test(stepName)) return t;
  }
  return { cssVar: '--t-other', label: 'Other' };
}

/* ── Timing bar renderer ─────────────────────────────────────────────────── */
/**
 * Render a stacked timing bar + legend.
 *
 * timings   — array of { step, duration_s, status }
 * barEl     — the bar container element
 * legendEl  — the legend container element
 * totalEl   — element to write "Total: Xs" into (nullable)
 * tipEl     — tooltip element (nullable — creates one if absent)
 */
function renderTimingBar(timings, barEl, legendEl, totalEl, tipEl) {
  if (!barEl || !timings.length) return;

  const total = timings.reduce((s, t) => s + t.duration_s, 0);
  if (totalEl) totalEl.textContent = `Total: ${fmtDur(total)}`;

  const seenLabels = new Set();
  const legendItems = [];

  barEl.innerHTML = '';

  timings.forEach(t => {
    const track = stepTrack(t.step);
    const pct   = total > 0 ? (t.duration_s / total) * 100 : 0;
    const color = getCssVar(track.cssVar);

    const seg = document.createElement('div');
    seg.style.cssText = [
      `width:${pct}%`,
      `background:${color}`,
      `min-width:${pct > 0 ? '3px' : '0'}`,
      'cursor:pointer',
      'transition:filter 0.15s',
      t.status !== 'ok'
        ? 'background-image:repeating-linear-gradient(45deg,rgba(0,0,0,0.15) 0px,rgba(0,0,0,0.15) 4px,transparent 4px,transparent 8px)'
        : '',
    ].filter(Boolean).join(';');

    seg.addEventListener('mouseenter', e => {
      seg.style.filter = 'brightness(1.25)';
      if (tipEl) {
        tipEl.style.display = 'block';
        tipEl.innerHTML = `
          <div style="font-weight:600;margin-bottom:4px;word-break:break-all;overflow-wrap:break-word;line-height:1.4;">${escapeHtml(t.step)}</div>
          <div style="color:var(--muted);">${track.label}</div>
          <div style="margin-top:6px;">${fmtDur(t.duration_s)}</div>
          <div style="color:${t.status === 'ok' ? 'var(--success)' : 'var(--danger)'};font-size:10px;margin-top:2px;">${t.status.toUpperCase()}</div>
        `;
      }
    });
    seg.addEventListener('mousemove', e => {
      if (tipEl) {
        tipEl.style.left = (e.clientX + 12) + 'px';
        tipEl.style.top  = (e.clientY - 8)  + 'px';
      }
    });
    seg.addEventListener('mouseleave', () => {
      seg.style.filter = '';
      if (tipEl) tipEl.style.display = 'none';
    });

    barEl.appendChild(seg);

    if (!seenLabels.has(track.label)) {
      seenLabels.add(track.label);
      legendItems.push({ label: track.label, cssVar: track.cssVar });
    }
  });

  if (legendEl) {
    legendEl.innerHTML = legendItems.map(item => `
      <span style="display:flex;align-items:center;gap:5px;">
        <span style="width:10px;height:10px;border-radius:2px;background:${getCssVar(item.cssVar)};flex-shrink:0;"></span>
        ${item.label}
      </span>
    `).join('');
  }
}

/* ── Generic form submit handler ─────────────────────────────────────────── */
/**
 * Wire up a standard workflow submission form.
 *
 * formId      — id of the <form>
 * submitBtnId — id of the submit button
 * statusId    — id of the status <span>
 * apiEndpoint — POST URL, e.g. '/api/submit/fbmn'
 * preSubmit   — optional function() called before FormData is built
 */
function wireSubmitForm(formId, submitBtnId, statusId, apiEndpoint, preSubmit) {
  const form   = document.getElementById(formId);
  const btn    = document.getElementById(submitBtnId);
  const status = document.getElementById(statusId);
  if (!form) return;

  form.addEventListener('submit', async e => {
    e.preventDefault();
    btn.disabled    = true;
    btn.textContent = 'Submitting…';
    if (status) status.textContent = '';

    if (typeof preSubmit === 'function') preSubmit();
    if (typeof window._cloneBeforeSubmit === 'function') window._cloneBeforeSubmit(form);

    const data = new FormData(form);
    for  (const key of new Set(data.keys())) {
      const vals = data.getAll(key);
      if (vals.every(v => v instanceof File && v.name === '' && v.size === 0)) data.delete(key);
    }
    try {
      const r = await fetch(apiEndpoint, { method: 'POST', body: data });
      const d = await r.json();
      if (r.ok) {
        window.location.href = `/job/${d.job_id}`;
      } else {
        if (status) status.textContent = d.detail || 'Submission failed';
        btn.disabled    = false;
        btn.textContent = 'Submit Job';
      }
    } catch (err) {
      if (status) status.textContent = 'Network error: ' + err.message;
      btn.disabled    = false;
      btn.textContent = 'Submit Job';
    }
  });
}

function _setPrefillValue(form, key, value) {
  const el = form.elements[key];
  // Skip unknown keys, multi-control names (RadioNodeList), files and hidden fields
  if (!el || !el.tagName || el.type === 'file' || el.type === 'hidden') return false;
  if (el.type === 'checkbox') {
    el.checked = ['1', 'true', 'on', 'yes'].includes(String(value).toLowerCase());
    return true;
  }
  if (el.tagName === 'SELECT' && !Array.from(el.options).some(o => o.value === value)) return false;
  el.value = value;
  return true;
}

function _renderCloneBanner(form, prefill) {
  const banner = document.createElement('div');
  banner.className = 'clone-banner';
  const label = prefill.source_name
    ? `${escapeHtml(prefill.source_name)} (${escapeHtml(prefill.source_id)})`
    : escapeHtml(prefill.source_id);
  banner.innerHTML = `Cloned from job <a href="/job/${encodeURIComponent(prefill.source_id)}">${label}</a>` +
    ` - adjust anything below, then submit as a new job.`;
  form.parentNode.insertBefore(banner, form);
}

function _initKeptFiles(form, prefill) {
  const byField = {};
  (prefill.inputs || []).forEach(f => { (byField[f.field] = byField[f.field] || []).push(f); });
  const kept = new Set();
  const keptNote = `Kept from job ${escapeHtml(prefill.source_id)} · click the box to choose replacements`;

  Object.entries(byField).forEach(([field, files]) => {
    const input = form.querySelector(`input[type=file][name="${field}"]`);
    const zone = input && input.closest('.file-drop');
    if (!zone) return;
    kept.add(field);

    const placeholder = zone.querySelector('.file-placeholder');
    const box = document.createElement('div');
    box.className = 'kept-files';
    box.innerHTML = files.map(f => `
      <div class="kept-file-row">
        <span class="kept-file-name">${escapeHtml(f.name)}</span>
        <span class="kept-file-size">${formatBytes(f.size)}</span>
      </div>`).join('') + `
      <div class="kept-files-footer">
        <span class="kept-files-note">${keptNote}</span>
        <button type="button" class="btn btn-ghost btn-sm kept-file-remove">× Remove</button>
      </div>`;
    zone.insertBefore(box, zone.querySelector('.file-list'));
    if (placeholder) placeholder.style.display = 'none';

    const note = box.querySelector('.kept-files-note');
    box.querySelector('.kept-file-remove').addEventListener('click', e => {
      e.stopPropagation();          // don't open the file dialog
      kept.delete(field);
      box.remove();
      if (placeholder && !input.files.length) placeholder.style.display = 'block';
    });

    // Runs after _initDropZone's own change handler
    input.addEventListener('change', () => {
      if (!box.isConnected) return;
      const replacing = input.files.length > 0;
      box.classList.toggle('replaced', replacing);
      note.innerHTML = replacing ? 'Will be replaced by the file(s) below' : keptNote;
      if (placeholder && !replacing) placeholder.style.display = 'none';
    });
  });

  // Called by wireSubmitForm just before FormData is built
  window._cloneBeforeSubmit = f => {
    f.querySelectorAll('input.clone-hidden').forEach(el => el.remove());
    const add = (name, value) => {
      const h = document.createElement('input');
      h.type = 'hidden'; h.name = name; h.value = value; h.className = 'clone-hidden';
      f.appendChild(h);
    };
    add('CLONE_FROM', prefill.source_id);
    kept.forEach(field => {
      const inp = f.querySelector(`input[type=file][name="${field}"]`);
      if (inp && inp.files.length === 0) add('CLONE_KEEP', field);
    });
  };
}

document.addEventListener('DOMContentLoaded', () => {
  const prefill = window.GNPS_PREFILL;
  const form = document.getElementById('submit-form');
  if (!prefill || !form) return;

  _renderCloneBanner(form, prefill);

  // MCN first: its change handler resets score/topK/max-component to defaults,
  // so the cloned values must be applied after it has run.
  const params = prefill.params || {};
  const mcnKey = 'MOLECULAR_COMMUNITY_NETWORKING';
  if (params[mcnKey] !== undefined && _setPrefillValue(form, mcnKey, params[mcnKey])) {
    form.elements[mcnKey].dispatchEvent(new Event('change'));
  }
  Object.entries(params).forEach(([key, value]) => {
    if (key !== mcnKey) _setPrefillValue(form, key, String(value));
  });

  _initKeptFiles(form, prefill);
});

/* ── ISO timestamp → locale string ──────────────────────────────────────── */
function localiseTimestamps(selector) {
  document.querySelectorAll(selector).forEach(el => {
    const iso = el.dataset.iso || el.getAttribute('data-iso');
    if (!iso) return;
    try {
      el.textContent = new Date(iso).toLocaleString(undefined, {
        year: 'numeric', month: 'short', day: 'numeric',
        hour: '2-digit', minute: '2-digit',
      });
    } catch (e) {}
  });
}

/* ═══════════════════════════════════════════════════════════════════════════
   ── Home page ──────────────────────────────────────────────────────────── */

function renderRecentJobs(jobs) {
  const container = document.getElementById('recent-jobs-container');
  const recent = jobs.slice(0, 5);
  if (!recent.length) {
    container.innerHTML = `<div class="card placeholder-card">No jobs yet.</div>`;
    return;
  }
  const rows = recent.map(job => {
    const dur = formatDuration(job.started_at, job.finished_at) || '—';
    const wf  = job.workflow.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
    let createdStr;
    try {
      createdStr = new Date(job.created_at).toLocaleString(undefined, {
        year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
      });
    } catch (e) { createdStr = job.created_at.slice(0, 16); }
    return `<tr>
      <td>${escapeHtml(job.params.JOB_NAME || '—')}</td>
      <td class="mono">${job.id}</td>
      <td>${wf}</td>
      <td><span class="badge badge-${job.status}">${job.status.toUpperCase()}</span></td>
      <td class="muted">${createdStr}</td>
      <td class="muted">${dur}</td>
      <td><a href="/job/${job.id}" class="btn btn-ghost btn-sm">View</a></td>
    </tr>`;
  }).join('');
  container.innerHTML = `<div class="card card-flush">
    <table><thead><tr>
      <th>Job Name</th><th>Job ID</th><th>Workflow</th><th>Status</th><th>Created</th><th>Duration</th><th></th>
    </tr></thead><tbody>${rows}</tbody></table></div>`;
}

document.addEventListener('DOMContentLoaded', function () {
  if (!document.getElementById('recent-jobs-container')) return;
  fetch('/api/jobs')
    .then(r => r.json())
    .then(jobs => {
      jobs.sort((a, b) => b.created_at.localeCompare(a.created_at));
      renderRecentJobs(jobs);
    })
    .catch(() => {
      document.getElementById('recent-jobs-container').innerHTML =
        `<div class="card placeholder-card">Could not load jobs.</div>`;
    });
});

/* ═══════════════════════════════════════════════════════════════════════════
   ── Jobs list (index) ──────────────────────────────────────────────────── */

function filterJobs() {
  const q  = document.getElementById('jobSearch').value.toLowerCase();
  const wf = document.getElementById('workflowFilter').value;
  document.querySelectorAll('#job-table-body tr').forEach(row => {
    const name = row.cells[0].textContent.toLowerCase();
    const id   = row.cells[1].textContent.toLowerCase();
    const matchSearch   = name.includes(q) || id.includes(q);
    const matchWorkflow = wf === 'all' || row.dataset.workflow === wf;
    row.style.display = (matchSearch && matchWorkflow) ? '' : 'none';
  });
}

function updateDurations() {
  document.querySelectorAll('tr[data-job-id]').forEach(row => {
    const cell = row.querySelector('.duration-cell');
    if (!cell || !row.dataset.started) return;
    const status = row.dataset.status;
    if (status === 'running' || status === 'queued') {
      cell.textContent = formatDuration(row.dataset.started, null);
    } else if (row.dataset.finished) {
      cell.textContent = formatDuration(row.dataset.started, row.dataset.finished);
    }
  });
}

function updateJobStatuses(pollTimer, durationTimer) {
  if (document.hidden) return;
  fetch('/api/jobs')
    .then(res => res.json())
    .then(jobs => {
      let activeFound = false;
      jobs.forEach(job => {
        const row = document.querySelector(`tr[data-job-id="${job.id}"]`);
        if (!row) return;
        if (job.status === 'running' || job.status === 'queued') activeFound = true;
        if (row.dataset.status === job.status) return;
        row.dataset.status   = job.status;
        row.dataset.started  = job.started_at  || '';
        row.dataset.finished = job.finished_at || '';
        const badge = row.querySelector('.badge');
        badge.className   = `badge badge-${job.status}`;
        badge.textContent = job.status.toUpperCase();
      });
      if (!activeFound) {
        clearInterval(pollTimer);
        clearInterval(durationTimer);
      }
    })
    .catch(err => console.error('Polling error:', err));
}

document.addEventListener('DOMContentLoaded', function () {
  if (!document.getElementById('job-table-body')) return;
  updateDurations();
  localiseTimestamps('.ts-cell[data-iso]');

  const hasActive = document.querySelectorAll('tr[data-status="running"], tr[data-status="queued"]').length > 0;
  if (hasActive) {
    const durationTimer = setInterval(updateDurations, 1000);
    const pollTimer     = setInterval(() => updateJobStatuses(pollTimer, durationTimer), 5000);
  }
});

/* ═══════════════════════════════════════════════════════════════════════════
   ── Job detail ─────────────────────────────────────────────────────────── */

document.addEventListener('DOMContentLoaded', function () {
  if (!window.GNPS_JOB) return;

  const jobId       = window.GNPS_JOB.id;
  const logEl       = document.getElementById('log-output');
  const badgeEl     = document.getElementById('status-badge');
  const tsEl        = document.getElementById('log-ts');
  const cancelZone  = document.getElementById('cancel-zone');
  const restartZone = document.getElementById('restart-zone');
  let lastFinishedAt = window.GNPS_JOB.finishedAt;
  let _lastTimings   = [];
  let _logTsInterval = null;

  function _renderJobTimingBar(timings) {
    renderTimingBar(
      timings,
      document.getElementById('timing-bar'),
      document.getElementById('timing-legend'),
      document.getElementById('timing-total'),
      document.getElementById('timing-tooltip')
    );
  }

  window._onThemeChange = () => { if (_lastTimings.length) _renderJobTimingBar(_lastTimings); };

  function updateLogTs(status, finishedAt) {
    if (status === 'running' || status === 'queued') {
      tsEl.textContent = new Date().toLocaleTimeString();
    } else if (finishedAt) {
      tsEl.textContent = new Date(finishedAt).toLocaleTimeString();
    }
  }

  async function fetchLog() {
    const r = await fetch(`/api/job/${jobId}/log`);
    const d = await r.json();
    const atBottom = logEl.scrollHeight - logEl.scrollTop <= logEl.clientHeight + 40;
    logEl.textContent = d.log || '(no output yet)';
    if (atBottom) logEl.scrollTop = logEl.scrollHeight;
  }

  async function fetchStatus() {
    const r = await fetch(`/api/job/${jobId}`);
    const d = await r.json();
    badgeEl.textContent = d.status.toUpperCase();
    badgeEl.className   = `badge badge-${d.status}`;
    const isActive = d.status === 'running' || d.status === 'queued';
    cancelZone.style.display  = isActive ? 'block' : 'none';
    restartZone.style.display = isActive ? 'none'  : 'block';
    const deleteBtn = document.getElementById('delete-job-btn');
    if (deleteBtn) deleteBtn.disabled = isActive;
    lastFinishedAt = d.finished_at || '';
    updateLogTs(d.status, lastFinishedAt);
    return isActive;
  }

  window.cancelJob = async function () {
    if (!confirm('Are you sure you want to cancel this job? This will stop all current processing.')) return;
    try {
      const r = await fetch(`/api/job/${jobId}/cancel`, { method: 'POST', headers: { 'Content-Type': 'application/json' } });
      if (r.ok) window.location.reload();
      else { const e = await r.json(); alert('Error cancelling: ' + (e.detail || 'Unknown')); }
    } catch (e) { alert('Network error: ' + e.message); }
  };

  window.restartJob = async function () {
    if (!confirm('Restart this job? This will clear logs and output files.')) return;
    try {
      const r = await fetch(`/api/job/${jobId}/restart`, { method: 'POST' });
      if (r.ok) window.location.reload();
      else { const e = await r.json(); alert('Error restarting: ' + (e.detail || 'Unknown')); }
    } catch (e) { alert('Network error: ' + e.message); }
  };

  window.deleteJob = async function () {
    if (!confirm('Delete this job permanently? Its inputs, outputs and log will be removed. This cannot be undone.')) return;
    try {
      const r = await fetch(`/api/job/${jobId}`, { method: 'DELETE' });
      if (r.ok) window.location.href = '/jobs';
      else { const e = await r.json(); alert('Error deleting: ' + (e.detail || 'Unknown')); }
    } catch (e) { alert('Network error: ' + e.message); }
  };

  async function fetchFiles() {
    const r     = await fetch(`/api/job/${jobId}/files`);
    const files = await r.json();
    const container = document.getElementById('output-files-container');
    if (!container || !files.length) return;
    const dlBtn = document.getElementById('download-all-btn');
    if (dlBtn) dlBtn.classList.add('ready');
    let html = '<table><tbody>';
    files.forEach(f => {
      const kb = (f.size / 1024).toFixed(1);
      html += `<tr>
        <td>${escapeHtml(f.name)}</td>
        <td class="muted file-size-cell">${kb} KB</td>
        <td class="file-dl-cell">
          <a href="/api/job/${jobId}/download/${f.path.split('/').map(encodeURIComponent).join('/')}" class="btn btn-ghost btn-sm">↓</a>
        </td>
      </tr>`;
    });
    html += '</tbody></table>';
    container.innerHTML = html;
  }

  async function fetchTimings() {
    try {
      const r       = await fetch(`/api/job/${jobId}/timings`);
      const timings = await r.json();
      if (timings.length) { _lastTimings = timings; _renderJobTimingBar(timings); }
    } catch (e) {}
  }

  async function poll() {
    await fetchLog();
    const active = await fetchStatus();
    await fetchTimings();
    if (active) {
      if (!_logTsInterval) {
        _logTsInterval = setInterval(() => updateLogTs('running', ''), 1000);
      }
      setTimeout(poll, 2500);
    } else {
      if (_logTsInterval) { clearInterval(_logTsInterval); _logTsInterval = null; }
      await fetchFiles();
    }
  }

  if (document.querySelector('#output-files-container table')) {
    const btn = document.getElementById('download-all-btn');
    if (btn) btn.classList.add('ready');
  }

  localiseTimestamps('#job-created-ts');
  updateLogTs(window.GNPS_JOB.status, window.GNPS_JOB.finishedAt);
  poll();
});

/* ═══════════════════════════════════════════════════════════════════════════
   ── Settings ───────────────────────────────────────────────────────────── */

function switchTab(name) {
  document.querySelectorAll('.settings-tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.settings-pane').forEach(p => p.classList.remove('active'));
  document.getElementById('tab-'  + name).classList.add('active');
  document.getElementById('pane-' + name).classList.add('active');
  if (name === 'performance' && !window._lastAggData) loadAggregate();
  if (name === 'storage') refreshStorageDisplay();
}

//Filenames of the in-flight upload request: their table rows stay locked against delete
let _clientUploadingNames = new Set()

async function uploadLibraries() {
  const fileInput     = document.getElementById('lib-file-input');
  const uploadBtn     = document.getElementById('upload-btn');
  const uploadStatus  = document.getElementById('upload-status');
  const indexProgress = document.getElementById('index-progress');
  const indexMessage  = document.getElementById('index-message');
  const placeholder   = document.querySelector('#lib-drop-zone .file-placeholder'); // Grab the placeholder

  const files = Array.from(fileInput.files);
  if (!files.length) return;

  uploadBtn.disabled    = true;
  uploadBtn.textContent = 'Uploading…';
  uploadStatus.textContent = '';

  const progressWrap = document.getElementById('upload-progress-wrap');
  const progressBar  = document.getElementById('upload-progress-bar');
  const progressLbl  = document.getElementById('upload-progress-label');
  const progressPct  = document.getElementById('upload-progress-pct');

  if (progressWrap) progressWrap.style.display = 'block';
  if (progressBar)  progressBar.style.width    = '0%';
  if (progressPct)  progressPct.textContent    = '0%';
  if (progressLbl)  progressLbl.textContent    = `Uploading ${files.length} library file(s)…`;

  // UI BAND-AID: Show indexing block immediately so the user knows it's queued
  if (indexProgress) {
    indexProgress.style.display = 'block';
    if (indexMessage) {
      indexMessage.style.color = 'var(--muted)';
      indexMessage.innerHTML = '<span class="indexing-pulse" style="background-color: var(--muted); animation: none; opacity: 0.5;"></span> Waiting for upload to finish...';
    }
  }

  const data = new FormData();
  files.forEach(f => data.append('files', f));

  let isIndexing = false;

  // Lock rows for files that are being (over)written by this upload
  _clientUploadingNames = new Set(files.map(f => f.name));
  refreshLibraries().catch(() => {});

  try {
    // XMLHttpRequest (not fetch) because only XHR reports upload progress.
    const totalBytes = files.reduce((s, f) => s + f.size, 0);
    const d = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/libraries/upload');
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        const pct = Math.min(99, Math.round(e.loaded / e.total * 100));
        // Estimate how many files have fully gone out (files are sent in order)
        let acc = 0, done = 0;
        for (const f of files) { acc += f.size; if (e.loaded >= acc) done++; else break; }
        if (progressBar) progressBar.style.width = pct + '%';
        if (progressPct) progressPct.textContent = pct + '%';
        if (progressLbl) progressLbl.textContent =
          `Uploading ${Math.min(done + 1, files.length)}/${files.length} · ${formatBytes(e.loaded)} of ${formatBytes(totalBytes)}`;
      };
      xhr.upload.onload = () => {
        if (progressLbl) progressLbl.textContent = 'Saving on server…';
      };
      xhr.onload = () => {
        let body = {};
        try { body = JSON.parse(xhr.responseText); } catch (_) {}
        if (xhr.status >= 200 && xhr.status < 300) resolve(body);
        else reject(new Error(body.detail || 'Upload submission failed'));
      };
      xhr.onerror = () => reject(new Error('Network error during upload'));
      xhr.send(data);
    });

    if (progressBar) progressBar.style.width = '100%';
    if (progressPct) progressPct.textContent = '100%';
    if (uploadStatus) {
      uploadStatus.style.color = 'var(--success)';
      uploadStatus.textContent = `✓ Uploaded ${d.saved.length} file(s)`;
    }

    if (indexProgress && d.task_id) {
      isIndexing = true;
      if (indexMessage) {
        indexMessage.style.color = 'var(--warning)';
        indexMessage.innerHTML = '<span class="indexing-pulse"></span> <strong>Upload complete</strong> Queueing background indexing engine...';
      }
        if (progressWrap) progressWrap.style.display = 'none';

      watchIndexTask(d.task_id, true);
    }

  } catch (err) {
    if (uploadStatus) {
      uploadStatus.style.color = 'var(--danger)';
      uploadStatus.textContent = 'Upload error: ' + err.message;
    }
    // Hide the fake indexing block if the initial upload crashed
    if (indexProgress) indexProgress.style.display = 'none';
  } finally {
    uploadBtn.disabled = false;
    uploadBtn.textContent = 'Upload';
    
    if (!isIndexing) {
      setTimeout(() => {
        if (progressWrap) progressWrap.style.display = 'none';
      }, 1000);
    }
    
    // Clear out the files and explicitly turn the placeholder text back on
    if (document.getElementById('lib-file-list')) {
      document.getElementById('lib-file-list').innerHTML = '';
      if (placeholder) placeholder.style.display = 'block';
    }
    fileInput.value = '';
    
    _clientUploadingNames = new Set();
    await refreshLibraries();
  }
}

/* — Library index build progress ──────────────────────────────────────── */
let _indexWatchTimer = null;

function _setIndexProgress(pct, label) {
  const wrap   = document.getElementById('index-progress');
  const bar    = document.getElementById('index-progress-bar');
  const pctEl  = document.getElementById('index-progress-pct');
  const lbl    = document.getElementById('index-progress-label');
  if (wrap)  wrap.style.display = 'block';
  if (bar)   bar.style.width    = pct + '%';
  if (pctEl) pctEl.textContent  = pct + '%';
  if (lbl && label) lbl.textContent = label;
}

function _indexBadgeHtml(state) {
  if (state === 'uploading') return '<span class="idx-badge building"><span class="indexing-pulse"></span>Uploading…</span>';
  if (state === 'ready')    return '<span class="idx-badge ready">✓ Indexed</span>';
  if (state === 'building') return '<span class="idx-badge building"><span class="indexing-pulse"></span>Building…</span>';
  return '<span class="idx-badge missing">Not indexed</span>';
}

/* Poll a background index task: drives the progress bar and refreshes per-library badges.
   notify: show a global toast on completion (false when resuming after navigation). */
function watchIndexTask(taskId, notify = false) {
  sessionStorage.setItem('gnps-current-upload-task', taskId);
  if (_indexWatchTimer) clearTimeout(_indexWatchTimer);
  const indexProgress = document.getElementById('index-progress');
  const indexMessage  = document.getElementById('index-message');
  let lastIndexed = -1;

  const check = async () => {
    try {
      const sr = await fetch(`/api/libraries/index-status/${taskId}`);
      if (!sr.ok) { _indexWatchTimer = setTimeout(check, 2000); return; }
      const sd      = await sr.json();
      const total   = sd.files ? sd.files.length : 0;
      const indexed = sd.indexed || 0;
      const pct     = total ? Math.round(indexed / total * 100) : 0;

      if (sd.status === 'queued' || sd.status === 'building') {
        if (indexMessage) {
          indexMessage.style.color = 'var(--warning)';
          indexMessage.innerHTML = sd.status === 'building'
            ? '<span class="indexing-pulse"></span> Building database indexes... (this may take a few minutes)'
            : '<span class="indexing-pulse"></span> Task queued in thread worker pool...';
        }
        _setIndexProgress(pct, sd.status === 'building' ? `Building indexes... ${indexed}/${total}` : 'Queued...');
        if (indexed !== lastIndexed) {
          lastIndexed = indexed;
          await refreshLibraries();
        }
        _indexWatchTimer = setTimeout(check, 2000);
      } else if (sd.status === 'done') {
        _setIndexProgress(100, `Indexes built ${total}/${total}`);
        if (indexMessage) {
          indexMessage.innerHTML = '✓ Indexes built successfully!';
          indexMessage.style.color = 'var(--success)';
        }
        if (notify) {
          showGlobalNotification('Libraries Indexed', `Successfully built indexes for ${total} file(s)`, 'success', 7000);
        }
        setTimeout(() => { if (indexProgress) indexProgress.style.display = 'none'; }, 4000);
        sessionStorage.removeItem('gnps-current-upload-task');
        await refreshLibraries();
      } else {
        if (indexMessage) {
          indexMessage.textContent = `Indexing failed: ${sd.error || 'Task context lost.'}`;
          indexMessage.style.color = 'var(--danger)';
        }
        if (notify) {
          showGlobalNotification('Indexing Failed', sd.error || 'Unknown error during indexing', 'error', 0);
        }
        setTimeout(() => { if (indexProgress) indexProgress.style.display = 'none'; }, 6000);
        sessionStorage.removeItem('gnps-current-upload-task');
        await refreshLibraries();
      }
    } catch (err) {
      console.error('Index polling error:', err);
      _indexWatchTimer = setTimeout(check, 2000);
    }
  };
  _indexWatchTimer = setTimeout(check, 500);
}

function onLibCheckChange() {
  const all     = document.querySelectorAll('.lib-row-check:not(:disabled)'); // locked rows can't be selected
  const checked = document.querySelectorAll('.lib-row-check:checked');
  const bar     = document.getElementById('libs-selection-bar');
  const cnt     = document.getElementById('libs-sel-count');
  const selAll  = document.getElementById('lib-select-all');
  if (cnt)    cnt.textContent = `${checked.length} selected`;
  bar.classList.toggle('visible', checked.length > 0);
  if (selAll) {
    selAll.indeterminate = checked.length > 0 && checked.length < all.length;
    selAll.checked       = all.length > 0 && checked.length === all.length;
  }
}

function toggleSelectAll(cb) {
  document.querySelectorAll('.lib-row-check:not(:disabled)').forEach(c => { c.checked = cb.checked; });
  onLibCheckChange();
}

function clearLibrarySelection() {
  document.querySelectorAll('.lib-row-check').forEach(c => { c.checked = false; });
  const selAll = document.getElementById('lib-select-all');
  if (selAll) { selAll.checked = false; selAll.indeterminate = false; }
  onLibCheckChange();
}

async function deleteSelectedLibraries() {
  const checked = Array.from(document.querySelectorAll('.lib-row-check:checked'));
  if (!checked.length) return;
  const names  = checked.map(cb => cb.closest('tr').dataset.name).filter(Boolean);
  const plural = names.length === 1 ? 'that library' : `${names.length} libraries`;
  if (!confirm(`Are you sure? This will delete ${plural} causing library search to fail.`)) return;
  for (const name of names) {
    try { await fetch(`/api/libraries/${encodeURIComponent(name)}`, { method: 'DELETE' }); } catch (e) {}
  }
  await refreshLibraries();
}

document.addEventListener('click', e => {
    const btn = e.target.closest('.lib-delete-btn');
    if (btn && !btn.disabled) deleteLibrary(btn.closest('tr').dataset.name);
});

async function deleteLibrary(filename) {
  if (!confirm('Are you sure? This will delete that library causing library search to fail.')) return;
  try {
    const r = await fetch(`/api/libraries/${encodeURIComponent(filename)}`, { method: 'DELETE' });
    if (r.ok) await refreshLibraries();
    else if (r.status === 409) {
      const d = await r.json().catch(() => ({}));
      alert(d.detail || 'Library is being uploaded or indexed.');
      await refreshLibraries();
    } else alert('Delete failed.');
  } catch (e) { alert('Network error: ' + e.message); }
}

async function deleteAllLibraries() {
  const rows = document.querySelectorAll('#libs-tbody tr');
  if (!rows.length) return;
  const lockedCount = document.querySelectorAll('#libs-tbody tr[data-locked]').length;
  const skipNote = lockedCount ? ` ${lockedCount} library(ies) being uploaded or indexed will be skipped.` : '';
  if (!confirm('Are you sure? This will delete all libraries causing library search to fail.' + skipNote)) return;
  const names = Array.from(rows).filter(r => !r.dataset.locked).map(r => r.dataset.name).filter(Boolean);
  for (const name of names) {
    try { await fetch(`/api/libraries/${encodeURIComponent(name)}`, { method: 'DELETE' }); } catch (e) {}
  }
  await refreshLibraries();
}

function sortLibraries() {
  const mode  = document.getElementById('lib-sort').value;
  const tbody = document.getElementById('libs-tbody');
  if (!tbody) return;
  const rows = Array.from(tbody.querySelectorAll('tr'));
  rows.sort((a, b) => {
    const nameA = a.dataset.name || '', nameB = b.dataset.name || '';
    const sizeA = parseInt(a.dataset.size || '0'), sizeB = parseInt(b.dataset.size || '0');
    if (mode === 'name-asc')  return nameA.localeCompare(nameB);
    if (mode === 'name-desc') return nameB.localeCompare(nameA);
    if (mode === 'size-desc') return sizeB - sizeA;
    if (mode === 'size-asc')  return sizeA - sizeB;
    return 0;
  });
  rows.forEach(r => tbody.appendChild(r));
}

function filterLibraries() {
  const q = document.getElementById('lib-search').value.toLowerCase();
  document.querySelectorAll('#libs-table-wrap table tbody tr').forEach(row => {
    const name = row.cells[1] ? row.cells[1].textContent.toLowerCase() : '';
    row.style.display = name.includes(q) ? '' : 'none';
  });
}

async function refreshStorageDisplay() {
  try {
    const d  = await (await fetch('/api/storage')).json();
    const libBytes   = d.libraries_bytes || 0;
    const libCount   = d.library_count || 0;
    const totalBytes = (d.total_bytes || 0) + libBytes;
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    set('storage-job-count',  `${d.job_count} ${d.job_count === 1 ? 'job' : 'jobs'}`);
    set('storage-jobs-size',  formatBytes(d.total_bytes || 0));
    set('storage-lib-count',  `${libCount} ${libCount === 1 ? 'library' : 'libraries'}`);
    set('storage-libs-size',  formatBytes(libBytes));
    set('storage-total-size', formatBytes(totalBytes));
  } catch (e) {}
}

async function refreshLibraries() {
  const r    = await fetch('/api/libraries');
  const libs = await r.json();
  const wrap      = document.getElementById('libs-table-wrap');
  const countEl   = document.getElementById('lib-count');
  const delAllBtn = document.getElementById('delete-all-btn');
  if (countEl)   countEl.textContent = `${libs.length} file(s)`;
  if (delAllBtn) delAllBtn.disabled  = libs.length === 0;
  document.getElementById('libs-selection-bar').classList.remove('visible');

  if (!libs.length) {
    wrap.innerHTML = `<div id="libs-empty" class="placeholder-card">No libraries installed. Upload .mgf files above.</div>`;
    refreshStorageDisplay();
    return;
  }

  let html = `<table id="libs-table"><thead><tr>
    <th class="lib-col-check"><input type="checkbox" class="lib-checkbox" id="lib-select-all" onchange="toggleSelectAll(this)"></th>
    <th>Filename</th>
    <th class="lib-col-index">Index</th>
    <th class="lib-col-size">Size</th>
    <th class="lib-col-action"></th>
  </tr></thead><tbody id="libs-tbody">`;

  libs.forEach(lib => {
    // Locked while uploading / building an index: deleting now would pull the file from under the build
    const locked = ['uploading', 'building'].includes(lib.index_state) || _clientUploadingNames.has(lib.name);
    const lockAttrs = locked ? ' disabled title="Can\'t delete while uploading or indexing"' : '';
    html += `<tr data-name="${escapeHtml(lib.name)}" data-size="${lib.size_bytes}"${locked ? ' data-locked="1"' : ''}>
      <td class="lib-col-check"><input type="checkbox" class="lib-checkbox lib-row-check" onchange="onLibCheckChange()"${lockAttrs}></td>
      <td class="mono lib-name-cell">${escapeHtml(lib.name)}</td>
      <td class="lib-col-index">${_indexBadgeHtml(lib.index_state)}</td>
      <td class="muted lib-size-cell" data-bytes="${lib.size_bytes}">${formatBytes(lib.size_bytes)}</td>
      <td class="lib-col-action"${locked ? ' title="Can\'t delete while uploading or indexing"' : ''}>
        <button class="btn btn-ghost btn-danger-ghost btn-sm lib-delete-btn"${lockAttrs}>Delete</button>
      </td>
    </tr>`;
  });
  html += '</tbody></table>';
  wrap.innerHTML = html;
  filterLibraries();
  sortLibraries();
  refreshStorageDisplay();
}

window._aggCache = {}; 

async function loadAggregate() {
  const wf = document.getElementById('agg-workflow-filter').value;
  let data = window._aggCache[wf];
  if (!data) {
    try {
      const r = await fetch(`/api/timings/aggregate?workflow=${wf}`);
      data = await r.json();
    } catch (e) { return; }
    window._aggCache[wf] = data;
  }
  window._lastAggData = data;
  renderAggregate(data);
}

function renderAggregate(data) {
  const countEl = document.getElementById('agg-job-count');
  if (countEl) countEl.textContent = `${data.job_count} ${data.job_count === 1 ? 'job' : 'jobs'}`;

  const summaryEl = document.getElementById('agg-summary');
  if (summaryEl) {
    const mostExpensive = data.steps.length ? data.steps[0].step : '—';
    const mostFailed    = data.most_failed_step || '—';
    summaryEl.innerHTML = [
      { label: 'Avg total runtime', value: fmtDur(data.avg_total_s) },
      { label: 'Slowest step',      value: mostExpensive },
      { label: 'Most failed step',  value: mostFailed },
    ].map(c => `
      <div class="about-tile">
        <div class="perf-section-label">${c.label}</div>
        <div class="perf-summary-value">${escapeHtml(c.value)}</div>
      </div>
    `).join('');
  }

  if (!data.steps.length) {
    document.getElementById('agg-bar').innerHTML    = '';
    document.getElementById('agg-steps').innerHTML  = '<div class="muted perf-empty">No timing data yet. Run a job to see performance metrics.</div>';
    document.getElementById('agg-legend').innerHTML = '';
    return;
  }

  const aggTimings = data.steps.map(st => ({ step: st.step, duration_s: st.avg_s, status: 'ok' }));
  renderTimingBar(aggTimings, document.getElementById('agg-bar'), document.getElementById('agg-legend'), null, document.getElementById('agg-tooltip'));

  const maxAvg  = data.steps[0].avg_s;
  const stepsEl = document.getElementById('agg-steps');
  stepsEl.innerHTML = data.steps.map(st => {
    const track   = stepTrack(st.step);
    const color   = getCssVar(track.cssVar);
    const barPct  = maxAvg > 0 ? (st.avg_s / maxAvg) * 100 : 0;
    const failPct = st.count > 0 ? Math.round(st.failure_count / st.count * 100) : 0;
    return `<div class="perf-step-row">
      <div class="perf-step-name" title="${escapeHtml(st.step)}">${escapeHtml(st.step)}</div>
      <div class="perf-step-track"><div class="perf-step-fill" style="width:${barPct}%;background:${color};"></div></div>
      <div class="muted perf-step-dur">${fmtDur(st.avg_s)}</div>
      <div class="perf-step-fail ${failPct > 0 ? 'has-failures' : ''}">${failPct > 0 ? failPct + '% fail' : ''}</div>
    </div>`;
  }).join('');
}

document.addEventListener('DOMContentLoaded', function () {
  if (!document.getElementById('pane-storage')) return;

  window._lastAggData = null;

  const fileInput = document.getElementById('lib-file-input');
  if (fileInput) {
    fileInput.addEventListener('change', () => {
      document.getElementById('upload-btn').disabled = fileInput.files.length === 0;
    });
  }

  window._onThemeChange = () => { if (window._lastAggData) renderAggregate(window._lastAggData); };

  if (document.getElementById('pane-performance').classList.contains('active')) {
    loadAggregate();
  }

  refreshStorageDisplay();

  // Prefetch the "all" aggregate when the browser is idle so the Performance tab opens instantly.
  // Only fills the cache (switchTab -> loadAggregate renders from it); never delays first paint.
  const _prefetchAgg = () => {
    if (window._aggCache.all) return;
    fetch('/api/timings/aggregate?workflow=all')
      .then(r => r.json()).then(d => { window._aggCache.all = d; }).catch(() => {});
  };
  if ('requestIdleCallback' in window) requestIdleCallback(_prefetchAgg, { timeout: 2000 });
  else setTimeout(_prefetchAgg, 1000);

  const pendingIndexTask = sessionStorage.getItem('gnps-current-upload-task');
  if (pendingIndexTask) watchIndexTask(pendingIndexTask, false);

  const hash = window.location.hash.replace('#', '');
  if (['storage', 'libraries', 'performance', 'about'].includes(hash)) switchTab(hash);
});