"""
LiveTranslate — video test server.
Upload a video, get timestamped translated subtitles streamed in real time.
"""

import asyncio
import json
import subprocess
import threading
import uuid
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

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
    job = jobs[job_id]
    video_path = Path(job["video_path"])
    source_lang = job["source_lang"]
    target_lang = job["target_lang"]

    def send(payload):
        emit(loop, job_id, payload)

    try:
        # ── Step 1: get duration ──────────────────────────────────────────────
        duration = get_video_duration(video_path)
        job["duration"] = duration
        send({"type": "duration", "duration": duration})

        # ── Step 2: extract audio ─────────────────────────────────────────────
        job["status"] = "extracting"
        send({"type": "status", "status": "extracting", "message": "Extracting audio…"})

        audio_path = UPLOAD_DIR / f"{job_id}.wav"
        r = subprocess.run(
            ["ffmpeg", "-i", str(video_path),
             "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
             str(audio_path), "-y"],
            capture_output=True, text=True, timeout=300,
        )
        if r.returncode != 0:
            job["status"] = "error"
            send({"type": "error", "message": "ffmpeg failed — is ffmpeg installed?"})
            return

        # ── Step 3: transcribe ────────────────────────────────────────────────
        job["status"] = "transcribing"
        send({"type": "status", "status": "transcribing", "message": "Transcribing speech…"})

        from deep_translator import GoogleTranslator

        model = get_model()
        lang = None if source_lang == "auto" else source_lang

        segments_iter, info = model.transcribe(
            str(audio_path),
            language=lang,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300},
        )

        detected = info.language
        send({"type": "language_detected", "language": detected})

        # ── Step 4: stream segments as they arrive ────────────────────────────
        job["status"] = "translating"
        send({"type": "status", "status": "translating", "message": "Translating…"})

        all_segments = []
        for seg in segments_iter:
            original = seg.text.strip()
            if not original:
                continue

            translated = original
            if detected != target_lang:
                try:
                    translated = GoogleTranslator(source="auto", target=target_lang).translate(original)
                except Exception as exc:
                    print(f"[Translation] {exc}")

            entry = {
                "type": "segment",
                "start": round(seg.start, 3),
                "end": round(seg.end, 3),
                "original": original,
                "translated": translated,
                "source_lang": detected,
                "target_lang": target_lang,
                "progress": round(seg.end / duration * 100) if duration else 0,
            }
            all_segments.append(entry)
            send(entry)

        job["segments"] = all_segments
        job["status"] = "done"
        send({"type": "done", "segment_count": len(all_segments)})
        print(f"[Job {job_id}] Done — {len(all_segments)} segments.")

    except Exception as exc:
        job["status"] = "error"
        send({"type": "error", "message": str(exc)})
        print(f"[Job {job_id}] Error: {exc}")
    finally:
        try:
            (UPLOAD_DIR / f"{job_id}.wav").unlink(missing_ok=True)
        except Exception:
            pass


# ── FastAPI ───────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(title="LiveTranslate Video Test", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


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
