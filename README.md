# ClipWhale AI

AI-assisted short clip generator. React/Vite frontend + FastAPI backend + MongoDB + FFmpeg.

## Features
- Upload local videos or submit a public/authorized YouTube URL.
- Optional live-stream capture from an authorized stream URL (capture first, analyze after stopping).
- Background processing: scene detection, audio extraction, Faster-Whisper transcription (optional), heuristic highlight scoring, vertical clip rendering, optional burned-in captions.
- Job status polling, clip preview and downloads.

## Requirements
- Python 3.10+
- Node.js 18+
- FFmpeg installed and available on PATH
- MongoDB (local or Atlas)

## Run backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\\Scripts\\activate  | macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
Set `MONGODB_URL` in `.env`. For speech transcription install `faster-whisper` (included) and set `ENABLE_WHISPER=true`. The first transcription may download a model.

## Run frontend
```bash
cd frontend
npm install
npm run dev
```
Open http://localhost:5173. Backend defaults to http://localhost:8000.

## Notes
- YouTube and third-party stream access is subject to the source platform's terms, permissions, region and technical restrictions. Only submit content you own or are authorized to process. The app does not bypass DRM, private access, paywalls or platform restrictions.
- Live streams are recorded to a temporary source file; highlight extraction runs when capture is stopped. Live capture requires a stable stream URL accessible to FFmpeg.
- The built-in highlight ranker is a practical baseline, not a guarantee of viral performance. It combines scene changes, speech density, audio energy and transcript cues. Improve it by configuring an LLM scoring provider or training a domain-specific ranker.
- Upload and stream sizes are limited by environment settings. Use object storage, authentication, quotas, malware scanning and a task queue before exposing this app publicly.
