'use strict';

// ── Upload view refs ──────────────────────────────────────────────────────────
const uploadView    = document.getElementById('upload-view');
const playerView    = document.getElementById('player-view');
const dropZone      = document.getElementById('drop-zone');
const fileInput     = document.getElementById('file-input');
const fileNameEl    = document.getElementById('file-name');
const uploadForm    = document.getElementById('upload-form');
const submitBtn     = document.getElementById('submit-btn');
const uploadProgress = document.getElementById('upload-progress');
const uploadBar     = document.getElementById('upload-bar');
const uploadLabel   = document.getElementById('upload-label');

// ── Player view refs ──────────────────────────────────────────────────────────
const backBtn         = document.getElementById('back-btn');
const langPill        = document.getElementById('lang-pill');
const videoPlayer     = document.getElementById('video-player');
const subtitleBox     = document.getElementById('subtitle-box');
const subtitleTrans   = document.getElementById('subtitle-translated');
const subtitleOrig    = document.getElementById('subtitle-original');
const statusText      = document.getElementById('status-text');
const procBar         = document.getElementById('proc-bar');
const procPct         = document.getElementById('proc-pct');
const segmentItems    = document.getElementById('segment-items');

// ── State ─────────────────────────────────────────────────────────────────────
let selectedFile = null;
let segments = [];          // [{start, end, original, translated}]
let ws = null;
let currentJobId = null;
let videoDuration = 0;

// ── Drop zone ─────────────────────────────────────────────────────────────────
dropZone.addEventListener('click', () => fileInput.click());
dropZone.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') fileInput.click(); });

dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.classList.add('dragover'); });
dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));
dropZone.addEventListener('drop', (e) => {
  e.preventDefault();
  dropZone.classList.remove('dragover');
  const f = e.dataTransfer.files[0];
  if (f && f.type.startsWith('video/')) setFile(f);
});

fileInput.addEventListener('change', () => {
  if (fileInput.files[0]) setFile(fileInput.files[0]);
});

function setFile(file) {
  selectedFile = file;
  fileNameEl.textContent = `📁  ${file.name}  (${(file.size / 1024 / 1024).toFixed(1)} MB)`;
  fileNameEl.classList.remove('hidden');
  dropZone.classList.add('has-file');
  submitBtn.disabled = false;
  submitBtn.textContent = 'Process Video';
}

// ── Form submit → upload ──────────────────────────────────────────────────────
uploadForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!selectedFile) return;

  const fd = new FormData();
  fd.append('file', selectedFile);
  fd.append('source_lang', document.getElementById('source-lang').value);
  fd.append('target_lang', document.getElementById('target-lang').value);
  fd.append('model_size', document.getElementById('model-size').value);

  submitBtn.disabled = true;
  submitBtn.textContent = 'Uploading…';
  uploadProgress.classList.remove('hidden');

  try {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/upload');

    xhr.upload.addEventListener('progress', (ev) => {
      if (ev.lengthComputable) {
        const pct = Math.round(ev.loaded / ev.total * 100);
        uploadBar.style.width = `${pct}%`;
        uploadLabel.textContent = `Uploading… ${pct}%`;
      }
    });

    const result = await new Promise((resolve, reject) => {
      xhr.onload  = () => resolve(JSON.parse(xhr.responseText));
      xhr.onerror = () => reject(new Error('Upload failed'));
      xhr.send(fd);
    });

    startPlayerView(result.job_id, result.video_url);

  } catch (err) {
    submitBtn.disabled = false;
    submitBtn.textContent = 'Process Video';
    uploadProgress.classList.add('hidden');
    alert(`Upload failed: ${err.message}`);
  }
});

// ── Switch to player view ─────────────────────────────────────────────────────
function startPlayerView(jobId, videoUrl) {
  currentJobId = jobId;
  segments = [];
  videoDuration = 0;
  segmentItems.innerHTML = '';

  // Load video and auto-play as soon as the browser has enough data.
  // This starts playback at the same moment the server begins processing,
  // so the real-time gate on the server stays in sync with what you see.
  videoPlayer.src = videoUrl;
  videoPlayer.load();
  videoPlayer.addEventListener('canplay', () => {
    videoPlayer.play().catch(() => {}); // browsers may block without gesture
  }, { once: true });

  // Show player view
  uploadView.classList.remove('active');
  playerView.classList.add('active');
  window.scrollTo(0, 0);

  // Reset status UI
  setStatus('waiting', 'Waiting for server…');
  procBar.style.width = '0%';
  procPct.textContent = '0%';
  subtitleBox.classList.add('hidden');

  // Connect WebSocket
  connectWs(jobId);
}

