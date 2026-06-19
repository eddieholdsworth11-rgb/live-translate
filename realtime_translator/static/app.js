'use strict';

// ── DOM refs ──────────────────────────────────────────────────────────────────
const translatedEl  = document.getElementById('translated-text');
const originalEl    = document.getElementById('original-text');
const langBadgeEl   = document.getElementById('lang-badge');
const connDotEl     = document.getElementById('conn-dot');
const loadingEl     = document.getElementById('loading-overlay');
const settingsPanel = document.getElementById('settings-panel');
const settingsBtn   = document.getElementById('settings-toggle');
const applyBtn      = document.getElementById('apply-btn');
const fullscreenBtn = document.getElementById('fullscreen-btn');
const subtitleArea  = document.getElementById('subtitle-area');
const shareUrlEl    = document.getElementById('share-url');

const sourceLangEl  = document.getElementById('source-lang');
const targetLangEl  = document.getElementById('target-lang');
const showOriginalEl = document.getElementById('show-original');
const fontSizeEl    = document.getElementById('font-size');
const fontSizeValEl = document.getElementById('font-size-value');
const positionEl    = document.getElementById('sub-position');

// ── State ─────────────────────────────────────────────────────────────────────
let ws = null;
let reconnectDelay = 1000;
let showOriginal = true;

// Show the share URL
shareUrlEl.textContent = `${location.protocol}//${location.host}`;

// ── WebSocket connection ──────────────────────────────────────────────────────
function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);

  ws.onopen = () => {
    setConnected(true);
    reconnectDelay = 1000;
  };

  ws.onclose = () => {
    setConnected(false);
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 12000);
  };

  ws.onerror = () => setConnected(false);

  ws.onmessage = ({ data }) => {
    const msg = JSON.parse(data);
    if      (msg.type === 'subtitle') handleSubtitle(msg);
    else if (msg.type === 'config')   applyConfig(msg.config);
    else if (msg.type === 'status')   handleStatus(msg);
  };
}

function setConnected(yes) {
  connDotEl.className = `dot ${yes ? 'connected' : 'disconnected'}`;
}

// ── Subtitle rendering ────────────────────────────────────────────────────────
function setText(el, text) {
  el.classList.remove('flash');
  void el.offsetWidth;           // force reflow so animation re-triggers
  el.textContent = text;
  el.classList.add('flash');
}

function handleSubtitle({ original, translated, source_lang, target_lang }) {
  langBadgeEl.textContent =
    `${(source_lang || '?').toUpperCase()} → ${(target_lang || '?').toUpperCase()}`;

  setText(translatedEl, translated);

  if (showOriginal && original !== translated) {
    originalEl.classList.remove('hidden');
    setText(originalEl, original);
  } else {
    originalEl.classList.add('hidden');
  }
}

// ── Config sync ───────────────────────────────────────────────────────────────
function applyConfig(cfg) {
  if (cfg.source_language !== undefined) sourceLangEl.value = cfg.source_language;
  if (cfg.target_language !== undefined) targetLangEl.value = cfg.target_language;

  if (cfg.show_original !== undefined) {
    showOriginal = cfg.show_original;
    showOriginalEl.checked = showOriginal;
  }
}

function handleStatus({ ready }) {
  if (ready) {
    loadingEl.classList.add('hidden');
  }
}

function sendConfig() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  showOriginal = showOriginalEl.checked;
  const cfg = {
    source_language: sourceLangEl.value,
    target_language: targetLangEl.value,
    show_original:   showOriginal,
  };
  ws.send(JSON.stringify({ type: 'update_config', config: cfg }));
}

// ── Font size slider ──────────────────────────────────────────────────────────
fontSizeEl.addEventListener('input', () => {
  const px = fontSizeEl.value;
  fontSizeValEl.textContent = px;
  document.documentElement.style.setProperty('--font-size', `${px}px`);
});

// ── Position selector ─────────────────────────────────────────────────────────
positionEl.addEventListener('change', () => {
  subtitleArea.dataset.position = positionEl.value;
});

// ── Settings panel ────────────────────────────────────────────────────────────
settingsBtn.addEventListener('click', (e) => {
  e.stopPropagation();
  settingsPanel.classList.toggle('open');
});

applyBtn.addEventListener('click', () => {
  sendConfig();
  settingsPanel.classList.remove('open');
});

// Close panel when clicking outside it
document.addEventListener('click', (e) => {
  if (!settingsPanel.contains(e.target) && e.target !== settingsBtn) {
    settingsPanel.classList.remove('open');
  }
});

// ── Fullscreen ────────────────────────────────────────────────────────────────
fullscreenBtn.addEventListener('click', () => {
  if (!document.fullscreenElement) {
    document.documentElement.requestFullscreen();
  } else {
    document.exitFullscreen();
  }
});

// ── Poll /status until model is ready (in case WS connects before model) ─────
async function pollReady() {
  try {
    const res = await fetch('/status');
    const { ready } = await res.json();
    if (ready) {
      loadingEl.classList.add('hidden');
    } else {
      setTimeout(pollReady, 2000);
    }
  } catch {
    setTimeout(pollReady, 3000);
  }
}

// ── Boot ──────────────────────────────────────────────────────────────────────
connect();
pollReady();
