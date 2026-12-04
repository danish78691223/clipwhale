import React, { useEffect, useRef, useState } from 'react'
import axios from 'axios'
import { UploadCloud, Link2, Radio, Sparkles, Scissors, Download, Play, Clock3, CheckCircle2, AlertCircle, LoaderCircle, Film, Zap, Subtitles, RefreshCw } from 'lucide-react'

const API = import.meta.env.VITE_API_URL || 'http://localhost:8000'
const api = axios.create({ baseURL: API })

export default function App() {
  const [tab, setTab] = useState('upload')
  const [clipLength, setClipLength] = useState(30)
  const [file, setFile] = useState(null)
  const [youtube, setYoutube] = useState('')
  const [streamUrl, setStreamUrl] = useState('')
  const [streamId, setStreamId] = useState('')
  const [job, setJob] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [health, setHealth] = useState(null)
  const [selected, setSelected] = useState(null)
  const inputRef = useRef(null)

  useEffect(() => { api.get('/api/health').then(r => setHealth(r.data)).catch(() => setHealth({ok:false})) }, [])
  useEffect(() => {
    if (!job?.id || ['completed','failed'].includes(job.status)) return
    const timer = setInterval(async () => {
      try { const { data } = await api.get(`/api/jobs/${job.id}`); setJob(data) } catch {}
    }, 1800)
    return () => clearInterval(timer)
  }, [job?.id, job?.status])

  const submit = async (request) => {
    setBusy(true); setError(''); setJob(null); setSelected(null)
    try { const { data } = await request(); setJob(data) }
    catch (e) { setError(e.response?.data?.detail || e.message || 'Something went wrong') }
    finally { setBusy(false) }
  }
  const upload = async () => {
    if (!file) return setError('Please choose a video first.')
    setBusy(true); setError(''); setJob(null); setSelected(null)
    try {
      const chunkSize = 8 * 1024 * 1024
      const totalChunks = Math.ceil(file.size / chunkSize)
      const { data: session } = await api.post('/api/uploads/start', {
        filename: file.name,
        file_size: file.size,
        clip_length: clipLength,
        total_chunks: totalChunks
      }, { timeout: 30000 })

      for (let index = 0; index < totalChunks; index++) {
        const part = file.slice(index * chunkSize, Math.min(file.size, (index + 1) * chunkSize))
        const form = new FormData()
        form.append('chunk_index', String(index))
        form.append('file', part, file.name + '.part')
        let uploaded = false
        let lastError
        for (let attempt = 1; attempt <= 3 && !uploaded; attempt++) {
          try {
            await api.post(`/api/uploads/${session.upload_id}/chunk`, form, { timeout: 120000 })
            uploaded = true
          } catch (err) {
            lastError = err
            if (attempt < 3) await new Promise(resolve => setTimeout(resolve, 1200 * attempt))
          }
        }
        if (!uploaded) throw lastError
      }
      const { data } = await api.post(`/api/uploads/${session.upload_id}/complete`, {}, { timeout: 120000 })
      setJob(data)
    } catch (e) {
      setError(e.response?.data?.detail || e.message || 'Video upload failed. Please retry.')
    } finally {
      setBusy(false)
    }
  }
  const fromYoutube = () => {
    if (!youtube.trim()) return setError('Paste a YouTube URL first.')
    return submit(() => api.post('/api/jobs/youtube', {url:youtube, clip_length:clipLength}))
  }
  const startStream = async () => {
    setError(''); setBusy(true)
    try { const {data} = await api.post('/api/streams/start', {url:streamUrl}); setStreamId(data.stream_id) }
    catch(e) { setError(e.response?.data?.detail || e.message) }
    finally { setBusy(false) }
  }
  const stopStream = async () => {
    setBusy(true); setError('')
    try { const {data} = await api.post(`/api/streams/${streamId}/stop?clip_length=${clipLength}`); setJob(data); setStreamId('') }
    catch(e) { setError(e.response?.data?.detail || e.message) }
    finally { setBusy(false) }
  }
  const reset = () => { setJob(null); setFile(null); setSelected(null); setError('') }
  const mediaUrl = (url) => `${API}${url}`

  return <div className="app-shell">
    <header className="topbar"><a className="brand" href="#"><span className="brand-icon"><Scissors size={19}/></span><span>clipwhale<span className="brand-ai">.ai</span></span></a><div className="top-right"><span className={`status-dot ${health?.ok ? 'online':''}`}></span><span>{health?.ok ? 'API connected':'API offline'}</span><a className="docs-link" href={`${API}/docs`} target="_blank">API Docs ↗</a></div></header>
    <main className="main-wrap">
      <section className="hero"><div className="eyebrow"><Sparkles size={14}/> AI-POWERED VIDEO REPURPOSING</div><h1>Long videos.<br/><span>Short attention spans.</span></h1><p className="hero-copy">Find the moments people want to watch. Turn any supported video into scroll-stopping short clips, automatically.</p><div className="feature-pills"><span><Zap size={14}/> Smart highlights</span><span><Subtitles size={14}/> Auto captions</span><span><Film size={14}/> Vertical 9:16</span></div></section>
      <section className="workspace">
        <div className="workspace-head"><div><div className="section-kicker">CREATE CLIPS</div><h2>Bring your video</h2></div><div className="step-badge"><span>01</span> SOURCE</div></div>
        <div className="tabs">
          <button className={tab==='upload'?'active':''} onClick={()=>setTab('upload')}><UploadCloud size={16}/> Upload video</button>
          <button className={tab==='youtube'?'active':''} onClick={()=>setTab('youtube')}><Link2 size={16}/> YouTube URL</button>
          <button className={tab==='live'?'active':''} onClick={()=>setTab('live')}><Radio size={16}/> Live stream</button>
        </div>
        {tab==='upload' && <div className="source-panel"><input ref={inputRef} type="file" accept="video/*" hidden onChange={e=>setFile(e.target.files?.[0]||null)}/><button className={`dropzone ${file?'has-file':''}`} onClick={()=>inputRef.current?.click()}><span className="upload-icon"><UploadCloud size={25}/></span><strong>{file ? file.name : 'Drop your video here'}</strong><span>{file ? `${(file.size/1024/1024).toFixed(1)} MB · Click to replace` : 'or browse files from your device'}</span><small>MP4, MOV, MKV, WEBM · Up to 2 GB</small></button><button className="primary-btn" disabled={!file||busy} onClick={upload}>{busy?<LoaderCircle className="spin" size={17}/>:<Sparkles size={17}/>} Find my best clips</button></div>}
        {tab==='youtube' && <div className="source-panel"><label className="field-label">YOUTUBE VIDEO LINK</label><div className="url-field"><Link2 size={18}/><input value={youtube} onChange={e=>setYoutube(e.target.value)} placeholder="https://www.youtube.com/watch?v=..."/></div><p className="helper">Public videos only, and only where downloading/processing is permitted.</p><button className="primary-btn" disabled={!youtube.trim()||busy} onClick={fromYoutube}>{busy?<LoaderCircle className="spin" size={17}/>:<Sparkles size={17}/>} Find my best clips</button></div>}
        {tab==='live' && <div className="source-panel"><label className="field-label">LIVE STREAM URL</label><div className="url-field"><Radio size={18}/><input value={streamUrl} onChange={e=>setStreamUrl(e.target.value)} placeholder="https://www.youtube.com/watch?v=... (YouTube Live)"/></div><p className="helper">Paste a public YouTube Live URL while it is live. Start capture, let it record, then stop to generate clips. Direct HLS stream URLs are also supported.</p>{streamId ? <button className="stop-btn" disabled={busy} onClick={stopStream}><span className="recording-dot"/> Stop capture & generate clips</button> : <button className="primary-btn" disabled={!streamUrl.trim()||busy} onClick={startStream}>{busy?<LoaderCircle className="spin" size={17}/>:<Radio size={17}/>} Start live capture</button>}</div>}
        <div className="settings-row"><div><span className="field-label">CLIP DURATION</span><div className="duration-options">{[15,30,45,60].map(n=><button key={n} className={clipLength===n?'chosen':''} onClick={()=>setClipLength(n)}>{n}s</button>)}</div></div><div className="format-note"><span className="format-icon">▯</span><div><b>Vertical format</b><small>9:16 · 720 × 1280</small></div></div></div>
        {error && <div className="error-box"><AlertCircle size={17}/>{error}</div>}
      </section>

      {job && <section className="results-section"><div className="results-heading"><div><div className="section-kicker">YOUR PROJECT</div><h2>{job.status==='completed'?'Your clips are ready':job.status==='failed'?'Something went wrong':'Working on your video'}</h2></div><button className="text-btn" onClick={reset}><RefreshCw size={15}/> New project</button></div>
        {job.status!=='completed' && job.status!=='failed' && <div className="progress-card"><div className="progress-top"><span><LoaderCircle size={16} className="spin"/> {job.message || 'Processing...'}</span><b>{job.progress||0}%</b></div><div className="progress-track"><div style={{width:`${job.progress||0}%`}}/></div><small>Keep this page open while clips are being generated.</small></div>}
        {job.status==='failed' && <div className="error-box"><AlertCircle size={18}/>{job.error || 'Processing failed'}</div>}
        {job.status==='completed' && <><div className="success-line"><CheckCircle2 size={17}/> {job.clips?.length || 0} clips generated <span>·</span> Original duration {Math.round(job.duration||0)} sec</div><div className="clip-grid">{job.clips?.map((clip,i)=><article className={`clip-card ${selected?.id===clip.id?'selected':''}`} key={clip.id}><div className="clip-preview"><video src={mediaUrl(clip.url)} controls playsInline preload="metadata"/><span className="clip-number">CLIP {String(i+1).padStart(2,'0')}</span><span className="score">{clip.score} score</span></div><div className="clip-info"><div className="clip-meta"><span><Clock3 size={13}/>{Math.round(clip.end-clip.start)} sec</span><span>From {Math.floor(clip.start/60)}:{String(Math.floor(clip.start%60)).padStart(2,'0')}</span></div>{clip.transcript && <p className="transcript">“{clip.transcript.slice(0,125)}{clip.transcript.length>125?'…':''}”</p>}<a className="download-btn" href={mediaUrl(clip.url)} download><Download size={15}/> Download MP4</a></div></article>)}</div></>}
      </section>}
      <section className="how-section"><div className="section-kicker">THE MAGIC, SIMPLIFIED</div><h2>Three steps. Zero scrubbing.</h2><div className="how-grid"><div><span>01</span><h3>Drop a video</h3><p>Upload a file, add a supported YouTube link, or capture a live stream.</p></div><div><span>02</span><h3>AI finds moments</h3><p>Speech, scene changes and audio energy help rank promising moments.</p></div><div><span>03</span><h3>Export your clips</h3><p>Get vertical MP4s ready for your editing workflow and social platforms.</p></div></div></section>
      <footer><span className="brand small"><span className="brand-icon"><Scissors size={15}/></span>clipwhale<span className="brand-ai">.ai</span></span><span>Made for creators · Use content you have permission to process</span></footer>
    </main>
  </div>
}
