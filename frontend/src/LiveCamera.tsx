import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { api, ApiError } from './api'
import type { Camera, PtzAction, Session } from './api'
import { startLiveStream } from './live-stream'
import type { StreamState } from './live-stream'
import ManualRecording from './ManualRecording'

const stateLabels: Record<StreamState, string> = {
  connecting: 'Connecting', live: 'Live', offline: 'Offline', unsupported: 'Unsupported browser', expired: 'Session expired', denied: 'Connection denied',
}
// Shown over the picture only while there is none. Recovery itself is automatic.
const explanations: Partial<Record<StreamState, string>> = {
  offline: 'No video right now. Reconnecting automatically…',
  unsupported: 'This browser cannot play the camera video. Try another browser.',
  denied: 'Open the console at its usual address to watch video.',
}
const zoomLevels = ['1', '1.5', '2', '3'] as const

type Zoom = typeof zoomLevels[number]
type Media = {
  state: StreamState; audio: boolean; muted: boolean; zoom: Zoom; snapshotError: string
  snapshot: () => void; toggleMute: () => void; setZoom: (zoom: Zoom) => void
}

function StreamViewer({ name, configured, onExpired, children, diagnostics, onSettings }: { name: string; configured: boolean; onExpired: () => void; children: (media?: Media) => ReactNode; diagnostics?: ReactNode; onSettings?: () => void }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<StreamState>('connecting')
  const [audio, setAudio] = useState(false)
  const [muted, setMuted] = useState(true)
  const [snapshotError, setSnapshotError] = useState('')
  const [zoom, setZoom] = useState<Zoom>('1')
  const [needsPlay, setNeedsPlay] = useState(false)
  const generation = useRef(0)
  const urls = useRef(new Set<string>())
  useEffect(() => {
    if (!configured) return
    const video = videoRef.current!
    // Fast recovery first, then one attempt per 30 seconds for a long outage.
    const retryDelays = [1000, 2000, 4000]
    let retries = 0
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    let healthyTimer: ReturnType<typeof setTimeout> | undefined
    let dispose: (() => void) | undefined
    let streamState: StreamState = 'connecting'
    let userPaused = false
    let started = false
    let stopped = false
    const available = () => !document.hidden && navigator.onLine !== false
    const terminal = () => ['expired', 'denied', 'unsupported'].includes(streamState)
    function clearRetry() { clearTimeout(retryTimer); retryTimer = undefined }
    function clearHealthy() { clearTimeout(healthyTimer); healthyTimer = undefined }
    function markHealthy() {
      if (healthyTimer !== undefined || !available() || userPaused || streamState !== 'live') return
      healthyTimer = setTimeout(() => {
        healthyTimer = undefined
        if (!stopped && available() && !userPaused && streamState === 'live') retries = 0
      }, 30000)
    }
    function release() {
      clearHealthy()
      ++generation.current
      dispose?.(); dispose = undefined
      urls.current.forEach(url => URL.revokeObjectURL(url))
      urls.current.clear()
    }
    function scheduleRetry() {
      if (stopped || !available() || userPaused || terminal()) return
      if (!started) { connect(); return }
      if (streamState !== 'offline' || retryTimer !== undefined) return
      retryTimer = setTimeout(() => {
        retryTimer = undefined
        if (stopped || !available() || userPaused || streamState !== 'offline') return
        retries = Math.min(retries + 1, retryDelays.length)
        connect()
      }, retryDelays[retries] ?? 30000)
    }
    function connect() {
      clearRetry()
      release()
      started = true
      streamState = 'connecting'
      const current = generation.current
      video.muted = true
      setMuted(true); setAudio(false); setSnapshotError(''); setZoom('1'); setNeedsPlay(false)
      dispose = startLiveStream(video, {
        state: value => {
          if (stopped || generation.current !== current) return
          streamState = value
          setState(value)
          if (value === 'live') { markHealthy(); setNeedsPlay(false) }
          else clearHealthy()
          if (value === 'offline') scheduleRetry()
          else clearRetry()
        },
        audio: value => { if (!stopped && generation.current === current) setAudio(value) },
        paused: value => {
          if (stopped || generation.current !== current) return
          userPaused = value
          setNeedsPlay(value)
          if (value) clearRetry()
          else scheduleRetry()
        },
        blocked: () => { if (!stopped && generation.current === current) setNeedsPlay(true) },
        expired: () => { if (!stopped && generation.current === current) onExpired() },
      })
    }
    function offline() {
      clearRetry()
      if (terminal() || !started) return
      release()
      streamState = 'offline'
      setState('offline'); setAudio(false)
    }
    function visibility() {
      if (document.hidden) { clearRetry(); clearHealthy() }
      else { markHealthy(); scheduleRetry() }
    }
    window.addEventListener('offline', offline)
    window.addEventListener('online', scheduleRetry)
    document.addEventListener('visibilitychange', visibility)
    if (available()) connect()
    else if (navigator.onLine === false) setState('offline')
    return () => {
      stopped = true
      clearRetry()
      window.removeEventListener('offline', offline)
      window.removeEventListener('online', scheduleRetry)
      document.removeEventListener('visibilitychange', visibility)
      release()
    }
  }, [attempt, configured, name, onExpired])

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
  function play() {
    const video = videoRef.current
    if (!video || state === 'offline') { setAttempt(n => n + 1); return }
    // Resume at the newest picture, not where the video was paused.
    if (video.buffered?.length) video.currentTime = Math.max(video.currentTime, video.buffered.end(video.buffered.length - 1) - 0.5)
    void video.play().catch(() => setNeedsPlay(true))
  }
  function toggleMute() {
    if (!audio || !videoRef.current) return
    videoRef.current.muted = !videoRef.current.muted
    setMuted(videoRef.current.muted)
  }
  return <>
    {configured ? <section className="viewer" aria-label="Camera video">
      <div className="viewer-top"><span className="viewer-name">{name}</span>{diagnostics}<span className="status-chip" role="status">{stateLabels[state]}</span></div>
      <div className="video-clip"><video ref={videoRef} className={`live-video zoom-${zoom.replace('.', '-')}`} autoPlay muted={muted} playsInline aria-label="Configured camera stream" />
        {needsPlay ? <div className="video-overlay"><button className="primary" onClick={play}>Play</button></div>
          : explanations[state] && <p className="video-overlay">{explanations[state]}</p>}</div>
    </section> : <section className="viewer" aria-label="Offline video placeholder">
      <div className="viewer-top"><span className="viewer-name">{name}</span>{diagnostics}<span className="status-chip">No stream</span></div>
      <div className="viewer-empty"><h2>Camera not connected</h2><p>No live feed yet. Open Settings to see what needs attention.</p>{onSettings && <button onClick={onSettings}>Set up camera</button>}</div>
    </section>}
    {children(configured ? { state, audio, muted, zoom, snapshotError, snapshot, toggleMute, setZoom } : undefined)}
  </>
}

