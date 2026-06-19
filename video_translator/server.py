"""
LiveTranslate — video test server.
Upload a video, get timestamped translated subtitles streamed in real time.
"""

import asyncio
import json
import math
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

CHUNK_SECS = 5.0      # Process this many seconds of audio per window
SAMPLE_RATE = 16000   # Whisper expects 16 kHz mono

UPLOAD_DIR = Path("/tmp/live-translate-test")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

STATIC_DIR = Path(__file__).parent / "static"

# job_id → {status, video_path, source_lang, target_lang, segments, duration}
jobs: dict[str, dict] = {}
# job_id → set of connected WebSockets
job_clients: dict[str, set[WebSocket]] = {}

_whisper_model = None
_model_lock = threading.Lock()


def get_model(size: str = "base"):
    global _whisper_model
    with _model_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel
            print(f"[Model] Loading Whisper '{size}'…")
            _whisper_model = WhisperModel(size, device="cpu", compute_type="int8")
            print("[Model] Ready.")
    return _whisper_model


def get_video_duration(path: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=10,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def load_wav(path: Path) -> np.ndarray:
    """Read a 16-bit mono WAV file and return float32 samples in [-1, 1]."""
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def emit(loop: asyncio.AbstractEventLoop, job_id: str, payload: dict):
    asyncio.run_coroutine_threadsafe(_broadcast(job_id, payload), loop)


async def _broadcast(job_id: str, payload: dict):
    clients = job_clients.get(job_id, set())
    if not clients:
        return
    msg = json.dumps(payload)
    dead: set[WebSocket] = set()
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            dead.add(ws)
    clients.difference_update(dead)


def process_job(job_id: str, loop: asyncio.AbstractEventLoop):
    """
    Real-time chunked pipeline:
      1. Extract full audio with ffmpeg (fast, done once).
      2. Slice audio into CHUNK_SECS windows.
      3. Real-time gate: sleep until the video would have reached each
         chunk's start time, so we never race ahead of playback.
      4. Transcribe + translate each chunk, stream segments immediately.

    Result: subtitles arrive ~(processing latency) seconds after the
    corresponding moment in the video — typically 1-4 s on a laptop CPU.
    """
    job = jobs[job_id]
    video_path = Path(job["video_path"])
    source_lang = job["source_lang"]
    target_lang = job["target_lang"]
    audio_path = UPLOAD_DIR / f"{job_id}.wav"

    def send(payload):
        emit(loop, job_id, payload)

    try:
        # ── 1. Duration ───────────────────────────────────────────────────────
        duration = get_video_duration(video_path)
        job["duration"] = duration
        send({"type": "duration", "duration": duration})

        # ── 2. Extract full audio once ────────────────────────────────────────
        job["status"] = "extracting"
        send({"type": "status", "status": "extracting", "message": "Extracting audio…"})

        r = subprocess.run(
            ["ffmpeg", "-i", str(video_path),
             "-vn", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "1",
             str(audio_path), "-y"],
            capture_output=True, text=True, timeout=300,
        )
        if r.returncode != 0:
            job["status"] = "error"
            send({"type": "error", "message": "ffmpeg failed — is ffmpeg installed?"})
            return

        # ── 3. Load audio into memory as float32 ─────────────────────────────
        audio = load_wav(audio_path)

        # ── 4. Stream chunks in real time ─────────────────────────────────────
        from deep_translator import GoogleTranslator

        model = get_model(job.get("model_size", "base"))
        lang = None if source_lang == "auto" else source_lang
        detected_lang = None

        n_chunks = math.ceil(duration / CHUNK_SECS)
        chunk_samples = int(CHUNK_SECS * SAMPLE_RATE)
        job_start = time.monotonic()   # t=0 lines up with the video starting

        job["status"] = "streaming"
        send({"type": "status", "status": "streaming",
              "message": "Streaming subtitles…"})

        for i in range(n_chunks):
            t_start = i * CHUNK_SECS
            t_end   = min(t_start + CHUNK_SECS, duration)

            # ── Real-time gate ────────────────────────────────────────────────
            # Don't process this chunk until the video would have reached it.
            # This means subtitles lag by at most (processing time) seconds —
            # never by a full video's worth of pre-computation.
            wait = t_start - (time.monotonic() - job_start)
            if wait > 0:
                time.sleep(wait)

            # ── Slice audio ───────────────────────────────────────────────────
            s0 = i * chunk_samples
            s1 = min(s0 + chunk_samples, len(audio))
            chunk = audio[s0:s1]
            if chunk.size == 0:
                continue

            # ── Transcribe ────────────────────────────────────────────────────
            seg_lang = detected_lang if detected_lang else lang
            segments_iter, info = model.transcribe(
                chunk,
                language=seg_lang,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300},
                condition_on_previous_text=False,
            )

            if detected_lang is None:
                detected_lang = info.language
                send({"type": "language_detected", "language": detected_lang})

            # ── Translate + stream each segment immediately ───────────────────
            for seg in segments_iter:
                original = seg.text.strip()
                if not original:
                    continue

                translated = original
                if detected_lang != target_lang:
                    try:
                        translated = GoogleTranslator(
                            source="auto", target=target_lang
                        ).translate(original)
                    except Exception as exc:
                        print(f"[Translation] {exc}")

                entry = {
                    "type": "segment",
                    "start": round(seg.start + t_start, 3),
                    "end":   round(seg.end   + t_start, 3),
                    "original":    original,
                    "translated":  translated,
                    "source_lang": detected_lang,
                    "target_lang": target_lang,
                    "progress":    round(t_end / duration * 100) if duration else 0,
                }
                job["segments"].append(entry)
                send(entry)

        job["status"] = "done"
        send({"type": "done", "segment_count": len(job["segments"])})
        print(f"[Job {job_id}] Done — {len(job['segments'])} segments.")

    except Exception as exc:
        job["status"] = "error"
        send({"type": "error", "message": str(exc)})
        print(f"[Job {job_id}] Error: {exc}")
    finally:
        audio_path.unlink(missing_ok=True)


