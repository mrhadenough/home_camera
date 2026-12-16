import { vi } from 'vitest'

// Browser-only streaming doubles. No WebSocket or camera network traffic is permitted in these tests.
export class MockSocket {
  static instances: MockSocket[] = []
  binaryType = ''
  onopen: (() => void) | null = null
  onmessage: ((event: { data: unknown }) => void) | null = null
  onerror: (() => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor(public url: string) { MockSocket.instances.push(this) }
  message(data: unknown) { this.onmessage?.({ data }) }
  negotiate(value = 'video/mp4; codecs="avc1.640029,mp4a.40.2"') { this.message(JSON.stringify({ type: 'mse', value })) }
}

export class MockSourceBuffer extends EventTarget {
  updating = false
  startTime = 0
  endTime = 0
  removeTo: number | undefined
  get buffered() {
    return { length: this.endTime > this.startTime ? 1 : 0, start: () => this.startTime, end: () => this.endTime }
  }
  appendBuffer = vi.fn((_chunk: ArrayBuffer) => {
    if (this.updating) throw new Error('Concurrent append')
    this.updating = true
  })
  remove = vi.fn((_start: number, end: number) => {
    if (this.updating) throw new Error('Concurrent remove')
    this.updating = true; this.removeTo = end
  })
  abort = vi.fn(() => { this.updating = false })
  complete() {
    this.updating = false
    if (this.removeTo !== undefined) { this.startTime = this.removeTo; this.removeTo = undefined }
    this.dispatchEvent(new Event('updateend'))
  }
}

export class MockMediaSource extends EventTarget {
  static instances: MockMediaSource[] = []
  static isTypeSupported = vi.fn((_mime: string) => true)
  readyState = 'closed'
  source = new MockSourceBuffer()
  addSourceBuffer = vi.fn((_mime: string) => this.source)
  endOfStream = vi.fn(() => { this.readyState = 'ended' })
  constructor() { super(); MockMediaSource.instances.push(this) }
  open() { this.readyState = 'open'; this.dispatchEvent(new Event('sourceopen')) }
}

export function mockStreamingBrowser() {
  MockSocket.instances = []; MockMediaSource.instances = []
  MockMediaSource.isTypeSupported.mockReset().mockReturnValue(true)
  vi.stubGlobal('WebSocket', MockSocket)
  vi.stubGlobal('MediaSource', MockMediaSource)
  const OriginalURL = URL
  let nextUrl = 0
  vi.stubGlobal('URL', class extends OriginalURL {
    static createObjectURL = vi.fn(() => `blob:test-${++nextUrl}`)
    static revokeObjectURL = vi.fn()
  })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(async function (this: HTMLMediaElement) {
    Object.defineProperty(this, 'paused', { configurable: true, value: false })
  })
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(function (this: HTMLMediaElement) {
    Object.defineProperty(this, 'paused', { configurable: true, value: true })
  })
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {})
}

export function giveVideoFrames(video: HTMLVideoElement) {
  Object.defineProperties(video, {
    readyState: { configurable: true, value: 3 }, videoWidth: { configurable: true, value: 640 },
    videoHeight: { configurable: true, value: 360 }, paused: { configurable: true, value: false },
  })
}
