import { useEffect, useRef, useState } from 'react'
import { api, ApiError, capabilityIds } from './api'
import type { Camera, CapabilityId, PtzAction, Session } from './api'
import { startLiveStream } from './live-stream'
import type { StreamState } from './live-stream'
import ManualRecording from './ManualRecording'

const labels: Record<CapabilityId, string> = {
  live_video: 'Live video', audio: 'Audio', ptz: 'Pan & tilt', manual_recording: 'Manual recording',
  motion_events: 'Motion events', auto_tracking: 'Auto tracking', snapshot: 'Snapshot',
}
const stateLabels: Record<StreamState, string> = {
  connecting: 'Connecting', live: 'Live', offline: 'Offline', unsupported: 'Unsupported browser', expired: 'Session expired', denied: 'Connection denied',
}
const explanations: Record<StreamState, string> = {
  connecting: 'Waiting for playable video. If autoplay is blocked, select Play video.',
  live: 'Playing video from the configured camera. Hardware has not been physically verified.',
  offline: 'Camera video is unavailable. Check the server configuration, then reconnect manually.',
  unsupported: 'This browser cannot play the negotiated stream. Try a browser with compatible MediaSource codecs.',
  expired: 'Your session has ended. Please sign in again.',
  denied: 'The server denied this stream origin. Open the console at its configured address.',
}

