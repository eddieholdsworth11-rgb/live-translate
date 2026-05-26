"""
LiveTranslate backend — audio capture → Whisper transcription → translation → WebSocket broadcast.
"""

import asyncio
import json
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import sounddevice as sd
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

SAMPLE_RATE = 16000
AUDIO_BUFFER_SECS = 8
PROCESS_INTERVAL = 1.5   # seconds between transcription runs
MIN_AUDIO_SECS = 1.5     # minimum audio before trying to transcribe

STATIC_DIR = Path(__file__).parent / "static"

# ── shared state ──────────────────────────────────────────────────────────────
audio_deque: deque = deque(maxlen=int(SAMPLE_RATE * AUDIO_BUFFER_SECS))
audio_lock = threading.Lock()
connected_clients: set[WebSocket] = set()

_event_loop: asyncio.AbstractEventLoop = None
_broadcast_queue: asyncio.Queue = None

config: dict = {
    "source_language": "auto",
    "target_language": "en",
    "model_size": "base",
    "show_original": True,
}

_last_transcript: str = ""
_whisper_ready: bool = False


# ── audio capture ─────────────────────────────────────────────────────────────
def _audio_callback(indata, frames, time_info, status):
    with audio_lock:
        audio_deque.extend(indata[:, 0])


def _get_audio_snapshot() -> np.ndarray:
    with audio_lock:
        return np.array(audio_deque, dtype=np.float32)


# ── transcription + translation thread ───────────────────────────────────────
def transcription_worker():
    global _last_transcript, _whisper_ready

    from faster_whisper import WhisperModel
    from deep_translator import GoogleTranslator

    model_size = config.get("model_size", "base")
    print(f"[Transcriber] Loading Whisper '{model_size}' model "
          f"(first run downloads the weights, ~74 MB for 'base')…")
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    _whisper_ready = True
    print("[Transcriber] Ready — listening.")

    while True:
        time.sleep(PROCESS_INTERVAL)

        chunk = _get_audio_snapshot()
        if len(chunk) < SAMPLE_RATE * MIN_AUDIO_SECS:
            continue

        try:
            src_lang = (
                None
                if config.get("source_language") == "auto"
                else config["source_language"]
            )

            segments, info = model.transcribe(
                chunk,
                language=src_lang,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
                condition_on_previous_text=False,
            )

            text = " ".join(s.text for s in segments).strip()
            if not text or text == _last_transcript:
                continue

            _last_transcript = text
            print(f"[{info.language}] {text}")

            # Translate if the detected language differs from the target
            translated = text
            target = config.get("target_language", "en")
            if info.language != target:
                try:
                    translated = GoogleTranslator(
                        source="auto", target=target
                    ).translate(text)
                    print(f"[→ {target}] {translated}")
                except Exception as exc:
                    print(f"[Translation error] {exc}")

            payload = {
                "type": "subtitle",
                "original": text,
                "translated": translated,
                "source_lang": info.language,
                "target_lang": target,
                "ts": time.time(),
            }

            if _event_loop and _broadcast_queue:
                _event_loop.call_soon_threadsafe(_broadcast_queue.put_nowait, payload)

        except Exception as exc:
            print(f"[Transcription error] {exc}")


# ── WebSocket broadcast loop ──────────────────────────────────────────────────
async def _broadcast_loop():
    while True:
        payload = await _broadcast_queue.get()
        if not connected_clients:
            continue
        msg = json.dumps(payload)
        dead: set[WebSocket] = set()
        for ws in list(connected_clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.add(ws)
        connected_clients.difference_update(dead)


# ── FastAPI app ───────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    global _event_loop, _broadcast_queue

    _event_loop = asyncio.get_running_loop()
    _broadcast_queue = asyncio.Queue()

    # Transcription runs in a daemon thread so it doesn't block the event loop
    threading.Thread(target=transcription_worker, daemon=True).start()

    # Open default microphone (or the device chosen via /devices + config)
    device_index = config.get("device_index") or None
    stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        device=device_index,
        callback=_audio_callback,
        blocksize=int(SAMPLE_RATE * 0.05),  # 50 ms blocks
    )
    stream.start()
    print(f"[Audio] Capture started on device: {sd.query_devices(device_index)['name']}")

    asyncio.create_task(_broadcast_loop())

    yield

    stream.stop()
    stream.close()


app = FastAPI(title="LiveTranslate", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/status")
async def status():
    return {"ready": _whisper_ready, "clients": len(connected_clients), "config": config}


@app.get("/devices")
async def list_devices():
    devices = sd.query_devices()
    return [
        {"index": i, "name": d["name"], "channels": d["max_input_channels"]}
        for i, d in enumerate(devices)
        if d["max_input_channels"] > 0
    ]


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    connected_clients.add(ws)

    # Push current config so the UI reflects the server state immediately
    await ws.send_text(json.dumps({"type": "config", "config": config}))
    await ws.send_text(json.dumps({"type": "status", "ready": _whisper_ready}))

    try:
        async for raw in ws.iter_text():
            msg = json.loads(raw)

            if msg.get("type") == "update_config":
                config.update(msg.get("config", {}))
                cfg_msg = json.dumps({"type": "config", "config": config})
                for c in list(connected_clients):
                    try:
                        await c.send_text(cfg_msg)
                    except Exception:
                        pass

    except WebSocketDisconnect:
        pass
    finally:
        connected_clients.discard(ws)
