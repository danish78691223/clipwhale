import os, uuid, shutil, threading, time, subprocess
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
    return {"ok": True, "service": "ClipWhale AI", "ffmpeg": shutil.which("ffmpeg") is not None, "mongodb": mongodb_available()}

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

@app.post("/api/jobs/youtube")
def youtube_video(req: UrlRequest):
    if req.clip_length not in (15, 30, 45, 60): raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    if not req.url.startswith(("https://www.youtube.com/", "https://youtube.com/", "https://youtu.be/")):
        raise HTTPException(400, "Enter a valid public YouTube URL")
    source = str(Path(settings.upload_dir) / f"{uuid.uuid4().hex}.mp4")
    try:
        subprocess.run(["yt-dlp", "--no-playlist", "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b", "--merge-output-format", "mp4", "-o", source, req.url], check=True, capture_output=True, text=True, timeout=900)
    except FileNotFoundError:
        raise HTTPException(503, "yt-dlp is not installed. Install backend requirements first.")
    except subprocess.CalledProcessError as e:
        raise HTTPException(400, "Could not retrieve this video. Check URL, access permissions and platform restrictions.")
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "Video retrieval timed out")
    if not os.path.exists(source):
        # yt-dlp may append an extension depending on the selected format.
        matches = list(Path(settings.upload_dir).glob(Path(source).stem + "*"))
        if matches: source = str(matches[0])
    return create_job(source, req.clip_length, req.url)

@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id) or get_job(job_id)
    if not job: raise HTTPException(404, "Job not found")
    return job

@app.post("/api/streams/start")
def start_stream(req: StreamRequest):
    if not req.url.startswith(("http://", "https://")):
        raise HTTPException(400, "Stream URL must use HTTP or HTTPS")
    stream_id = uuid.uuid4().hex[:12]
    target = str(Path(settings.upload_dir) / f"stream-{stream_id}.mp4")
    cmd = ["ffmpeg", "-y", "-i", req.url, "-c", "copy", "-f", "mp4", target]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        raise HTTPException(503, "FFmpeg is not installed")
    STREAMS[stream_id] = {"process": proc, "path": target, "started_at": time.time(), "url": req.url}
    return {"stream_id": stream_id, "status": "recording", "message": "Capture started. Stop capture to generate highlights."}

@app.post("/api/streams/{stream_id}/stop")
def stop_stream(stream_id: str, clip_length: int = 30):
    stream = STREAMS.pop(stream_id, None)
    if not stream: raise HTTPException(404, "Stream capture not found")
    if clip_length not in (15, 30, 45, 60): raise HTTPException(400, "clip_length must be 15, 30, 45 or 60")
    proc = stream["process"]
    proc.terminate()
    try: proc.wait(timeout=15)
    except subprocess.TimeoutExpired: proc.kill()
    if not os.path.exists(stream["path"]) or os.path.getsize(stream["path"]) < 1024:
        raise HTTPException(400, "No usable stream recording was captured")
    return create_job(stream["path"], clip_length, f"Live capture {stream_id}")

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