function PtzControls({ camera, session, onExpired, open, onClose }: { camera?: Camera; session: Session; onExpired: () => void; open: boolean; onClose: () => void }) {
  const supported = camera?.mode === 'live' && camera.capabilities.some(c => c.id === 'ptz' && c.state === 'supported')
  const reason = camera?.capabilities.find(c => c.id === 'ptz')?.reason ?? 'Pan & tilt is not available yet.'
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
    if (stop ? stopLock.current || !(supported || moveLock.current || uncertain) : !open || !supported || moveLock.current || stopLock.current || uncertain) return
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
  const stopButton = <button className="ptz-stop" aria-describedby="ptz-reason" disabled={stopping || !(supported || moving || uncertain)} onClick={() => { void send('stop') }}><ControlIcon name="stop" />{stopping ? 'Stopping…' : 'Stop'}</button>
  return <>
    <ControlPanel id="ptz" title="Pan & tilt" open={open} onClose={onClose}>
      <div className="ptz-layout">
        <div className="dpad" role="group" aria-label="Pan and tilt controls">{([
          ['up', 'Tilt up', 'up'], ['left', 'Pan left', 'left'], ['right', 'Pan right', 'right'], ['down', 'Tilt down', 'down'],
        ] as const).map(([action, label, icon], index) => <button key={action} aria-label={label} aria-describedby="ptz-reason" className={`direction direction-${index}`}
          disabled={!supported || moving || stopping || uncertain} onKeyDown={event => { if (event.repeat) event.preventDefault() }}
          onClick={() => { void send(action) }}><ControlIcon name={icon} /></button>)}
          <div className="dpad-stop">{stopButton}</div>
        </div>
        <div className="ptz-options"><label>Step duration <select value={stepMs} disabled={!supported || moving || stopping || uncertain} onChange={e => setStepMs(Number(e.target.value))}>
          <option value={100}>100 ms</option><option value={250}>250 ms (default)</option>
        </select></label><p className="fine">One click, one bounded step + automatic Stop. No hold-to-move. Camera fallback timeout ≤ 1 s.</p></div>
      </div>
      <details className="control-details"><summary>Movement availability & safety</summary><p className="fine" id="ptz-reason">{reason}</p></details>
      {message && <p role={uncertain ? 'alert' : 'status'} className={uncertain ? 'error-message' : 'info-message'}>{message}</p>}
    </ControlPanel>
    {!open && (moving || stopping || uncertain) && <div className="ptz-safety"><p role={uncertain ? 'alert' : 'status'}>{uncertain ? message : 'A bounded step is pending. Stop remains available.'}</p>{stopButton}</div>}
  </>
}

