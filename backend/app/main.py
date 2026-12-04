import os, uuid, shutil, threading, time, subprocess, signal
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl
from .config import settings
from .processor import process_video
from .db import save_job, get_job, mongodb_available

app = FastAPI(title="ClipWhale AI API", version="1.0.0", description="Automatically find and render short video highlights")

# Normalize configured origins (a trailing slash makes an otherwise-correct
# origin fail the browser's exact Origin comparison) and always allow the
# production Vercel frontend.
origins = {
    origin.strip().rstrip("/")
    for origin in settings.cors_origins.split(",")
    if origin.strip()
}
origins.update({
    "https://clipwhale.vercel.app",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
})
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    max_age=86400,
)

Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
Path(settings.output_dir).mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.output_dir), name="media")
JOBS = {}
LOCK = threading.Lock()
STREAMS = {}

class UrlRequest(BaseModel):
    url: str
    clip_length: int = 30

class StreamRequest(BaseModel):
    url: str


def update_job(job_id, **changes):
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job.update(changes, updated_at=time.time())
        save_job(job)

def run_job(job_id, source, clip_length):
    update_job(job_id, status="processing", progress=2, message="Preparing video")
    try:
        clips, duration = process_video(source, job_id, clip_length, lambda **kw: update_job(job_id, **kw))
        update_job(job_id, status="completed", progress=100, message="Your clips are ready", clips=clips, duration=duration)
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), message="Processing failed")
    finally:
        # Retain source for debugging only when configured; otherwise clean it up.
        try: os.remove(source)
        except OSError: pass

def create_job(source, clip_length, label):
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "status": "queued", "progress": 0, "message": "Queued", "clips": [], "source_name": label, "created_at": time.time(), "updated_at": time.time()}
    with LOCK: JOBS[job_id] = job
    save_job(job)
    threading.Thread(target=run_job, args=(job_id, source, clip_length), daemon=True).start()
    return job

@app.get("/api/health")
def health():
    def version_of(command):
        try:
            result = subprocess.run([command, "--version"], capture_output=True, text=True, timeout=5)
            return (result.stdout or result.stderr).splitlines()[0] if result.returncode == 0 else None
        except Exception:
            return None
    return {"ok": True, "service": "ClipWhale AI", "ffmpeg": version_of("ffmpeg"),
            "yt_dlp": version_of("yt-dlp"), "deno": version_of("deno"),
            "mongodb": mongodb_available()}

@app.post("/api/jobs/upload")
async def upload_video(file: UploadFile = File(...), clip_length: int = Form(30)):
    if clip_length not in (15, 30, 45, 60): raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    ext = Path(file.filename or "video.mp4").suffix.lower()
    if ext not in (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"):
        raise HTTPException(400, "Unsupported video format")
    target = Path(settings.upload_dir) / f"{uuid.uuid4().hex}{ext}"
    size = 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_mb * 1024 * 1024:
                    raise HTTPException(413, f"Upload exceeds {settings.max_upload_mb} MB limit")
                out.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return create_job(str(target), clip_length, file.filename)

def run_youtube_job(job_id, url, clip_length):
    download_dir = Path(settings.upload_dir) / f"youtube-{job_id}"
    download_dir.mkdir(parents=True, exist_ok=False)
    output_template = str(download_dir / "source.%(ext)s")
    command = [
        "yt-dlp", "--verbose", "--no-playlist",
        "--retries", "3", "--fragment-retries", "3",
        "--extractor-retries", "3", "--socket-timeout", "30",
        "--js-runtimes", "deno", "--remote-components", "ejs:npm",
        "-f", "bv*+ba/b", "--merge-output-format", "mp4",
        "-o", output_template, url
    ]
    try:
        update_job(job_id, status="downloading", progress=3, message="Retrieving YouTube video")
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        if result.stdout:
            print("[yt-dlp stdout]", result.stdout[-3000:])
        if result.returncode != 0:
            diagnostic = (result.stderr or result.stdout or "yt-dlp exited without an error message")[-2200:]
            print("[yt-dlp failed]", diagnostic)
            lowered = diagnostic.lower()
            if "sign in to confirm" in lowered or "not a bot" in lowered or "http error 403" in lowered:
                detail = "YouTube is blocking requests from the hosting server (bot check/HTTP 403). Try another public video or upload a video file you are authorized to process."
            elif "private video" in lowered or "members-only" in lowered or "join this channel" in lowered:
                detail = "This video is private or restricted. ClipWhale can process only videos the server is authorized to access."
            elif "unsupported url" in lowered:
                detail = "This YouTube URL is not supported. Paste the full public video or Shorts URL."
            else:
                detail = "YouTube download failed. Backend diagnostic: " + diagnostic[-900:]
            update_job(job_id, status="failed", error=detail, message="Could not retrieve YouTube video")
            return

        candidates = [p for p in download_dir.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))]
        if not candidates:
            update_job(job_id, status="failed", error="yt-dlp reported success but did not create a video file. Check Render logs.", message="YouTube download produced no file")
            return
        source = str(max(candidates, key=lambda p: p.stat().st_size))
        update_job(job_id, status="processing", progress=8, message="YouTube video downloaded; analyzing highlights")
        try:
            clips, duration = process_video(source, job_id, clip_length, lambda **kw: update_job(job_id, **kw))
            update_job(job_id, status="completed", progress=100, message="Your clips are ready", clips=clips, duration=duration)
        except Exception as exc:
            update_job(job_id, status="failed", error=str(exc), message="Video processing failed")
        finally:
            try: os.remove(source)
            except OSError: pass
    except FileNotFoundError:
        update_job(job_id, status="failed", error="yt-dlp is missing from the backend image. Redeploy the latest Docker image.", message="YouTube downloader unavailable")
    except subprocess.TimeoutExpired:
        update_job(job_id, status="failed", error="YouTube download timed out after 30 minutes. Try a shorter or lower-resolution source.", message="YouTube download timed out")
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), message="YouTube download failed")
    finally:
        shutil.rmtree(download_dir, ignore_errors=True)