# ── FastAPI ───────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(title="LiveTranslate Video Test", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/live")
async def live_page():
    return FileResponse(STATIC_DIR / "live.html")


@app.post("/upload")
async def upload_video(
    file: UploadFile = File(...),
    source_lang: str = Form("auto"),
    target_lang: str = Form("en"),
    model_size: str = Form("base"),
):
    job_id = uuid.uuid4().hex[:8]
    ext = Path(file.filename).suffix or ".mp4"
    video_path = UPLOAD_DIR / f"{job_id}{ext}"

    with open(video_path, "wb") as f:
        f.write(await file.read())

    jobs[job_id] = {
        "status": "queued",
        "video_path": str(video_path),
        "source_lang": source_lang,
        "target_lang": target_lang,
        "model_size": model_size,
        "segments": [],
        "duration": 0,
    }
    job_clients[job_id] = set()

    loop = asyncio.get_running_loop()
    threading.Thread(target=process_job, args=(job_id, loop), daemon=True).start()

    return {"job_id": job_id, "video_url": f"/video/{job_id}"}


@app.get("/video/{job_id}")
async def serve_video(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    path = Path(job["video_path"])
    if not path.exists():
        return JSONResponse({"error": "file gone"}, status_code=404)
    # Detect mime type by extension
    suffix = path.suffix.lower()
    mime = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
            "mkv": "video/x-matroska", "avi": "video/x-msvideo"}.get(suffix.lstrip("."), "video/mp4")
    return FileResponse(str(path), media_type=mime)


@app.websocket("/ws/{job_id}")
async def ws_job(ws: WebSocket, job_id: str):
    await ws.accept()

    if job_id not in jobs:
        await ws.close(code=4004)
        return

    job_clients.setdefault(job_id, set()).add(ws)

    # Replay already-computed segments for late-joining clients
    job = jobs[job_id]
    if job.get("duration"):
        await ws.send_text(json.dumps({"type": "duration", "duration": job["duration"]}))
    for seg in job.get("segments", []):
        await ws.send_text(json.dumps(seg))
    if job["status"] == "done":
        await ws.send_text(json.dumps({"type": "done", "segment_count": len(job["segments"])}))

    try:
        async for _ in ws.iter_text():
            pass
    except WebSocketDisconnect:
        pass
    finally:
        job_clients.get(job_id, set()).discard(ws)


# ── Live camera WebSocket ─────────────────────────────────────────────────────

def _transcribe_live_chunk(audio: np.ndarray) -> list[dict]:
    """
    Run Whisper + translation on a Float32 audio chunk (16 kHz mono).
    Returns a list of {original, translated} dicts.
    """
    from deep_translator import GoogleTranslator

    model = get_model("base")
    segments_iter, info = model.transcribe(
        audio,
        language="en",
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 200},
        condition_on_previous_text=False,
    )

    results = []
    for seg in segments_iter:
        original = seg.text.strip()
        if not original:
            continue
        translated = original
        if info.language != "es":
            try:
                translated = GoogleTranslator(source="auto", target="es").translate(original)
            except Exception as exc:
                print(f"[LiveTranslate] {exc}")
        results.append({"original": original, "translated": translated})
    return results


@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    """
    Receives raw Float32 PCM chunks (16 kHz mono) as binary frames from the
    browser, transcribes with Whisper, translates EN→ES, and sends back:
      {"type": "subtitle", "original": "...", "translated": "..."}
    """
    await ws.accept()
    try:
        async for data in ws.iter_bytes():
            audio = np.frombuffer(data, dtype=np.float32)
            if audio.size == 0:
                continue
            results = await asyncio.to_thread(_transcribe_live_chunk, audio)
            for r in results:
                await ws.send_text(json.dumps({
                    "type": "subtitle",
                    "original":   r["original"],
                    "translated": r["translated"],
                }))
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        print(f"[LiveWS] {exc}")