type PanelId = 'ptz' | 'record' | 'more'

function ControlIcon({ name }: { name: string }) {
  const paths: Record<string, ReactNode> = {
    ptz: <path d="M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3" />,
    snapshot: <><path d="m8 6 2-3h4l2 3h4v14H4V6Z" /><circle cx="12" cy="13" r="4" /></>,
    audio: <><path d="m11 4-6 5H2v6h3l6 5Z" /><path d="M15 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14" /></>,
    muted: <><path d="m11 4-6 5H2v6h3l6 5Z" /><path d="m16 9 6 6m0-6-6 6" /></>,
    record: <><rect x="3" y="5" width="18" height="14" rx="3" /><circle cx="12" cy="12" r="4" /></>,
    more: <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
    close: <path d="m6 6 12 12M6 18 18 6" />,
    stop: <rect x="5" y="5" width="14" height="14" rx="2" />,
    up: <path d="m6 15 6-6 6 6" />, down: <path d="m6 9 6 6 6-6" />,
    left: <path d="m15 6-6 6 6 6" />, right: <path d="m9 6 6 6-6 6" />,
  }
  return <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>
}

function ControlPanel({ id, title, open, onClose, children }: { id: PanelId; title: string; open: boolean; onClose: () => void; children: ReactNode }) {
  return <section id={`live-panel-${id}`} className={`control-panel panel-${id}`} hidden={!open} aria-labelledby={`live-title-${id}`}>
    <div className="panel-heading"><h2 id={`live-title-${id}`} tabIndex={-1}>{title}</h2><button className="panel-close" onClick={onClose} aria-label={`Close ${title.toLowerCase()}`}><ControlIcon name="close" /></button></div>
    <div className="panel-body">{children}</div>
  </section>
}

type LiveProps = { camera?: Camera; session: Session; onExpired: () => void; diagnostics?: ReactNode; onSettings?: () => void }

