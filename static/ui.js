/* ============================================================================
   SupportDesk Shared UI Helpers (Theme, Safe Markdown, Toasts, Modals, Icons)
   ============================================================================ */

(function () {
  const THEME_STORAGE_KEY = 'sd_theme_v2';

  function getPreferredTheme() {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    return saved === 'dark' ? 'dark' : 'light';
  }

  function applyTheme(theme, persist) {
    document.documentElement.dataset.theme = theme;
    if (persist) {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    }
    window.dispatchEvent(new CustomEvent('sd-theme-change', { detail: { theme } }));
  }

  function refreshIcons() {
    if (window.lucide && typeof window.lucide.createIcons === 'function') {
      window.lucide.createIcons();
    }
  }

  function updateThemeButton(btn, theme) {
    if (!btn) return;
    const isDark = theme === 'dark';
    btn.setAttribute('aria-label', isDark ? 'Switch to light mode' : 'Switch to dark mode');
    btn.setAttribute('data-tooltip', isDark ? 'Light mode' : 'Dark mode');
    btn.innerHTML = `<i data-lucide="${isDark ? 'sun' : 'moon'}" class="icon"></i>`;
    refreshIcons();
  }

  function initThemeToggle(btnId) {
    const current = getPreferredTheme();
    applyTheme(current, false);
    const btn = document.getElementById(btnId);
    if (!btn) return;
    updateThemeButton(btn, current);
    btn.addEventListener('click', () => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      applyTheme(next, true);
      updateThemeButton(btn, next);
    });
  }

  function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function renderSafeMarkdown(text) {
    if (!text) return '';
    const escaped = escapeHtml(text);
    const lines = escaped.split('\n');
    const out = [];
    let inList = false;
    let tableRows = [];

    const formatInline = (line) =>
      line
        .replace(
          /(\/api\/invoices\/[A-Za-z0-9_-]+\.pdf|\/api\/returns\/[A-Za-z0-9_-]+\/label\.pdf)/g,
          '<a href="$1" target="_blank" rel="noopener" style="font-weight:600; text-decoration:underline;">$1</a>'
        )
        .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
        .replace(
          /`([^`]+)`/g,
          '<code class="mono" style="background:var(--bg-subtle); border:1px solid var(--border); padding:1px 5px; border-radius:4px; font-size:12px;">$1</code>'
        );

    const flushTable = () => {
      if (tableRows.length === 0) return;
      const isSep = (cells) => cells.every((c) => /^:?-{2,}:?$/.test(c.trim()));
      const header = tableRows[0];
      const bodyStart = tableRows.length > 1 && isSep(tableRows[1]) ? 2 : 1;
      const parts = ['<div style="overflow-x:auto; margin:8px 0;"><table class="data-table" style="font-size:12px;">'];
      parts.push('<thead><tr>' + header.map((c) => `<th>${formatInline(c.trim())}</th>`).join('') + '</tr></thead>');
      parts.push('<tbody>');
      for (let i = bodyStart; i < tableRows.length; i++) {
        parts.push('<tr>' + tableRows[i].map((c) => `<td>${formatInline(c.trim())}</td>`).join('') + '</tr>');
      }
      parts.push('</tbody></table></div>');
      out.push(parts.join(''));
      tableRows = [];
    };

    for (const rawLine of lines) {
      const trimmed = rawLine.trim();
      if (trimmed.startsWith('|') && trimmed.endsWith('|') && trimmed.length > 2) {
        if (inList) {
          out.push('</ul>');
          inList = false;
        }
        tableRows.push(trimmed.slice(1, -1).split('|'));
        continue;
      }
      if (tableRows.length > 0) flushTable();

      const bulletMatch = trimmed.match(/^(?:-|\*)\s+(.*)$/);
      if (bulletMatch) {
        if (!inList) {
          out.push('<ul>');
          inList = true;
        }
        out.push(`<li>${formatInline(bulletMatch[1])}</li>`);
      } else {
        if (inList) {
          out.push('</ul>');
          inList = false;
        }
        if (trimmed === '') {
          out.push('<div style="height:6px;"></div>');
        } else {
          out.push(`<div>${formatInline(rawLine)}</div>`);
        }
      }
    }
    if (tableRows.length > 0) flushTable();
    if (inList) out.push('</ul>');
    return out.join('');
  }

  function ensureToastStack() {
    let stack = document.getElementById('sdToastStack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'sdToastStack';
      stack.className = 'toast-stack';
      stack.setAttribute('aria-live', 'polite');
      document.body.appendChild(stack);
    }
    return stack;
  }

  function showToast(message, opts) {
    const options = opts || {};
    const type = options.type || 'info';
    const durationMs = typeof options.durationMs === 'number' ? options.durationMs : 4200;
    const undoLabel = options.undoLabel || 'Undo';
    const onUndo = typeof options.onUndo === 'function' ? options.onUndo : null;

    const stack = ensureToastStack();
    const el = document.createElement('div');
    el.className = `toast toast-${type}`;

    const textWrap = document.createElement('span');
    textWrap.textContent = String(message || '');
    el.appendChild(textWrap);

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex; align-items:center; gap:6px; flex-shrink:0;';

    let timer = null;
    const removeToast = () => {
      if (timer) clearTimeout(timer);
      el.remove();
    };

    if (onUndo) {
      const undoBtn = document.createElement('button');
      undoBtn.type = 'button';
      undoBtn.className = 'btn btn-secondary btn-xs';
      undoBtn.textContent = undoLabel;
      undoBtn.addEventListener('click', () => {
        removeToast();
        onUndo();
      });
      actions.appendChild(undoBtn);
    }

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'btn btn-ghost btn-xs';
    closeBtn.setAttribute('aria-label', 'Dismiss notification');
    closeBtn.innerHTML = '<i data-lucide="x" class="icon-sm"></i>';
    closeBtn.addEventListener('click', removeToast);
    actions.appendChild(closeBtn);

    el.appendChild(actions);
    stack.appendChild(el);
    refreshIcons();

    if (durationMs > 0) {
      timer = setTimeout(removeToast, durationMs);
    }
    return { close: removeToast };
  }

  function openConfirmModal(opts) {
    const options = opts || {};
    return new Promise((resolve) => {
      const backdrop = document.createElement('div');
      backdrop.className = 'modal-backdrop open';
      backdrop.setAttribute('role', 'dialog');
      backdrop.setAttribute('aria-modal', 'true');

      const variantClass =
        options.variant === 'danger'
          ? 'btn-danger'
          : options.variant === 'success'
            ? 'btn-success'
            : 'btn-primary';

      backdrop.innerHTML = `
        <div class="modal">
          <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:10px;">
            <strong style="font-size:15px;">${escapeHtml(options.title || 'Confirm Action')}</strong>
            <button type="button" class="btn btn-ghost btn-icon" id="sdConfirmClose" aria-label="Close modal">
              <i data-lucide="x" class="icon"></i>
            </button>
          </div>
          <p class="muted" style="font-size:13.5px; color:var(--text-secondary); margin-bottom:18px;">
            ${escapeHtml(options.message || 'Are you sure you want to continue?')}
          </p>
          <div style="display:flex; justify-content:flex-end; gap:8px;">
            <button type="button" class="btn btn-secondary btn-sm" id="sdConfirmCancel">${escapeHtml(options.cancelLabel || 'Cancel')}</button>
            <button type="button" class="btn ${variantClass} btn-sm" id="sdConfirmOk">${escapeHtml(options.confirmLabel || 'Confirm')}</button>
          </div>
        </div>
      `;
      document.body.appendChild(backdrop);
      refreshIcons();

      const finish = (result) => {
        document.removeEventListener('keydown', onKey);
        backdrop.remove();
        resolve(result);
      };
      const onKey = (e) => {
        if (e.key === 'Escape') finish(false);
      };
      document.addEventListener('keydown', onKey);
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) finish(false);
      });
      backdrop.querySelector('#sdConfirmClose').addEventListener('click', () => finish(false));
      backdrop.querySelector('#sdConfirmCancel').addEventListener('click', () => finish(false));
      const okBtn = backdrop.querySelector('#sdConfirmOk');
      okBtn.addEventListener('click', () => finish(true));
      okBtn.focus();
    });
  }

  function openPhotoLightbox(src, caption) {
    if (!src) return;
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop open';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.innerHTML = `
      <div style="display:flex; flex-direction:column; align-items:center; gap:10px; max-width:92vw;">
        <div style="display:flex; width:100%; justify-content:space-between; align-items:center;">
          <span style="color:#ffffff; font-size:13px; font-weight:600;">${escapeHtml(caption || 'Photo Evidence')}</span>
          <button type="button" class="btn btn-secondary btn-sm" id="sdLightboxClose">Close (Esc)</button>
        </div>
        <img src="${escapeHtml(src)}" alt="${escapeHtml(caption || 'Evidence photo')}" class="lightbox-img">
      </div>
    `;
    document.body.appendChild(backdrop);

    const close = () => {
      document.removeEventListener('keydown', onKey);
      backdrop.remove();
    };
    const onKey = (e) => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('keydown', onKey);
    backdrop.addEventListener('click', (e) => {
      if (e.target === backdrop) close();
    });
    backdrop.querySelector('#sdLightboxClose').addEventListener('click', close);
  }

  function initMobileSidebar(sidebarId, toggleBtnId, backdropId) {
    const sidebar = document.getElementById(sidebarId);
    const btn = document.getElementById(toggleBtnId);
    const backdrop = document.getElementById(backdropId);
    if (!sidebar || !btn || !backdrop) return { close: function () {} };

    const close = () => {
      sidebar.classList.remove('open');
      backdrop.classList.remove('open');
    };
    const toggle = () => {
      const willOpen = !sidebar.classList.contains('open');
      sidebar.classList.toggle('open', willOpen);
      backdrop.classList.toggle('open', willOpen);
    };
    btn.addEventListener('click', toggle);
    backdrop.addEventListener('click', close);
    return { close };
  }

  window.SupportDeskUI = {
    applyTheme,
    getPreferredTheme,
    initThemeToggle,
    refreshIcons,
    escapeHtml,
    renderSafeMarkdown,
    showToast,
    openConfirmModal,
    openPhotoLightbox,
    initMobileSidebar,
  };
})();
