(function () {
  'use strict';

  function esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function applyTheme(t) {
    const next = t === 'paper' ? 'paper' : 'ink';
    document.documentElement.setAttribute('data-theme', next);
    const btn = document.getElementById('appThemeBtn');
    if (btn) btn.textContent = next === 'paper' ? 'Theme: Ink' : 'Theme: Paper';
  }

  function mountChrome() {
    const mount = document.getElementById('app-nav-mount');
    if (!mount) return;
    const title = document.body.getAttribute('data-repo-title') || 'Applied AI Lab';
    const repoUrl = document.body.getAttribute('data-repo-url') || 'https://github.com/sanchitmahant';

    mount.innerHTML = `
      <header class="app-topbar">
        <div class="container app-topbar-inner">
          <a class="brand-link" href="https://sanchitkaushal.com" target="_blank" rel="noopener noreferrer">
            <span class="brand-mark" aria-hidden="true"></span>
            <span>&larr; Sanchit Kaushal</span>
          </a>
          <nav class="app-nav" aria-label="Standalone Repository App">
            <span class="nav-pill active">${esc(title)}</span>
            <a class="nav-pill" href="${esc(repoUrl)}" target="_blank" rel="noopener noreferrer">GitHub &nearr;</a>
            <a class="nav-pill" href="https://sanchitkaushal.com/#apps" target="_blank" rel="noopener noreferrer">All 5 Portfolio Apps &nearr;</a>
          </nav>
          <button type="button" id="appThemeBtn" class="btn btn-sm">Theme: Paper</button>
        </div>
      </header>
    `;

    let saved = 'ink';
    try {
      if (localStorage.getItem('sk-theme') === 'paper') saved = 'paper';
    } catch (_) {}
    applyTheme(saved);
    const btn = document.getElementById('appThemeBtn');
    if (btn) {
      btn.addEventListener('click', () => {
        const cur = document.documentElement.getAttribute('data-theme') === 'paper' ? 'ink' : 'paper';
        try { localStorage.setItem('sk-theme', cur); } catch (_) {}
        applyTheme(cur);
      });
    }
  }

  function wireTabs() {
    const buttons = Array.from(document.querySelectorAll('.tab-btn'));
    const panels = Array.from(document.querySelectorAll('.tab-panel'));
    buttons.forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-tab');
        buttons.forEach((b) => {
          const on = b === btn;
          b.classList.toggle('active', on);
          b.setAttribute('aria-selected', String(on));
        });
        panels.forEach((p) => p.classList.toggle('active', p.id === `panel-${id}`));
      });
    });
  }

  async function postJson(path, payload) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const ct = res.headers.get('content-type') || '';
    if (!ct.includes('application/json')) {
      throw new Error(`FastAPI endpoint returned HTTP ${res.status}. Run uvicorn locally or deploy to Vercel.`);
    }
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    return data;
  }

  window.StandaloneApp = { esc, postJson };
  document.addEventListener('DOMContentLoaded', () => {
    mountChrome();
    wireTabs();
  });
})();