function StreamViewer({ name, onExpired }: { name: string; onExpired: () => void }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<StreamState>('connecting')
  const [audio, setAudio] = useState(false)
  const [muted, setMuted] = useState(true)
  const [snapshotError, setSnapshotError] = useState('')
  const [zoom, setZoom] = useState<'1' | '1.5' | '2' | '3'>('1')
  const generation = useRef(0)
  const urls = useRef(new Set<string>())
  useEffect(() => {
    const video = videoRef.current!
    const current = ++generation.current
    setMuted(true); setSnapshotError(''); setZoom('1')
    const dispose = startLiveStream(video, {
      state: value => { if (generation.current === current) setState(value) },
      audio: value => { if (generation.current === current) setAudio(value) },
      expired: onExpired,
    })
    return () => {
      ++generation.current
      dispose()
      urls.current.forEach(url => URL.revokeObjectURL(url))
      urls.current.clear()
    }
  }, [attempt, onExpired])

  function snapshot() {
    const video = videoRef.current
    if (!video || state !== 'live' || video.paused || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return
    const current = generation.current
    setSnapshotError('')
    try {
      const canvas = document.createElement('canvas')
      canvas.width = video.videoWidth; canvas.height = video.videoHeight
      const context = canvas.getContext('2d')
      if (!context) throw new Error('No canvas')
      context.drawImage(video, 0, 0, canvas.width, canvas.height)
      canvas.toBlob(blob => {
        if (generation.current !== current) return
        if (!blob) { setSnapshotError('Snapshot could not be created. Please try again.'); return }
        let url: string | undefined
        try {
          url = URL.createObjectURL(blob)
          urls.current.add(url)
          const link = document.createElement('a')
          link.href = url; link.download = 'camera-snapshot.jpg'
          document.body.append(link); link.click(); link.remove()
        } catch { setSnapshotError('Snapshot could not be created. Please try again.') }
        finally {
          if (url) {
            const downloadUrl = url
            setTimeout(() => { if (urls.current.delete(downloadUrl)) URL.revokeObjectURL(downloadUrl) }, 0)
          }
        }
      }, 'image/jpeg', 0.92)
    } catch { setSnapshotError('Snapshot could not be created. Please try again.') }
  }
  function toggleMute() {
    if (!audio || !videoRef.current) return
    videoRef.current.muted = !videoRef.current.muted
    setMuted(videoRef.current.muted)
  }
  return <>
    <section className="viewer" aria-label="Camera video">
      <div className="viewer-top"><span>{name}</span><span className="status-chip" role="status">{stateLabels[state]}</span></div>
      <div className="video-clip"><video ref={videoRef} className={`live-video zoom-${zoom.replace('.', '-')}`} autoPlay muted={muted} playsInline aria-label="Configured camera stream" /></div>
      <div className="stream-status"><p>{explanations[state]}</p>
        <div className="internet-actions"><button onClick={() => setAttempt(n => n + 1)} disabled={state === 'expired'}>Reconnect video</button>
          {state === 'connecting' && <button onClick={() => { void videoRef.current?.play().catch(() => {}) }}>Play video</button>}
        </div>
      </div>
    </section>
    <div className="media-controls" aria-label="Media controls">
      <div className="disabled-control"><label>Browser digital zoom<select aria-describedby="zoom-reason" disabled={state !== 'live'} value={state === 'live' ? zoom : '1'} onChange={event => { if (state === 'live') setZoom(event.target.value as typeof zoom) }}><option value="1">1×</option><option value="1.5">1.5×</option><option value="2">2×</option><option value="3">3×</option></select></label><p id="zoom-reason">Browser-only center crop while playing. No camera movement or network commands.</p></div>
      <div className="disabled-control"><button disabled={state !== 'live'} onClick={snapshot} aria-describedby="snapshot-reason">Snapshot</button><p id="snapshot-reason">Downloads the full, unzoomed playing frame as JPEG; requires playable video.</p></div>
      <div className="disabled-control"><button disabled={!audio} onClick={toggleMute} aria-describedby="audio-reason">{audio ? muted ? 'Unmute' : 'Mute' : 'Audio'}</button><p id="audio-reason">{audio ? 'Audio was negotiated. Video starts muted.' : 'No playable audio has been negotiated.'}</p></div>
    </div>
    {snapshotError && <p role="alert" className="error-message">{snapshotError}</p>}
  </>
}

function PtzControls({ camera, session, onExpired }: { camera?: Camera; session: Session; onExpired: () => void }) {
  const supported = camera?.mode === 'live' && camera.capabilities.some(c => c.id === 'ptz' && c.state === 'supported')
  const reason = camera?.capabilities.find(c => c.id === 'ptz')?.reason ?? 'Capability not verified. No hardware evidence is available.'
  const [stepMs, setStepMs] = useState(250)
  const [moving, setMoving] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [message, setMessage] = useState('')
  const moveLock = useRef(false)
  const stopLock = useRef(false)
  const mounted = useRef(false)
  const sequence = useRef(0)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; ++sequence.current } }, [])

  async function send(action: PtzAction) {
    const stop = action === 'stop'
    if (stop ? stopLock.current || !(supported || moveLock.current || uncertain) : !supported || moveLock.current || stopLock.current || uncertain) return
    if (stop) { stopLock.current = true; setStopping(true) }
    else { moveLock.current = true; setMoving(true) }
    const current = ++sequence.current
    setMessage('')
    try {
      await api.ptz(stop ? { action } : { action, duration_ms: stepMs }, session.csrf_token)
      if (!mounted.current || sequence.current !== current) return
      setUncertain(false)
      setMessage(stop ? 'Stop accepted. Physical movement has not been verified.' : 'Step accepted. The server bounds movement and sends Stop automatically.')
    } catch (error) {
      if (!mounted.current) return
      if (error instanceof ApiError && (error.status === 401 || (session.auth_disabled && error.status === 403))) { onExpired(); return }
      if (sequence.current !== current) return
      setUncertain(true)
      const failure = error instanceof ApiError && error.status ? `Command failed (HTTP ${error.status}).` : 'Command response was not confirmed.'
      setMessage(`${failure} Movement status is uncertain. Use Stop before trying another step.`)
    } finally {
      if (stop) stopLock.current = false
      else moveLock.current = false
      if (mounted.current) { if (stop) setStopping(false); else setMoving(false) }
    }
  }
  return <section className="card"><div className="card-heading"><h2>Pan & tilt</h2><span className="subtle-label">{supported ? 'BOUNDED STEPS' : 'DISABLED'}</span></div>
    <label>Step duration <select value={stepMs} disabled={!supported || moving || stopping || uncertain} onChange={e => setStepMs(Number(e.target.value))}>
      <option value={100}>100 ms</option><option value={250}>250 ms (default)</option>
    </select></label>
    <p className="muted compact">Each click requests one step and Stop. A shorter pulse limits requested movement, not motor pitch. The camera-side fallback timeout is at most 1 s.</p>
    <div className="dpad" role="group" aria-label="Pan and tilt controls">{([
      ['up', 'Tilt up', '↑'], ['left', 'Pan left', '←'], ['stop', 'Stop', '■'], ['right', 'Pan right', '→'], ['down', 'Tilt down', '↓'],
    ] as const).map(([action, label, icon], index) => <button key={action} aria-label={label} aria-describedby="ptz-reason" className={`direction direction-${index}`}
      disabled={action === 'stop' ? stopping || !(supported || moving || uncertain) : !supported || moving || stopping || uncertain} onClick={() => { void send(action) }}>{icon}</button>)}</div>
    <p className="fine" id="ptz-reason">{reason}</p>
    {message && <p role={uncertain ? 'alert' : 'status'} className={uncertain ? 'error-message' : 'info-message'}>{message}</p>}
    <div className="disabled-control"><button disabled aria-describedby="tracking-reason">Auto tracking</button><p id="tracking-reason">{camera?.mode === 'demo' ? camera.capabilities.find(c => c.id === 'auto_tracking')?.reason : 'Use the Tapo app to enable Motion Tracking and Person Detection. For camera-side event clips, select Detection Recording in the microSD recording schedule.'}</p></div>
  </section>
}

