'use strict';

const CHUNK_SECS   = 4;        // seconds of audio per WebSocket send
const SAMPLE_RATE  = 16000;    // Whisper expects 16 kHz mono

// ── Screen refs ───────────────────────────────────────────────────────────────
const setupScreen  = document.getElementById('setup-screen');
const cameraScreen = document.getElementById('camera-screen');
const startBtn     = document.getElementById('start-btn');
const stopBtn      = document.getElementById('stop-btn');
const cameraEl     = document.getElementById('camera');
const subEn        = document.getElementById('sub-en');
const subEs        = document.getElementById('sub-es');
const statusBadge  = document.getElementById('status-badge');
const micStatus    = document.getElementById('mic-status');
const timerVal     = document.getElementById('timer-val');

// ── State ─────────────────────────────────────────────────────────────────────
let ws             = null;
let audioCtx       = null;
let processor      = null;
let mediaStream    = null;
let sampleBuffer   = [];      // accumulated Float32 samples
let sampleCount    = 0;
let timerInterval  = null;
let hideEnTimeout  = null;
let hideEsTimeout  = null;
let ticksLeft      = CHUNK_SECS;

// ── Start button ──────────────────────────────────────────────────────────────
startBtn.addEventListener('click', async () => {
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
  } catch (err) {
    alert(`Could not access camera/mic: ${err.message}`);
    return;
  }

  // Show webcam (muted so we don't feed back our own audio)
  cameraEl.srcObject = mediaStream;

  // Switch screens
  setupScreen.classList.remove('active');
  cameraScreen.classList.add('active');

  openWebSocket();
  startAudio(mediaStream);
  startTimer();
});

// ── Stop button ───────────────────────────────────────────────────────────────
stopBtn.addEventListener('click', teardown);

// ── WebSocket ─────────────────────────────────────────────────────────────────
function openWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws/live`);
  ws.binaryType = 'arraybuffer';

  ws.onopen  = () => setStatus('● Live', true);
  ws.onerror = () => setStatus('● Error', false);
  ws.onclose = () => setStatus('● Disconnected', false);

  ws.onmessage = ({ data }) => {
    try {
      const msg = JSON.parse(data);
      if (msg.type === 'subtitle') {
        showSubtitle(msg.original, msg.translated);
      }
    } catch (_) {}
  };
}

// ── Web Audio → 16 kHz capture ────────────────────────────────────────────────
function startAudio(stream) {
  // We create an AudioContext at the native rate and resample via ScriptProcessor.
  // Most browsers run at 44100 or 48000 Hz; we downsample to 16000 for Whisper.
  audioCtx  = new AudioContext();
  const src = audioCtx.createMediaStreamSource(stream);

  // 4096-sample buffer, 1 input channel, 1 output channel
  processor  = audioCtx.createScriptProcessor(4096, 1, 1);
  const ratio = audioCtx.sampleRate / SAMPLE_RATE;

  processor.onaudioprocess = (e) => {
    const input = e.inputBuffer.getChannelData(0); // Float32, native rate

    // Simple linear downsample
    const outLen = Math.floor(input.length / ratio);
    const out    = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      out[i] = input[Math.floor(i * ratio)];
    }

    // Accumulate
    sampleBuffer.push(out);
    sampleCount += outLen;

    // When we have enough, flush
    if (sampleCount >= CHUNK_SECS * SAMPLE_RATE) {
      flushChunk();
    }
  };

  src.connect(processor);
  processor.connect(audioCtx.destination);
}

function flushChunk() {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    sampleBuffer = [];
    sampleCount  = 0;
    return;
  }

  // Merge accumulated chunks into one Float32Array
  const merged = new Float32Array(sampleCount);
  let offset = 0;
  for (const chunk of sampleBuffer) {
    merged.set(chunk, offset);
    offset += chunk.length;
  }
  sampleBuffer = [];
  sampleCount  = 0;

  ws.send(merged.buffer);

  // Reset countdown
  ticksLeft = CHUNK_SECS;
}

// ── Countdown timer ───────────────────────────────────────────────────────────
function startTimer() {
  ticksLeft = CHUNK_SECS;
  timerVal.textContent = ticksLeft;
  timerInterval = setInterval(() => {
    ticksLeft = Math.max(0, ticksLeft - 1);
    timerVal.textContent = ticksLeft;
  }, 1000);
}

// ── Subtitle display ──────────────────────────────────────────────────────────
function showSubtitle(original, translated) {
  if (original) {
    subEn.textContent = original;
    subEn.classList.add('visible');
    clearTimeout(hideEnTimeout);
    hideEnTimeout = setTimeout(() => subEn.classList.remove('visible'), 6000);
  }

  if (translated && translated !== original) {
    subEs.textContent = translated;
    subEs.classList.add('visible');
    clearTimeout(hideEsTimeout);
    hideEsTimeout = setTimeout(() => subEs.classList.remove('visible'), 6000);
  }
}

// ── Teardown ──────────────────────────────────────────────────────────────────
function teardown() {
  clearInterval(timerInterval);
  if (processor)    { processor.disconnect(); processor = null; }
  if (audioCtx)     { audioCtx.close();       audioCtx  = null; }
  if (mediaStream)  { mediaStream.getTracks().forEach(t => t.stop()); mediaStream = null; }
  if (ws)           { ws.close();             ws = null; }

  cameraEl.srcObject = null;
  cameraScreen.classList.remove('active');
  setupScreen.classList.add('active');
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function setStatus(text, ok) {
  statusBadge.textContent = text;
  statusBadge.className   = `status-badge ${ok ? 'live' : 'error'}`;
  micStatus.textContent   = ok ? 'Listening…' : 'Stopped';
}