@app.post("/api/jobs/youtube")
def youtube_video(req: UrlRequest):
    if req.clip_length not in (15, 30, 45, 60):
        raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    if not req.url.startswith(("https://www.youtube.com/", "https://youtube.com/", "https://youtu.be/")):
        raise HTTPException(400, "Enter a valid public YouTube URL")
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "status": "queued", "progress": 0, "message": "YouTube job queued",
           "clips": [], "source_name": req.url, "created_at": time.time(), "updated_at": time.time()}
    with LOCK:
        JOBS[job_id] = job
    save_job(job)
    threading.Thread(target=run_youtube_job, args=(job_id, req.url, req.clip_length), daemon=True).start()
    return job

@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id) or get_job(job_id)
    if not job: raise HTTPException(404, "Job not found")
    return job

@app.post("/api/streams/start")
def start_stream(req: StreamRequest):
    if not req.url.startswith(("http://", "https://")):
        raise HTTPException(400, "Stream URL must use HTTP or HTTPS")

    input_url = req.url
    # Resolve supported platform watch pages (including YouTube Live) into a
    # temporary media URL. Direct HLS/DASH/RTMP URLs can go straight to FFmpeg.
    if any(host in req.url.lower() for host in ("youtube.com/", "youtu.be/", "twitch.tv/")):
        try:
            resolved = subprocess.run(
                ["yt-dlp", "--no-warnings", "--no-playlist", "--js-runtimes", "deno",
                 "--remote-components", "ejs:npm", "-f", "best", "-g", req.url],
                capture_output=True, text=True, timeout=90
            )
            if resolved.returncode != 0 or not resolved.stdout.strip():
                diagnostic = (resolved.stderr or "No media stream URL was returned")[-1200:]
                print("[live stream resolver failed]", diagnostic)
                raise HTTPException(400, "Could not resolve this live page into a playable stream. It may be offline, private, or blocked by the platform.")
            input_url = resolved.stdout.strip().splitlines()[0]
        except FileNotFoundError:
            raise HTTPException(503, "yt-dlp is missing from the backend image")
        except subprocess.TimeoutExpired:
            raise HTTPException(408, "Live stream URL resolution timed out")

    stream_id = uuid.uuid4().hex[:12]
    target = str(Path(settings.upload_dir) / f"stream-{stream_id}.mkv")
    log_path = str(Path(settings.upload_dir) / f"stream-{stream_id}.log")
    log_file = open(log_path, "w", encoding="utf-8")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", "-i", input_url,
           "-map", "0", "-c", "copy", "-f", "matroska", target]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_file)
    except FileNotFoundError:
        log_file.close()
        raise HTTPException(503, "FFmpeg is not installed")
    STREAMS[stream_id] = {
        "process": proc, "path": target, "log_path": log_path,
        "log_file": log_file, "started_at": time.time(), "url": req.url
    }
    time.sleep(1)
    if proc.poll() is not None:
        log_file.flush()
        log_file.close()
        try:
            diagnostic = Path(log_path).read_text(encoding="utf-8", errors="replace")[-1200:]
        except OSError:
            diagnostic = "FFmpeg exited before recording began"
        STREAMS.pop(stream_id, None)
        raise HTTPException(400, "Live stream could not start: " + (diagnostic or "FFmpeg could not open the stream"))
    return {"stream_id": stream_id, "status": "recording", "message": "Recording started. Stop capture after the moments you want to clip."}