export default function LiveCamera({ camera, session, onExpired, onRefresh, refreshing = false }: {
  camera?: Camera; session: Session; onExpired: () => void; onRefresh: () => void; refreshing?: boolean
}) {
  const configured = camera?.mode === 'live'
  const reason = (id: CapabilityId) => camera?.capabilities.find(c => c.id === id)?.reason || 'Capability not verified. No hardware evidence is available.'
  return <div className="live-grid"><div className="live-main">
    {configured ? <StreamViewer key={camera.name} name={camera.name} onExpired={onExpired} /> : <>
      <section className="viewer" aria-label="Offline video placeholder"><div className="viewer-top"><span>{camera?.name ?? 'Camera'}</span><span className="status-chip">No stream</span></div>
        <div className="viewer-empty"><h2>No video source configured</h2><p>This is an offline placeholder, not a live feed.<br />No camera or simulated footage is being displayed.</p><span className="outline-badge">HARDWARE NOT VERIFIED</span></div>
      </section>
      <div className="media-controls" aria-label="Media controls">{(['snapshot', 'audio'] as const).map(id => <div key={id} className="disabled-control"><button disabled aria-describedby={`control-${id}`}>{labels[id]}</button><p id={`control-${id}`}>{reason(id)}</p></div>)}</div>
    </>}
    <ManualRecording session={session} onExpired={onExpired} />
    <section className="card capabilities-card"><div className="card-heading"><h2>Camera capabilities</h2><button onClick={onRefresh} disabled={refreshing}>{refreshing ? 'Refreshing camera…' : 'Refresh camera'}</button></div>
      <details><summary>Capabilities & diagnostics</summary><p className="muted compact">Server-reported capabilities, not physical hardware verification. Unavailable pan & tilt discovery retries automatically a few times.</p>
      <div className="capability-list">{capabilityIds.map(id => {
        const cap = camera?.capabilities.find(c => c.id === id)
        return <div className="capability" key={id}><div><strong>{cap?.name ?? labels[id]}</strong><p>{reason(id)}</p></div><span className="unknown-badge">{cap?.state === 'supported' ? 'Supported' : cap?.state === 'unsupported' ? 'Unsupported' : cap?.state === 'temporarily_unavailable' ? 'Temporarily unavailable' : 'Unknown'}</span></div>
      })}</div>
      </details></section>
  </div><div className="live-side">
    <PtzControls camera={camera} session={session} onExpired={onExpired} />
    <details className="card"><summary>Connection details</summary><dl className="diagnostics">{[
      ['Mode', camera?.mode ?? 'Unavailable'], ['Connection', camera?.connection.replaceAll('_', ' ') ?? 'Unavailable'], ['Hardware', 'Not verified'],
      ['Model', camera?.model ?? 'Unverified'], ['Firmware', camera?.firmware ?? 'Unverified'],
    ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><p className="fine">{camera?.message ?? 'Waiting for camera diagnostics. No connection has been assumed.'}</p></details>
  </div></div>
}
