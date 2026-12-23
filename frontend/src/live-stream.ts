// Only codec preferences cross this boundary. Camera URLs and credentials never enter the browser.
export const streamCodecs = ['avc1.640029', 'avc1.64002A', 'avc1.640033', 'mp4a.40.2', 'mp4a.40.5', 'flac', 'opus'] as const
const h264Profiles = ['avc1.42E01E', 'avc1.4D401F', 'avc1.640029', 'avc1.64002A', 'avc1.640033']
export const MAX_PENDING_BYTES = 8 * 1024 * 1024
export type StreamState = 'connecting' | 'live' | 'offline' | 'unsupported' | 'expired' | 'denied'
type Callbacks = { state: (state: StreamState) => void; audio: (available: boolean) => void; expired: () => void; paused?: (paused: boolean) => void; blocked?: () => void }
const PLAYBACK_TIMEOUT_MS = 15000

export function liveSocketUrl() {
  const url = new URL('/api/live/ws', window.location.origin)
  url.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.href
}

export function startLiveStream(video: HTMLVideoElement, callbacks: Callbacks): () => void {
  let closed = false
  let socket: WebSocket | undefined
  let media: MediaSource | undefined
  let source: SourceBuffer | undefined
  let objectUrl: string | undefined
  let mime: string | undefined
  let pending: ArrayBuffer[] = []
  let pendingBytes = 0 // Includes the append currently in flight.
  let inFlightBytes = 0
  let lastPrune = 0
  let timeout: ReturnType<typeof setTimeout> | undefined
  let hasPlayed = false
  let userPaused = false

  function clearDeadline() { clearTimeout(timeout); timeout = undefined }
  function armDeadline() {
    // Repeated waiting/stalled events must not extend an existing deadline.
    if (!closed && !userPaused && timeout === undefined) timeout = setTimeout(failed, PLAYBACK_TIMEOUT_MS)
  }

  function cleanup() {
    if (closed) return
    closed = true
    clearDeadline()
    if (socket) {
      socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null
      socket.close()
    }
    media?.removeEventListener('sourceopen', initialize)
    media?.removeEventListener('sourceclose', mediaClosed)
    source?.removeEventListener('updateend', updated)
    source?.removeEventListener('error', failed)
    video.removeEventListener('playing', playing)
    video.removeEventListener('waiting', waiting)
    video.removeEventListener('stalled', waiting)
    video.removeEventListener('pause', paused)
    video.removeEventListener('play', resumed)
    video.removeEventListener('error', failed)
    video.removeEventListener('ended', failed)
    video.removeEventListener('emptied', waiting)
    try { if (source?.updating) source.abort() } catch { /* Already detached. */ }
    try { if (media?.readyState === 'open') media.endOfStream() } catch { /* Already detached. */ }
    video.pause()
    video.removeAttribute('src')
    video.load()
    if (objectUrl) URL.revokeObjectURL(objectUrl)
    pending = []; pendingBytes = 0; inFlightBytes = 0
  }
  function fail(state: StreamState) {
    if (closed) return
    cleanup()
    callbacks.audio(false)
    callbacks.state(state)
    if (state === 'expired') callbacks.expired()
  }
  function failed() { fail('offline') }
  function mediaClosed() { if (!closed) failed() }
  function playing() {
    if (closed || video.paused || !source || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return
    hasPlayed = true
    clearDeadline()
    callbacks.state('live') // Never inferred from socket open, codec negotiation or buffered bytes.
  }
  function waiting() {
    if (closed) return
    callbacks.state('connecting')
    if (hasPlayed) armDeadline()
  }
  function paused() {
    if (closed) return
    // Background tabs may be paused by the browser, not by the operator.
    // Keep recovery armed so returning after idle does not require a reload.
    if (document.hidden && !userPaused) { waiting(); return }
    userPaused = true
    clearDeadline()
    callbacks.paused?.(true)
    callbacks.state('connecting')
  }
  function resumed() {
    if (closed) return
    userPaused = false
    callbacks.paused?.(false)
    armDeadline() // A user resume must also reach playable video within a bounded time.
  }
  function playRejected(error: unknown) {
    // Only an autoplay refusal needs a person; aborted plays are normal during cleanup.
    if (closed || !(error instanceof DOMException) || error.name !== 'NotAllowedError') return
    clearDeadline()
    callbacks.blocked?.()
  }
  function updated() {
    pendingBytes -= inFlightBytes
    inFlightBytes = 0
    if (!closed && !userPaused && video.paused && source?.buffered.length) void video.play().catch(playRejected)
    pump()
  }
  function pump() {
    if (closed || !source || source.updating || media?.readyState !== 'open') return
    try {
      // Appends and removals share this single serialized operation queue.
      const cutoff = video.currentTime - 10
      if (source.buffered.length && cutoff > lastPrune + 1 && source.buffered.start(0) < cutoff) {
        lastPrune = cutoff
        source.remove(0, cutoff)
        return
      }
      const chunk = pending.shift()
      if (chunk) {
        inFlightBytes = chunk.byteLength
        source.appendBuffer(chunk)
      }
    } catch { failed() } // Includes quota/decode errors. Never surface upstream/browser error text.
  }
  function initialize() {
    if (closed || !mime || source || media?.readyState !== 'open') return
    try {
      source = media.addSourceBuffer(mime)
      source.addEventListener('updateend', updated)
      source.addEventListener('error', failed)
      pump()
    } catch { fail('unsupported') }
  }

  callbacks.state('connecting')
  callbacks.audio(false)
  video.muted = true
  video.playsInline = true
  try {
    const managed = (window as Window & { ManagedMediaSource?: typeof MediaSource }).ManagedMediaSource
    const candidates = [window.MediaSource, managed].filter((candidate): candidate is typeof MediaSource => !!candidate)
    const Constructor = candidates.find(candidate => h264Profiles.some(codec => candidate.isTypeSupported(`video/mp4; codecs="${codec}"`)))
    if (!Constructor || !window.WebSocket) { fail('unsupported'); return cleanup }
    // go2rtc uses avc1.640029 as the H.264 capability token, not the actual profile.
    // The returned MIME is checked separately before creating a SourceBuffer.
    const offered = streamCodecs.filter(codec => codec === 'avc1.640029' || Constructor.isTypeSupported(`video/mp4; codecs="${codec}"`))
    media = new Constructor()
    media.addEventListener('sourceopen', initialize)
    media.addEventListener('sourceclose', mediaClosed)
    video.addEventListener('playing', playing)
    video.addEventListener('waiting', waiting)
    video.addEventListener('stalled', waiting)
    video.addEventListener('pause', paused)
    video.addEventListener('play', resumed)
    video.addEventListener('error', failed)
    video.addEventListener('ended', failed)
    video.addEventListener('emptied', waiting)
    video.disableRemotePlayback = true
    objectUrl = URL.createObjectURL(media)
    video.src = objectUrl
    socket = new WebSocket(liveSocketUrl())
    socket.binaryType = 'arraybuffer'
    socket.onopen = () => {
      if (!closed) {
        try { socket!.send(JSON.stringify({ type: 'mse', value: offered.join(',') })) } catch { failed() }
      }
    }
    socket.onmessage = event => {
      if (closed) return
      if (typeof event.data === 'string') {
        try {
          if (event.data.length > 1024) { failed(); return }
          const message: unknown = JSON.parse(event.data)
          if (!message || typeof message !== 'object' || !('type' in message) || !('value' in message)) { failed(); return }
          if (message.type === 'error') { failed(); return }
          if (message.type !== 'mse' || typeof message.value !== 'string' || mime) { failed(); return }
          const match = /^video\/mp4; codecs="([a-zA-Z0-9., ]+)"$/.exec(message.value)
          const codecs = match?.[1].split(',').map(codec => codec.trim())
          if (!codecs?.length || !codecs.some(codec => codec.startsWith('avc1.')) ||
            !codecs.every(codec => /^avc1\.[0-9A-Fa-f]{6}$/.test(codec) || offered.includes(codec as typeof streamCodecs[number])) || !Constructor.isTypeSupported(message.value)) {
            fail('unsupported'); return
          }
          mime = message.value
          callbacks.audio(codecs.some(codec => !codec.startsWith('avc1.')))
          initialize()
        } catch { failed() }
      } else if (event.data instanceof ArrayBuffer && mime) {
        if (!event.data.byteLength) return
        if (pendingBytes + event.data.byteLength > MAX_PENDING_BYTES || pending.length >= 256) { failed(); return }
        pendingBytes += event.data.byteLength
        pending.push(event.data)
        pump()
      } else failed()
    }
    socket.onerror = failed
    socket.onclose = event => fail(event.code === 4401 ? 'expired' : event.code === 4403 ? 'denied' : 'offline')
    // Bound startup and, after playing, each stall. The viewer owns retry policy.
    armDeadline()
  } catch { failed() }
  return cleanup
}