function ControlDeck({ camera, session, onExpired, media }: LiveProps & { media?: Media }) {
  const [panel, setPanel] = useState<PanelId | null>(null)
  const deck = useRef<HTMLDivElement>(null)
  const triggers = useRef<Partial<Record<PanelId, HTMLButtonElement | null>>>({})
  useEffect(() => {
    if (panel) deck.current?.querySelector<HTMLHeadingElement>(`#live-title-${panel}`)?.focus({ preventScroll: true })
  }, [panel])
  function close() {
    setPanel(null)
    if (panel) triggers.current[panel]?.focus({ preventScroll: true })
  }
  function toggle(id: PanelId) { if (panel === id) close(); else setPanel(id) }
  function trigger(id: PanelId, label: string, caption: string) {
    return <button ref={element => { triggers.current[id] = element }} aria-label={label} aria-expanded={panel === id} aria-controls={`live-panel-${id}`} onClick={() => toggle(id)}><ControlIcon name={id} /><span>{caption}</span></button>
  }
  const audioLabel = media?.audio ? media.muted ? 'Unmute' : 'Mute' : 'Audio'
  return <div className="control-deck" ref={deck} onKeyDown={event => { if (event.key === 'Escape' && panel) { event.preventDefault(); event.stopPropagation(); close() } }}>
    <div className="camera-toolbar" role="group" aria-label="Live camera controls">
      {trigger('ptz', 'Pan & tilt controls', 'Pan / tilt')}
      <button aria-label="Snapshot" disabled={media?.state !== 'live'} onClick={media?.snapshot} aria-describedby="snapshot-reason"><ControlIcon name="snapshot" /><span>Snapshot</span></button>
      <button aria-label={audioLabel} disabled={!media?.audio} onClick={media?.toggleMute} aria-pressed={media ? !media.muted : false} aria-describedby="audio-reason"><ControlIcon name={media?.muted === false ? 'audio' : 'muted'} /><span>{audioLabel}</span></button>
      {trigger('record', 'Recording controls', 'Record')}
      {trigger('more', 'More controls', 'More')}
      <span id="snapshot-reason" className="sr-only">Saves the full picture. Available while video is playing.</span>
      <span id="audio-reason" className="sr-only">{media?.audio ? 'Video starts muted.' : 'No sound is available right now.'}</span>
    </div>
    {media?.snapshotError && <p role="alert" className="error-message">{media.snapshotError}</p>}
    <div className="control-panels" aria-label="Controls below video">
      {/* Keep controllers mounted: hiding a panel must not clear a pending command or safety lock. */}
      <PtzControls camera={camera} session={session} onExpired={onExpired} open={panel === 'ptz'} onClose={close} />
      <ControlPanel id="record" title="Recording controls" open={panel === 'record'} onClose={close}><ManualRecording session={session} onExpired={onExpired} /></ControlPanel>
      <ControlPanel id="more" title="More" open={panel === 'more'} onClose={close}>
        <div className="more-row"><h3 id="zoom-label">Zoom</h3><div className="zoom-choices" role="group" aria-labelledby="zoom-label">{zoomLevels.map(level =>
          <button key={level} aria-pressed={(media?.state === 'live' ? media.zoom : '1') === level} disabled={media?.state !== 'live'} onClick={() => media?.setZoom(level)}>{level}×</button>)}</div></div>
        <div className="more-row"><h3>Auto tracking</h3><p className="fine">Turn on Motion Tracking in the Tapo app.</p></div>
      </ControlPanel>
    </div>
  </div>
}

export default function LiveCamera(props: LiveProps) {
  const { camera, onExpired } = props
  // A diagnostics GET failing does not change the active server configuration.
  // Keep video and its retry/terminal state; controls still receive no capabilities
  // until a fresh response arrives. Logout/navigation releases the remembered route.
  const playback = useRef({ name: 'Camera', configured: false })
  if (camera) playback.current = { name: camera.name, configured: camera.mode === 'live' }
  return <div className="live-workspace">
    {/* Keep the deck and PTZ safety state mounted through camera refresh failures. */}
    <StreamViewer name={playback.current.name} configured={playback.current.configured} onExpired={onExpired} diagnostics={props.diagnostics} onSettings={props.onSettings}>
      {media => <ControlDeck {...props} media={media} />}
    </StreamViewer>
  </div>
}
