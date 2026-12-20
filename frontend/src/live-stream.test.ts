import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { liveSocketUrl, MAX_PENDING_BYTES, startLiveStream, streamCodecs } from './live-stream'
import { giveVideoFrames, MockMediaSource, MockSocket, mockStreamingBrowser } from './live-test-fixtures'

let dispose: (() => void) | undefined
beforeEach(() => { mockStreamingBrowser(); dispose = undefined })
afterEach(() => { dispose?.(); vi.useRealTimers() })
function start() {
  const video = document.createElement('video')
  const callbacks = { state: vi.fn(), audio: vi.fn(), expired: vi.fn(), paused: vi.fn() }
  dispose = startLiveStream(video, callbacks)
  return { video, callbacks, media: MockMediaSource.instances.at(-1)!, socket: MockSocket.instances.at(-1)! }
}

describe('bounded same-origin MediaSource transport', () => {
  it('uses only same-origin ws(s), with no credentials, token, source or query', () => {
    const url = new URL(liveSocketUrl())
    expect(url.host).toBe(window.location.host)
    expect(url.protocol).toBe(window.location.protocol === 'https:' ? 'wss:' : 'ws:')
    expect(url.pathname).toBe('/api/live/ws')
    expect(url.search + url.username + url.password + url.hash).toBe('')
    const { socket, video, callbacks } = start()
    expect(socket.url).toBe(url.href)
    expect(socket.binaryType).toBe('arraybuffer')
    socket.onopen?.()
    expect(socket.send).toHaveBeenCalledExactlyOnceWith(JSON.stringify({ type: 'mse', value: streamCodecs.join(',') }))
    expect(callbacks.state).toHaveBeenLastCalledWith('connecting')
    expect(callbacks.state).not.toHaveBeenCalledWith('live')
    expect(video.muted).toBe(true)
    expect(video.playsInline).toBe(true)
  })

  it('handles negotiation before sourceopen, serializes appends/removes, and prunes to about ten seconds', () => {
    const { video, media, socket, callbacks } = start()
    socket.negotiate()
    socket.message(new ArrayBuffer(16))
    socket.message(new ArrayBuffer(32))
    expect(media.addSourceBuffer).not.toHaveBeenCalled()
    media.open()
    const source = media.source
    expect(source.appendBuffer).toHaveBeenCalledTimes(1)
    expect(callbacks.audio).toHaveBeenLastCalledWith(true)
    expect(callbacks.state).not.toHaveBeenCalledWith('live')
    source.endTime = 30
    video.currentTime = 25
    source.complete()
    expect(source.remove).toHaveBeenCalledExactlyOnceWith(0, 15)
    expect(source.appendBuffer).toHaveBeenCalledTimes(1)
    source.complete()
    expect(source.appendBuffer).toHaveBeenCalledTimes(2)
    expect(source.updating).toBe(true)
    giveVideoFrames(video)
    video.dispatchEvent(new Event('playing'))
    expect(callbacks.state).toHaveBeenLastCalledWith('live')
    video.dispatchEvent(new Event('waiting'))
    expect(callbacks.state).toHaveBeenLastCalledWith('connecting')
  })

  it('never retains more than 8 MiB including the append in flight', () => {
    const { media, socket, callbacks } = start()
    media.open(); socket.negotiate()
    socket.message(new ArrayBuffer(MAX_PENDING_BYTES / 2))
    socket.message(new ArrayBuffer(MAX_PENDING_BYTES / 2))
    expect(socket.close).not.toHaveBeenCalled()
    socket.message(new ArrayBuffer(1))
    expect(socket.close).toHaveBeenCalledOnce()
    expect(media.source.abort).toHaveBeenCalledOnce()
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-1')
  })

  it('also bounds the number of pending tiny fragments', () => {
    const { socket, callbacks } = start()
    socket.negotiate()
    for (let count = 0; count <= 256; count++) socket.message(new ArrayBuffer(1))
    expect(socket.close).toHaveBeenCalledOnce()
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
  })


  it.each([4401, 4403, 1011, 1006])('maps close code %i without exposing close reasons', code => {
    const { callbacks, socket } = start()
    socket.onclose?.({ code })
    expect(callbacks.state).toHaveBeenLastCalledWith(code === 4401 ? 'expired' : code === 4403 ? 'denied' : 'offline')
    expect(callbacks.expired).toHaveBeenCalledTimes(code === 4401 ? 1 : 0)
  })

  it.each([
    'video/mp4; codecs="hvc1.secret"', 'video/mp4; codecs="mp4a.40.2"',
    'video/mp4; codecs="avc1.640029,secret"',
  ])('fails closed on unoffered or non-video negotiated codecs: %s', mime => {
    const { callbacks, socket } = start()
    socket.negotiate(mime)
    expect(callbacks.state).toHaveBeenLastCalledWith('unsupported')
    expect(socket.close).toHaveBeenCalledOnce()
  })

  it('can negotiate when the browser supports Baseline but not High profile', () => {
    vi.spyOn(MockMediaSource, 'isTypeSupported').mockImplementation(mime => mime.includes('avc1.42E01E') || mime.includes('mp4a.40.2'))
    const { media, socket, callbacks } = start()
    media.open(); socket.onopen?.()
    expect(JSON.parse(socket.send.mock.calls[0][0]).value).toContain('avc1.640029')
    socket.negotiate('video/mp4; codecs="avc1.42E01E,mp4a.40.2"')
    expect(media.addSourceBuffer).toHaveBeenCalledOnce()
    expect(callbacks.state).not.toHaveBeenCalledWith('unsupported')
  })


  it.each(['avc1.42C015', 'avc1.64001F'])('accepts actual H.264 profile %s returned by the gateway', codec => {
    const { media, callbacks, socket } = start()
    media.open()
    const mime = `video/mp4; codecs="${codec},mp4a.40.2"`
    socket.negotiate(mime)
    expect(media.addSourceBuffer).toHaveBeenCalledWith(mime)
    expect(callbacks.audio).toHaveBeenLastCalledWith(true)
    expect(socket.close).not.toHaveBeenCalled()
  })


  it('supports video without audio and refuses duplicate negotiation', () => {
    const { callbacks, socket } = start()
    socket.negotiate('video/mp4; codecs="avc1.640029"')
    expect(callbacks.audio).toHaveBeenLastCalledWith(false)
    socket.negotiate()
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
  })

  it('reports unsupported without opening a socket and optionally uses ManagedMediaSource', () => {
    vi.stubGlobal('MediaSource', undefined)
    const first = start()
    expect(first.callbacks.state).toHaveBeenLastCalledWith('unsupported')
    expect(MockSocket.instances).toHaveLength(0)
    vi.stubGlobal('ManagedMediaSource', MockMediaSource)
    const second = start()
    expect(second.callbacks.state).toHaveBeenLastCalledWith('connecting')
    expect(MockSocket.instances).toHaveLength(1)
  })

  it('rejects raw errors, binary before negotiation, malformed messages and append failures generically', () => {
    for (const data of [JSON.stringify({ type: 'error', value: 'rtsp://user:secret@camera' }), 'not-json', new ArrayBuffer(4)]) {
      const { callbacks, socket } = start()
      socket.message(data)
      expect(callbacks.state).toHaveBeenLastCalledWith('offline')
      expect(JSON.stringify(callbacks.state.mock.calls)).not.toContain('secret')
    }
    const { callbacks, socket, media } = start()
    media.open(); socket.negotiate()
    media.source.appendBuffer.mockImplementation(() => { throw new Error('private upstream') })
    socket.message(new ArrayBuffer(4))
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
  })

  it('closes, detaches and revokes exactly once on disposal, ignoring late data', () => {
    const { callbacks, socket, media, video } = start()
    media.open(); socket.negotiate()
    const oldMessage = socket.onmessage!
    dispose?.(); dispose?.()
    oldMessage({ data: new ArrayBuffer(4) })
    video.dispatchEvent(new Event('playing'))
    expect(socket.close).toHaveBeenCalledOnce()
    expect(socket.onmessage).toBeNull()
    expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:test-1')
    expect(video.hasAttribute('src')).toBe(false)
    expect(callbacks.state).not.toHaveBeenCalledWith('live')
  })

  it.each(['waiting', 'stalled', 'emptied'])('bounds a post-playing %s without extending the deadline on more events or data', event => {
    vi.useFakeTimers()
    const { video, media, socket, callbacks } = start()
    media.open(); socket.negotiate(); giveVideoFrames(video)
    video.dispatchEvent(new Event('playing'))
    vi.advanceTimersByTime(60000)
    expect(callbacks.state).toHaveBeenLastCalledWith('live')
    expect(vi.getTimerCount()).toBe(0)

    video.dispatchEvent(new Event(event))
    expect(callbacks.state).toHaveBeenLastCalledWith('connecting')
    vi.advanceTimersByTime(14999)
    video.dispatchEvent(new Event('waiting'))
    video.dispatchEvent(new Event('stalled'))
    socket.message(new ArrayBuffer(16)); media.source.complete()
    expect(socket.close).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
    expect(callbacks.audio).toHaveBeenLastCalledWith(false)
    expect(socket.close).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:test-1')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('cancels the stall deadline only on playable recovery and rearms it for a later stall', () => {
    vi.useFakeTimers()
    const { video, media, socket, callbacks } = start()
    media.open(); socket.negotiate(); giveVideoFrames(video)
    video.dispatchEvent(new Event('playing'))
    video.dispatchEvent(new Event('waiting'))
    vi.advanceTimersByTime(14000)
    Object.defineProperty(video, 'readyState', { configurable: true, value: 1 })
    video.dispatchEvent(new Event('playing')) // Not actually playable: cannot cancel the deadline.
    expect(vi.getTimerCount()).toBe(1)
    giveVideoFrames(video)
    video.dispatchEvent(new Event('playing'))
    vi.advanceTimersByTime(60000)
    expect(callbacks.state).toHaveBeenLastCalledWith('live')
    video.dispatchEvent(new Event('stalled'))
    vi.advanceTimersByTime(15000)
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
  })

  it.each([false, true])('preserves a deliberate pause (already played: %s) until explicit resume', alreadyPlayed => {
    vi.useFakeTimers()
    const { video, media, socket, callbacks } = start()
    media.open(); socket.negotiate()
    if (alreadyPlayed) {
      giveVideoFrames(video)
      video.dispatchEvent(new Event('playing'))
      video.dispatchEvent(new Event('waiting'))
    }
    video.pause(); video.dispatchEvent(new Event('pause'))
    expect(callbacks.paused).toHaveBeenLastCalledWith(true)
    video.dispatchEvent(new Event('waiting'))
    video.dispatchEvent(new Event('stalled'))
    media.source.endTime = 10
    socket.message(new ArrayBuffer(16)); media.source.complete()
    vi.advanceTimersByTime(60000)
    expect(video.play).not.toHaveBeenCalled()
    expect(socket.close).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)

    void video.play(); video.dispatchEvent(new Event('play'))
    expect(callbacks.paused).toHaveBeenLastCalledWith(false)
    vi.advanceTimersByTime(15000)
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
  })

  it('clears a pending stall deadline and all playback listeners on disposal', () => {
    vi.useFakeTimers()
    const { video, media, socket, callbacks } = start()
    media.open(); socket.negotiate(); giveVideoFrames(video)
    video.dispatchEvent(new Event('playing'))
    video.dispatchEvent(new Event('stalled'))
    dispose?.()
    callbacks.state.mockClear(); callbacks.paused.mockClear()
    for (const event of ['playing', 'waiting', 'stalled', 'emptied', 'pause', 'play']) video.dispatchEvent(new Event(event))
    vi.advanceTimersByTime(60000)
    expect(callbacks.state).not.toHaveBeenCalled()
    expect(callbacks.paused).not.toHaveBeenCalled()
    expect(socket.close).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })


  it('bounds connection waiting and never automatically reconnects or polls', () => {
    vi.useFakeTimers()
    const { callbacks } = start()
    vi.advanceTimersByTime(60000)
    expect(callbacks.state).toHaveBeenLastCalledWith('offline')
    expect(MockSocket.instances).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
  })
})
