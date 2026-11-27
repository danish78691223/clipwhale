import os, subprocess, json, math, re
from pathlib import Path
from typing import Optional
import cv2
import numpy as np
from scenedetect import open_video, SceneManager
from scenedetect.detectors import ContentDetector
from .config import settings

WHISPER = None

def run(cmd: list[str]):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout)[-2500:])
    return p.stdout

def probe_duration(path: str) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path])
    return max(0.1, float(out.strip()))

def transcribe(path: str):
    global WHISPER
    if not settings.enable_whisper:
        return []
    try:
        if WHISPER is None:
            from faster_whisper import WhisperModel
            WHISPER = WhisperModel(settings.whisper_model, device=settings.whisper_device, compute_type=settings.whisper_compute_type)
        segments, _ = WHISPER.transcribe(path, vad_filter=True)
        return [{"start": float(s.start), "end": float(s.end), "text": s.text.strip()} for s in segments]
    except Exception as e:
        print("Whisper unavailable:", e)
        return []

def detect_scenes(path: str, duration: float):
    try:
        video = open_video(path)
        manager = SceneManager()
        manager.add_detector(ContentDetector(threshold=27.0, min_scene_len=15))
        manager.detect_scenes(video, show_progress=False)
        scenes = manager.get_scene_list()
        bounds = [(s[0].get_seconds(), s[1].get_seconds()) for s in scenes]
        if bounds:
            return bounds
    except Exception as e:
        print("Scene detection fallback:", e)
    return [(x, min(x + 8, duration)) for x in np.arange(0, duration, 8)]

def audio_energy(path: str, start: float, duration: float) -> float:
    try:
        raw = subprocess.check_output(["ffmpeg", "-ss", str(start), "-t", str(duration), "-i", path, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], stderr=subprocess.DEVNULL)
        if not raw: return 0.0
        a = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        return float(np.sqrt(np.mean(a*a))) if len(a) else 0.0
    except Exception:
        return 0.0

def make_candidates(path: str, duration: float, transcript: list, clip_len: int):
    scenes = detect_scenes(path, duration)
    windows = []
    step = max(5, min(clip_len // 2, 15))
    if duration <= clip_len:
        starts = [0]
    else:
        starts = list(range(0, max(1, int(duration - clip_len + 1)), step))
        starts += [max(0, int(duration - clip_len))]
    for start in sorted(set(starts)):
        end = min(duration, start + clip_len)
        speech = [s for s in transcript if s["end"] >= start and s["start"] <= end]
        words = sum(len(s["text"].split()) for s in speech)
        text = " ".join(s["text"] for s in speech).lower()
        hook_words = ["wow", "amazing", "secret", "important", "never", "best", "worst", "shocking", "why", "how", "लेकिन", "क्यों", "कैसे", "वाह"]
        hook = sum(1 for w in hook_words if w in text)
        scene_count = sum(1 for a,b in scenes if start <= a <= end)
        energy = audio_energy(path, start, min(clip_len, 10))
        # Normalize audio RMS approximately; all scores remain interpretable 0..100.
        score = min(100, 12 + min(words / max(1, clip_len) * 5, 35) + min(scene_count * 5, 20) + min(energy / 900, 20) + min(hook * 5, 15))
        windows.append({"start": round(start, 2), "end": round(end, 2), "score": round(score, 1), "transcript": text[:500]})
    windows.sort(key=lambda x: x["score"], reverse=True)
    chosen = []
    for item in windows:
        if all(abs(item["start"] - x["start"]) >= clip_len * .65 for x in chosen):
            chosen.append(item)
        if len(chosen) >= 8: break
    return chosen or [{"start": 0, "end": min(duration, clip_len), "score": 50, "transcript": ""}]

def write_srt(segments: list, start: float, end: float, path: str):
    selected = [s for s in segments if s["end"] >= start and s["start"] <= end]
    def stamp(sec):
        ms = int(max(0, sec) * 1000); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"
    with open(path, "w", encoding="utf-8") as f:
        for i, seg in enumerate(selected, 1):
            a, b = max(0, seg["start"]-start), min(end-start, seg["end"]-start)
            txt = seg["text"].replace("\n", " ").strip()
            f.write(f"{i}\n{stamp(a)} --> {stamp(b)}\n{txt}\n\n")

def render_clip(source: str, item: dict, out: str, transcript: list, index: int):
    start, end = item["start"], item["end"]
    srt = out + ".srt"
    write_srt(transcript, start, end, srt)
    has_subs = os.path.getsize(srt) > 0
    # Center-crop to 9:16. Keep source audio. Subtitle burn-in only when transcript exists.
    vf = "scale='if(gte(iw/ih,9/16),-2,720)':'if(gte(iw/ih,9/16),1280,-2)',crop=720:1280"
    if has_subs:
        escaped = srt.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        vf += f",subtitles='{escaped}':force_style='FontSize=18,Outline=2,Shadow=1,Alignment=2,MarginV=100'"
    run(["ffmpeg", "-y", "-ss", str(start), "-i", source, "-t", str(end-start), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out])
    try: os.remove(srt)
    except OSError: pass

def process_video(source: str, job_id: str, clip_len: int, update):
    duration = probe_duration(source)
    update(progress=8, message="Audio transcription and scene analysis")
    transcript = transcribe(source)
    update(progress=28, message="Finding interesting moments")
    candidates = make_candidates(source, duration, transcript, clip_len)
    job_dir = Path(settings.output_dir) / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, item in enumerate(candidates, 1):
        update(progress=28 + int(68 * i / len(candidates)), message=f"Rendering clip {i}/{len(candidates)}")
        filename = f"clip-{i:02}.mp4"
        out = str(job_dir / filename)
        render_clip(source, item, out, transcript, i)
        clips.append({"id": f"{job_id}-{i}", "filename": filename, "url": f"/media/{job_id}/{filename}", "start": item["start"], "end": item["end"], "score": item["score"], "transcript": item.get("transcript", "")})
    return clips, duration