@app.post("/api/streams/{stream_id}/stop")
def stop_stream(stream_id: str, clip_length: int = 30):
    stream = STREAMS.pop(stream_id, None)
    if not stream:
        raise HTTPException(404, "Stream capture not found")
    if clip_length not in (15, 30, 45, 60):
        raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    proc = stream["process"]
    if proc.poll() is None:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try: proc.wait(timeout=10)
            except subprocess.TimeoutExpired: proc.kill()
    try:
        stream["log_file"].flush()
        stream["log_file"].close()
    except Exception:
        pass
    target = stream["path"]
    if not os.path.exists(target) or os.path.getsize(target) < 1024:
        try:
            diagnostic = Path(stream["log_path"]).read_text(encoding="utf-8", errors="replace")[-1200:]
        except OSError:
            diagnostic = ""
        raise HTTPException(400, "No usable recording was captured. " + diagnostic)
    return create_job(target, clip_length, f"Live capture {stream_id}")

@app.get("/api/streams")
def active_streams():
    return [{"stream_id": sid, "status": "recording", "started_at": s["started_at"]} for sid, s in STREAMS.items()]

# Resumable/chunked uploads: each HTTP request stays small so large videos
# do not have to pass through one oversized multipart request.
UPLOAD_SESSIONS = {}
UPLOAD_LOCK = threading.Lock()
CHUNK_DIR = Path(settings.upload_dir) / ".chunks"
CHUNK_DIR.mkdir(parents=True, exist_ok=True)

class UploadSessionRequest(BaseModel):
    filename: str
    file_size: int
    clip_length: int = 30
    total_chunks: int

@app.post("/api/uploads/start")
def start_chunked_upload(req: UploadSessionRequest):
    if req.clip_length not in (15, 30, 45, 60):
        raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    if req.file_size <= 0 or req.file_size > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"File must be between 1 byte and {settings.max_upload_mb} MB")
    ext = Path(req.filename).suffix.lower()
    if ext not in (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"):
        raise HTTPException(400, "Unsupported video format")
    if req.total_chunks < 1 or req.total_chunks > 512:
        raise HTTPException(400, "Invalid chunk count")
    upload_id = uuid.uuid4().hex
    folder = CHUNK_DIR / upload_id
    folder.mkdir(parents=True, exist_ok=False)
    with UPLOAD_LOCK:
        UPLOAD_SESSIONS[upload_id] = {
            "folder": str(folder), "filename": Path(req.filename).name,
            "file_size": req.file_size, "clip_length": req.clip_length,
            "total_chunks": req.total_chunks, "received": set(),
            "created_at": time.time()
        }
    return {"upload_id": upload_id, "chunk_size": 8 * 1024 * 1024}

@app.post("/api/uploads/{upload_id}/chunk")
async def receive_upload_chunk(upload_id: str, chunk_index: int = Form(...), file: UploadFile = File(...)):
    with UPLOAD_LOCK:
        session = UPLOAD_SESSIONS.get(upload_id)
    if not session:
        raise HTTPException(404, "Upload session not found or expired")
    if chunk_index < 0 or chunk_index >= session["total_chunks"]:
        raise HTTPException(400, "Invalid chunk index")
    target = Path(session["folder"]) / f"chunk-{chunk_index:06d}"
    size = 0
    try:
        with target.open("wb") as out:
            while data := await file.read(1024 * 1024):
                size += len(data)
                if size > 9 * 1024 * 1024:
                    raise HTTPException(413, "Chunk exceeds 9 MB")
                out.write(data)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    with UPLOAD_LOCK:
        current = UPLOAD_SESSIONS.get(upload_id)
        if current:
            current["received"].add(chunk_index)
    return {"received": chunk_index, "bytes": size}

@app.post("/api/uploads/{upload_id}/complete")
def complete_chunked_upload(upload_id: str):
    with UPLOAD_LOCK:
        session = UPLOAD_SESSIONS.get(upload_id)
    if not session:
        raise HTTPException(404, "Upload session not found or expired")
    missing = sorted(set(range(session["total_chunks"])) - session["received"])
    if missing:
        raise HTTPException(400, f"Missing upload chunks: {missing[:10]}")
    ext = Path(session["filename"]).suffix.lower()
    target = Path(settings.upload_dir) / f"{uuid.uuid4().hex}{ext}"
    total = 0
    try:
        with target.open("wb") as output:
            for index in range(session["total_chunks"]):
                part = Path(session["folder"]) / f"chunk-{index:06d}"
                with part.open("rb") as source:
                    while data := source.read(1024 * 1024):
                        total += len(data)
                        output.write(data)
        if total != session["file_size"]:
            raise HTTPException(400, f"Upload size mismatch: expected {session['file_size']} bytes, received {total}")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    shutil.rmtree(session["folder"], ignore_errors=True)
    with UPLOAD_LOCK:
        UPLOAD_SESSIONS.pop(upload_id, None)
    return create_job(str(target), session["clip_length"], session["filename"])