// ── WebSocket ─────────────────────────────────────────────────────────────────
function connectWs(jobId) {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws/${jobId}`);

  ws.onmessage = ({ data }) => {
    const msg = JSON.parse(data);
    handleMessage(msg);
  };

  ws.onerror = () => setStatus('error', 'Connection error');
}

function handleMessage(msg) {
  switch (msg.type) {
    case 'duration':
      videoDuration = msg.duration;
      break;

    case 'language_detected':
      langPill.textContent = `${msg.language.toUpperCase()} detected`;
      break;

    case 'status':
      setStatus('active', msg.message);
      break;

    case 'chunk':
      setStatus('active', `Processing ${msg.window}…`);
      break;

    case 'segment':
      onSegment(msg);
      break;

    case 'done':
      setStatus('done', `Done — ${msg.segment_count} subtitle${msg.segment_count !== 1 ? 's' : ''}`);
      procBar.style.width = '100%';
      procPct.textContent = '100%';
      if (msg.source_lang && msg.target_lang) {
        langPill.textContent = `${msg.source_lang.toUpperCase()} → ${msg.target_lang.toUpperCase()}`;
      }
      break;

    case 'error':
      setStatus('error', `Error: ${msg.message}`);
      break;
  }
}

// ── Incoming subtitle segment ─────────────────────────────────────────────────
function onSegment(seg) {
  segments.push(seg);

  // Update lang pill on first segment
  if (segments.length === 1) {
    langPill.textContent = `${seg.source_lang.toUpperCase()} → ${seg.target_lang.toUpperCase()}`;
  }

  // Update progress
  if (seg.progress !== undefined) {
    procBar.style.width = `${seg.progress}%`;
    procPct.textContent = `${seg.progress}%`;
  } else if (videoDuration && seg.end) {
    const pct = Math.min(100, Math.round(seg.end / videoDuration * 100));
    procBar.style.width = `${pct}%`;
    procPct.textContent = `${pct}%`;
  }

  // Add to segment list
  appendSegmentRow(seg, segments.length - 1);
}

function appendSegmentRow(seg, idx) {
  const el = document.createElement('div');
  el.className = 'segment-item';
  el.dataset.idx = idx;

  const timeStr = formatTime(seg.start);
  const showOrig = seg.original !== seg.translated;

  el.innerHTML = `
    <div class="seg-time">${timeStr}</div>
    <div class="seg-text">
      <div class="seg-translated">${esc(seg.translated)}</div>
      ${showOrig ? `<div class="seg-original">${esc(seg.original)}</div>` : ''}
    </div>`;

  // Click to seek
  el.addEventListener('click', () => {
    videoPlayer.currentTime = seg.start;
    videoPlayer.play();
  });

  segmentItems.appendChild(el);
}

// ── Video timeupdate → subtitle sync ──────────────────────────────────────────
videoPlayer.addEventListener('timeupdate', () => {
  const t = videoPlayer.currentTime;
  // Find the active segment (allow 0.3s overhang so subtitle doesn't flash off too early)
  const active = segments.find(s => t >= s.start && t <= s.end + 0.3);

  if (active) {
    subtitleTrans.textContent = active.translated;
    subtitleOrig.textContent  = active.original !== active.translated ? active.original : '';
    subtitleBox.classList.remove('hidden');
  } else {
    subtitleBox.classList.add('hidden');
  }

  // Highlight current segment in list
  const activeIdx = segments.findIndex(s => t >= s.start && t <= s.end + 0.3);
  document.querySelectorAll('.segment-item').forEach((el) => {
    el.classList.toggle('active', parseInt(el.dataset.idx) === activeIdx);
  });
});

// ── Back button ───────────────────────────────────────────────────────────────
backBtn.addEventListener('click', () => {
  videoPlayer.pause();
  videoPlayer.src = '';
  if (ws) { ws.close(); ws = null; }

  // Reset upload form
  selectedFile = null;
  fileInput.value = '';
  fileNameEl.classList.add('hidden');
  dropZone.classList.remove('has-file');
  submitBtn.disabled = true;
  submitBtn.textContent = 'Choose a video to continue';
  uploadProgress.classList.add('hidden');
  uploadBar.style.width = '0%';

  playerView.classList.remove('active');
  uploadView.classList.add('active');
});

// ── Helpers ───────────────────────────────────────────────────────────────────
function setStatus(type, text) {
  statusText.textContent = text;
  statusText.className = type; // 'active' | 'done' | 'error' | ''
}

function formatTime(secs) {
  const m = Math.floor(secs / 60);
  const s = Math.floor(secs % 60).toString().padStart(2, '0');
  return `${m}:${s}`;
}

function esc(str) {
  return str.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
