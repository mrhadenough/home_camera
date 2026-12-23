import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveCamera from './LiveCamera'
import { camera, disabledRecordingStatus, liveCamera, recordingStatus, response, session } from './test-fixtures'
import { giveVideoFrames, MockMediaSource, MockSocket, mockStreamingBrowser } from './live-test-fixtures'
import type { Camera } from './api'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  mockStreamingBrowser()
  fetchMock = vi.fn<typeof fetch>(async (_url, init) => response({ status: 'accepted', action: JSON.parse(String(init?.body)).action, message: 'Accepted' }))
  vi.stubGlobal('fetch', (url: RequestInfo | URL, init?: RequestInit) => String(url) === '/api/recording' ? Promise.resolve(response(disabledRecordingStatus)) : fetchMock(url, init))
})
function open(value: Camera = liveCamera) {
  const expired = vi.fn()
  return { ...render(<LiveCamera camera={value} session={session} onExpired={expired} />), expired }
}
function negotiate() {
  act(() => { MockMediaSource.instances.at(-1)!.open(); MockSocket.instances.at(-1)!.negotiate() })
}
function playFrames() {
  const video = screen.getByLabelText('Configured camera stream') as HTMLVideoElement
  giveVideoFrames(video)
  fireEvent.playing(video)
  return video
}
const panels = [
  { trigger: 'Pan & tilt controls', title: 'Pan & tilt', close: 'Close pan & tilt' },
  { trigger: 'Recording controls', title: 'Recording controls', close: 'Close recording controls' },
  { trigger: 'More controls', title: 'More', close: 'Close more' },
]

describe('live camera view', () => {
  it.each([['live', liveCamera], ['demo', camera]] as const)('starts %s with all panels collapsed and directional controls inaccessible', (_mode, value) => {
    open(value)
    for (const { trigger } of panels) {
      const button = screen.getByRole('button', { name: trigger })
      expect(button).toBeEnabled()
      expect(button).toHaveAttribute('aria-expanded', 'false')
      const panel = document.getElementById(button.getAttribute('aria-controls')!)!
      expect(panel).toBeInTheDocument()
      expect(panel).toHaveAttribute('hidden')
      expect(panel).not.toBeVisible()
    }
    for (const name of ['Tilt up', 'Pan left', 'Pan right', 'Tilt down', 'Stop', 'Start recording', '2×']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    expect(screen.queryByRole('combobox', { name: 'Step duration' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Audio' })).toBeDisabled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('toggles PTZ aria-expanded and its controlled panel without revealing default arrows early', async () => {
    const user = userEvent.setup()
    open()
    const trigger = screen.getByRole('button', { name: 'Pan & tilt controls' })
    const id = trigger.getAttribute('aria-controls')!
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: 'Pan left' })).not.toBeInTheDocument()
    await user.click(trigger)
    const panel = screen.getByRole('region', { name: 'Pan & tilt' })
    expect(panel).toHaveAttribute('id', id)
    expect(trigger).toHaveAttribute('aria-expanded', 'true')
    expect(panel).toBeVisible()
    for (const name of ['Tilt up', 'Pan left', 'Pan right', 'Tilt down']) {
      expect(within(panel).getByRole('button', { name })).toBeEnabled()
    }
    await user.click(trigger)
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(trigger).toHaveAttribute('aria-controls', id)
    expect(panel).not.toBeVisible()
    expect(screen.queryByRole('button', { name: 'Pan left' })).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('shows exactly one panel at a time when switching toolbar controls', async () => {
    const user = userEvent.setup()
    open()
    for (const selected of [...panels, panels[0]]) {
      await user.click(screen.getByRole('button', { name: selected.trigger }))
      for (const { trigger, title } of panels) {
        const active = trigger === selected.trigger
        expect(screen.getByRole('button', { name: trigger })).toHaveAttribute('aria-expanded', String(active))
        if (active) expect(screen.getByRole('region', { name: title })).toBeVisible()
        else expect(screen.queryByRole('region', { name: title })).not.toBeInTheDocument()
      }
    }
  })

  it.each(panels)('restores $trigger focus after Escape and the close button', async ({ trigger: name, title, close }) => {
    const user = userEvent.setup()
    open()
    const trigger = screen.getByRole('button', { name })
    await user.click(trigger)
    expect(screen.getByRole('heading', { name: title, level: 2 })).toHaveFocus()
    // Escape must bubble from a panel control, not only its heading or toolbar trigger.
    act(() => screen.getByRole('button', { name: close }).focus())
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('region', { name: title })).not.toBeInTheDocument()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(trigger).toHaveFocus()
    await user.click(trigger)
    await user.click(screen.getByRole('button', { name: close }))
    expect(screen.queryByRole('region', { name: title })).not.toBeInTheDocument()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(trigger).toHaveFocus()
  })

  it('keeps the toolbar and every panel outside and after the camera video region', async () => {
    const user = userEvent.setup()
    open()
    const viewer = screen.getByRole('region', { name: 'Camera video' })
    const video = screen.getByLabelText('Configured camera stream')
    expect(viewer).toContainElement(video)
    const toolbar = screen.getByRole('group', { name: 'Live camera controls' })
    expect(viewer).not.toContainElement(toolbar)
    expect(viewer.compareDocumentPosition(toolbar) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    for (const { trigger, title } of panels) {
      await user.click(screen.getByRole('button', { name: trigger }))
      const panel = screen.getByRole('region', { name: title })
      expect(viewer).not.toContainElement(panel)
      expect(panel).not.toContainElement(video)
      expect(viewer.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it('sends no movement requests when opening, closing or switching panels', async () => {
    const user = userEvent.setup()
    open()
    for (const { trigger, close } of panels) {
      const button = screen.getByRole('button', { name: trigger })
      await user.click(button)
      await user.click(button)
      await user.click(button)
      await user.click(screen.getByRole('button', { name: close }))
    }
    for (const { trigger } of [...panels, panels[0]]) {
      await user.click(screen.getByRole('button', { name: trigger }))
    }
    await user.keyboard('{Escape}')
    expect(fetchMock).not.toHaveBeenCalled()
    expect(MockSocket.instances).toHaveLength(1)
    expect(MockSocket.instances[0].send).not.toHaveBeenCalled()
  })

  it('preserves a pending move lock across hiding and switching, with Stop outside the hidden PTZ panel', async () => {
    const user = userEvent.setup()
    open()
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const trigger = screen.getByRole('button', { name: 'Pan & tilt controls' })
    await user.click(trigger)
    const panel = screen.getByRole('region', { name: 'Pan & tilt' })
    await user.click(screen.getByRole('button', { name: 'Pan left' }))
    await user.click(screen.getByRole('button', { name: 'Close pan & tilt' }))
    expect(panel).not.toBeVisible()
    expect(screen.getByText('A bounded step is pending. Stop remains available.')).toBeVisible()
    let stop = screen.getByRole('button', { name: 'Stop' })
    expect(stop).toBeEnabled()
    expect(panel).not.toContainElement(stop)
    await user.click(trigger)
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: 'Step duration' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    expect(panel).not.toBeVisible()
    stop = screen.getByRole('button', { name: 'Stop' })
    expect(stop).toBeEnabled()
    expect(panel).not.toContainElement(stop)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await user.click(stop)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[1][1]?.body).toBe(JSON.stringify({ action: 'stop' }))
    await act(async () => finish(response({ status: 'accepted', action: 'left', message: 'stale result' })))
    await user.click(trigger)
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeEnabled()
    expect(screen.getByText('Stop accepted. Physical movement has not been verified.')).toBeVisible()
    expect(screen.queryByText('stale result')).not.toBeInTheDocument()
  })

  it.each(['transport', 'HTTP 502'])('keeps an uncertain %s move locked while hidden until explicit Stop', async failure => {
    const user = userEvent.setup()
    open()
    if (failure === 'transport') fetchMock.mockRejectedValueOnce(new TypeError('secret camera address'))
    else fetchMock.mockResolvedValueOnce(response({ detail: 'secret camera address' }, 502))
    const trigger = screen.getByRole('button', { name: 'Pan & tilt controls' })
    await user.click(trigger)
    const panel = screen.getByRole('region', { name: 'Pan & tilt' })
    await user.click(screen.getByRole('button', { name: 'Tilt up' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Movement status is uncertain')
    await user.click(trigger)
    expect(panel).not.toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent('Movement status is uncertain')
    expect(document.body).not.toHaveTextContent('secret camera address')
    expect(panel).not.toContainElement(screen.getByRole('button', { name: 'Stop' }))
    await user.click(trigger)
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: 'Step duration' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Movement status is uncertain')
    const stop = screen.getByRole('button', { name: 'Stop' })
    expect(stop).toBeEnabled()
    expect(panel).not.toContainElement(stop)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await user.click(stop)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[1][1]?.body).toBe(JSON.stringify({ action: 'stop' }))
    await user.click(trigger)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeEnabled()
  })

  it.each(['Enter', 'Space'])('ignores repeated %s keydowns instead of sending extra movement requests', async key => {
    const user = userEvent.setup()
    open()
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    const left = screen.getByRole('button', { name: 'Pan left' })
    act(() => left.focus())
    await user.keyboard(`[${key}>5/]`)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][1]?.body).toBe(JSON.stringify({ action: 'left', duration_ms: 250 }))
    expect(left).toBeEnabled()
    // A distinct press still works once the previous bounded request has completed.
    await user.keyboard(`[${key}]`)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('keeps demo camera-free and leaves diagnostics out of the live view', async () => {
    const user = userEvent.setup()
    open(camera)
    expect(MockSocket.instances).toHaveLength(0)
    expect(document.querySelector('video, canvas')).toBeNull()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    expect(screen.queryByText(/capabilities|diagnostics|connection details/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '2×' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('attempts streaming with unknown video/audio capabilities and never claims live on socketopen', () => {
    open()
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    act(() => { MockSocket.instances[0].onopen?.() })
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeDisabled()
    negotiate()
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    const video = playFrames()
    expect(video.muted).toBe(true)
    expect(video.playsInline).toBe(true)
    expect(screen.getByRole('status')).toHaveTextContent(/^Live$/)
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeEnabled()
    fireEvent.waiting(video)
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeDisabled()
  })

  it('only enables explicit unmute/mute after audio negotiation; recording stays disabled', async () => {
    const user = userEvent.setup()
    open({ ...liveCamera, capabilities: liveCamera.capabilities.map(cap => ({ ...cap, state: 'supported' })) })
    expect(screen.getByRole('button', { name: 'Audio' })).toBeDisabled()
    negotiate()
    const video = screen.getByLabelText('Configured camera stream') as HTMLVideoElement
    await user.click(screen.getByRole('button', { name: 'Unmute' }))
    expect(video.muted).toBe(false)
    await user.click(screen.getByRole('button', { name: 'Mute' }))
    expect(video.muted).toBe(true)
    await user.click(screen.getByRole('button', { name: 'Recording controls' }))
    expect(screen.getByRole('button', { name: 'Start recording' })).toBeDisabled()
  })

  it('captures only a playing video frame as a local JPEG blob download', async () => {
    const user = userEvent.setup()
    open(); negotiate()
    const video = playFrames()
    const draw = vi.fn()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: draw } as unknown as CanvasRenderingContext2D)
    const blob = new Blob(['jpeg'], { type: 'image/jpeg' })
    const toBlob = vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(callback => callback(blob))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await user.click(screen.getByRole('button', { name: 'Snapshot' }))
    expect(draw).toHaveBeenCalledWith(video, 0, 0, 640, 360)
    expect(toBlob).toHaveBeenCalledWith(expect.any(Function), 'image/jpeg', 0.92)
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob)
    const link = click.mock.instances[0] as HTMLAnchorElement
    expect(link.download).toBe('camera-snapshot.jpg')
    expect(link.href).toMatch(/^blob:/)
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-2'))
    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.pause(video)
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeDisabled()
  })

  it('discards an asynchronous snapshot callback after unmount', async () => {
    const user = userEvent.setup()
    const { unmount } = open(); negotiate(); playFrames()
    let callback: BlobCallback | undefined
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() } as unknown as CanvasRenderingContext2D)
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(value => { callback = value })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await user.click(screen.getByRole('button', { name: 'Snapshot' }))
    unmount()
    callback?.(new Blob(['late']))
    expect(click).not.toHaveBeenCalled()
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
  })

  it('sanitizes stream errors, reconnects by itself, and cleans up old resources', () => {
    vi.useFakeTimers()
    try {
    const { unmount } = open()
    const old = MockSocket.instances[0]
    act(() => old.message(JSON.stringify({ type: 'error', value: 'rtsp://user:password@private' })))
    expect(screen.getByRole('status')).toHaveTextContent('Offline')
    expect(document.body).not.toHaveTextContent('password')
    expect(old.close).toHaveBeenCalledOnce()
    expect(screen.getByText(/Reconnecting automatically/)).toBeVisible()
    expect(screen.queryByRole('button', { name: /Reconnect|Play/ })).not.toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(1000) })
    expect(MockSocket.instances).toHaveLength(2)
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    expect(screen.queryByText(/Reconnecting automatically/)).not.toBeInTheDocument()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-1')
    const current = MockSocket.instances[1]
    unmount()
    expect(current.close).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-2')
    } finally { vi.useRealTimers() }
  })

  it.each([4401, 4403, 1011])('distinguishes stream close %i and expires the session only for 4401', code => {
    const { expired } = open()
    act(() => MockSocket.instances[0].onclose?.({ code }))
    expect(screen.getByRole('status')).toHaveTextContent(code === 4401 ? 'Session expired' : code === 4403 ? 'Connection denied' : 'Offline')
    expect(expired).toHaveBeenCalledTimes(code === 4401 ? 1 : 0)
  })

  it('distinguishes unsupported browser and never starts a socket', () => {
    MockMediaSource.isTypeSupported.mockReturnValue(false)
    open()
    expect(screen.getByRole('status')).toHaveTextContent('Unsupported browser')
    expect(MockSocket.instances).toHaveLength(0)
  })

  it.each(['unknown', 'unsupported', 'temporarily_unavailable'] as const)('disables directional PTZ for %s support', async state => {
    const user = userEvent.setup()
    open({ ...liveCamera, capabilities: liveCamera.capabilities.map(cap => cap.id === 'ptz' ? { ...cap, state } : cap) })
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /center|home/i })).not.toBeInTheDocument()
  })

  it('uses short clicks, serializes moves and keeps explicit Stop available during a move', async () => {
    const user = userEvent.setup()
    open()
    let finish: ((value: Response) => void) | undefined
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    const duration = screen.getByLabelText('Step duration')
    expect(duration).toHaveValue('250')
    await user.selectOptions(duration, '100')
    const left = screen.getByRole('button', { name: 'Pan left' })
    fireEvent.pointerDown(left)
    expect(fetchMock).not.toHaveBeenCalled()
    fireEvent.pointerUp(left)
    await user.click(left)
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith('/api/ptz', expect.objectContaining({
      method: 'POST', headers: expect.objectContaining({ 'X-CSRF-Token': session.csrf_token }), body: JSON.stringify({ action: 'left', duration_ms: 100 }),
    }))
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Pan right' }))
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[1][1]?.body).toBe(JSON.stringify({ action: 'stop' }))
    await act(async () => finish?.(response({ status: 'accepted', action: 'left', message: 'stale result' })))
    expect(screen.getByText('Stop accepted. Physical movement has not been verified.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeEnabled()
  })

  it('treats a failed transport as uncertain, blocks further steps and offers Stop', async () => {
    const user = userEvent.setup()
    open()
    fetchMock.mockRejectedValueOnce(new TypeError('secret camera address'))
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    await user.click(screen.getByRole('button', { name: 'Tilt up' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Movement status is uncertain')
    expect(document.body).not.toHaveTextContent('secret camera address')
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeEnabled()
  })

  it.each([502, 503])('shows HTTP %s without exposing server details or clearing the movement lockout', async status => {
    const user = userEvent.setup()
    open()
    fetchMock.mockResolvedValueOnce(response({ detail: 'secret camera address' }, status))
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    await user.click(screen.getByRole('button', { name: 'Pan left' }))
    expect(screen.getByRole('alert')).toHaveTextContent(`Command failed (HTTP ${status}). Movement status is uncertain`)
    expect(document.body).not.toHaveTextContent('secret camera address')
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
  })

  it('expires a PTZ session on HTTP 401 without leaking server text', async () => {
    const user = userEvent.setup()
    const { expired } = open()
    fetchMock.mockResolvedValueOnce(response({ detail: 'secret' }, 401))
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    expect(expired).toHaveBeenCalledOnce()
    expect(document.body).not.toHaveTextContent('secret')
  })
  it('uses fixed CSS zoom classes only while playing, resets on reconnect and snapshots full-frame without camera requests', async () => {
    const user = userEvent.setup()
    open(); negotiate()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    const zoom = (level: string) => screen.getByRole('button', { name: `${level}×` })
    expect(zoom('2')).toBeDisabled()
    const video = playFrames()
    for (const [value, className] of [['1.5', 'zoom-1-5'], ['2', 'zoom-2'], ['3', 'zoom-3'], ['1', 'zoom-1']]) {
      await user.click(zoom(value))
      expect(zoom(value)).toHaveAttribute('aria-pressed', 'true')
      expect(video).toHaveClass(className)
    }
    expect(video.parentElement).toHaveClass('video-clip')
    expect(screen.getByRole('button', { name: 'Snapshot' })).toHaveAccessibleDescription(/full picture/)
    expect(document.querySelector('[style]')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
    await user.click(zoom('3'))
    act(() => MockSocket.instances[0].onclose?.({ code: 1006 }))
    expect(zoom('3')).toBeDisabled()
    await waitFor(() => expect(MockSocket.instances).toHaveLength(2), { timeout: 2000 })
    expect(zoom('1')).toHaveAttribute('aria-pressed', 'true')
    expect(video).toHaveClass('zoom-1')
  })
})


describe('bounded read-only video recovery', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })
  const advance = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
  function network(online: boolean) {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(online)
    fireEvent(window, new Event(online ? 'online' : 'offline'))
  }
  function visibility(hidden: boolean) {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden)
    fireEvent(document, new Event('visibilitychange'))
  }
  function fail() { act(() => MockSocket.instances.at(-1)!.onclose?.({ code: 1006 })) }

  it('recovers a post-playing stall automatically, muted, without camera actions or diagnostic refreshes', () => {
    open(); negotiate()
    const video = playFrames()
    fireEvent.click(screen.getByRole('button', { name: 'Unmute' }))
    expect(video.muted).toBe(false)
    const old = MockSocket.instances[0]
    const lateMessage = old.onmessage!
    fireEvent.stalled(video)
    advance(15000)
    expect(screen.getByRole('status')).toHaveTextContent('Offline')
    advance(999)
    expect(MockSocket.instances).toHaveLength(1)
    advance(1)
    expect(MockSocket.instances).toHaveLength(2)
    expect(old.close).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-1')
    expect(video.muted).toBe(true)
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    act(() => lateMessage({ data: JSON.stringify({ type: 'error', value: 'stale' }) }))
    negotiate(); playFrames()
    expect(screen.getByRole('status')).toHaveTextContent(/^Live$/)
    expect(screen.getByRole('button', { name: 'Unmute' })).toHaveAttribute('aria-pressed', 'false')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('uses fast retries then keeps recovering slowly without browser events resetting the rate', () => {
    open()
    for (const [index, delay] of [1000, 2000, 4000].entries()) {
      fail()
      advance(delay - 1)
      network(true); visibility(false); network(true)
      expect(MockSocket.instances).toHaveLength(index + 1)
      advance(1)
      expect(MockSocket.instances).toHaveLength(index + 2)
    }
    fail()
    for (let i = 0; i < 5; i++) { network(true); visibility(false); network(true) }
    advance(29999)
    expect(MockSocket.instances).toHaveLength(4)
    advance(1)
    expect(MockSocket.instances).toHaveLength(5)
    fail(); advance(29999)
    expect(MockSocket.instances).toHaveLength(5)
    advance(1)
    expect(MockSocket.instances).toHaveLength(6)
  })

  it('does not replenish fast retries for briefly playing connections', () => {
    open()
    for (const delay of [1000, 2000, 4000]) {
      negotiate(); playFrames()
      fail(); advance(delay)
    }
    negotiate(); playFrames()
    fail(); advance(29999)
    expect(MockSocket.instances).toHaveLength(4)
    advance(1)
    expect(MockSocket.instances).toHaveLength(5)
    negotiate(); playFrames()
    expect(screen.getByRole('status')).toHaveTextContent(/^Live$/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('replenishes recovery only after 30 seconds of sustained visible playback', () => {
    open()
    for (const delay of [1000, 2000, 4000]) { fail(); advance(delay) }
    negotiate(); playFrames()
    advance(30000)
    fail(); advance(999)
    expect(MockSocket.instances).toHaveLength(4)
    advance(1)
    expect(MockSocket.instances).toHaveLength(5)
  })

  it('recovers browser-imposed hidden-tab pause without treating it as deliberate user pause', () => {
    open(); negotiate()
    const video = playFrames()
    visibility(true)
    video.pause(); fireEvent.pause(video)
    advance(15000)
    expect(MockSocket.instances).toHaveLength(1)
    expect(screen.getByRole('status')).toHaveTextContent('Offline')
    visibility(false); advance(1000)
    expect(MockSocket.instances).toHaveLength(2)
    expect(video.muted).toBe(true)
  })


  it('suspends pending retries while hidden, then retries once on return without replacing a healthy stream', () => {
    open(); negotiate(); playFrames()
    visibility(true); advance(60000); visibility(false)
    expect(MockSocket.instances).toHaveLength(1)
    fail(); advance(500); visibility(true); advance(60000)
    network(true)
    expect(MockSocket.instances).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
    visibility(false); advance(999)
    expect(MockSocket.instances).toHaveLength(1)
    advance(1)
    expect(MockSocket.instances).toHaveLength(2)
  })

  it('closes the old video on browser offline and defers retries until both online and visible', () => {
    open(); negotiate()
    const video = playFrames()
    fireEvent.click(screen.getByRole('button', { name: 'Unmute' }))
    network(false)
    expect(MockSocket.instances[0].close).toHaveBeenCalledOnce()
    expect(screen.getByRole('status')).toHaveTextContent('Offline')
    advance(60000); visibility(true); network(true); advance(60000)
    expect(MockSocket.instances).toHaveLength(1)
    visibility(false); advance(1000)
    expect(MockSocket.instances).toHaveLength(2)
    expect(video.muted).toBe(true)
  })

  it.each(['hidden', 'offline'])('defers even the initial socket while %s', reason => {
    if (reason === 'hidden') visibility(true)
    else network(false)
    open(); advance(60000)
    expect(MockSocket.instances).toHaveLength(0)
    if (reason === 'hidden') visibility(false)
    else network(true)
    expect(MockSocket.instances).toHaveLength(1)
  })

  it('does not override a deliberate pause on data, browser restore, or transport failure; Play restarts it', () => {
    open(); negotiate()
    const video = playFrames()
    video.pause(); fireEvent.pause(video)
    visibility(true); visibility(false); network(true)
    MockMediaSource.instances[0].source.endTime = 10
    act(() => { MockSocket.instances[0].message(new ArrayBuffer(16)); MockMediaSource.instances[0].source.complete() })
    advance(60000)
    expect(video.paused).toBe(true)
    expect(video.play).not.toHaveBeenCalled()
    fail(); network(false); network(true); visibility(true); visibility(false); advance(60000)
    expect(MockSocket.instances).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(MockSocket.instances).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
  })

  it('resumes a paused but healthy stream in place', () => {
    open(); negotiate()
    const video = playFrames()
    video.pause(); fireEvent.pause(video)
    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    fireEvent.play(video); playFrames()
    expect(screen.getByRole('status')).toHaveTextContent(/^Live$/)
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
    expect(MockSocket.instances).toHaveLength(1)
  })

  it.each([['NotAllowedError', true], ['AbortError', false]])('offers Play after %s: %s', async (name, offered) => {
    open(); negotiate()
    const video = screen.getByLabelText('Configured camera stream') as HTMLVideoElement
    Object.defineProperty(video, 'paused', { configurable: true, value: true })
    vi.mocked(video.play).mockRejectedValueOnce(new DOMException('', name))
    MockMediaSource.instances[0].source.endTime = 10
    await act(async () => { MockSocket.instances[0].message(new ArrayBuffer(16)); MockMediaSource.instances[0].source.complete() })
    expect(!!screen.queryByRole('button', { name: 'Play' })).toBe(offered)
    if (offered) { advance(60000); expect(MockSocket.instances).toHaveLength(1) } // Waits for the tap, no retry loop.
  })

  it.each([4401, 4403, 'unsupported'] as const)('never reconnects terminal state %s, including after an automatic attempt', reason => {
    const { expired } = open()
    fail(); advance(1000)
    if (reason === 'unsupported') act(() => MockSocket.instances[1].negotiate('video/mp4; codecs="hvc1.test"'))
    else act(() => MockSocket.instances[1].onclose?.({ code: reason }))
    network(false); network(true); visibility(true); visibility(false); advance(60000)
    expect(MockSocket.instances).toHaveLength(2)
    expect(expired).toHaveBeenCalledTimes(reason === 4401 ? 1 : 0)
    expect(vi.getTimerCount()).toBe(0)
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
  })

  it('never retries an unsupported browser on restore events', () => {
    MockMediaSource.isTypeSupported.mockReturnValue(false)
    open(); network(false); network(true); visibility(true); visibility(false); advance(60000)
    expect(MockSocket.instances).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
  })

  it.each(['retry', 'stall'])('cleans up a pending %s and browser listeners on unmount', pending => {
    const { unmount } = open()
    if (pending === 'retry') fail()
    else { negotiate(); fireEvent.waiting(playFrames()) }
    advance(0) // Flush React's zero-delay act bookkeeping before counting recovery timers.
    expect(vi.getTimerCount()).toBe(1)
    unmount()
    network(false); network(true); visibility(true); visibility(false); advance(60000)
    expect(MockSocket.instances).toHaveLength(1)
    expect(MockSocket.instances[0].close).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('leaves pending PTZ and recording actions mounted and locked, never replaying either during recovery', async () => {
    const requests = vi.fn<typeof fetch>((_url, init) => init?.method === 'POST' ? new Promise(() => {}) : Promise.resolve(response(recordingStatus)))
    vi.stubGlobal('fetch', requests)
    open()
    await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    fireEvent.click(screen.getByRole('button', { name: 'Pan left' }))
    fireEvent.click(screen.getByRole('button', { name: 'Recording controls' }))
    fireEvent.click(screen.getByRole('button', { name: 'Start recording' }))
    expect(requests).toHaveBeenCalledTimes(3) // One status GET and two explicit action POSTs.
    for (const delay of [1000, 2000, 4000]) { fail(); advance(delay) }
    network(false); network(true); visibility(true); visibility(false)
    expect(requests).toHaveBeenCalledTimes(3)
    expect(screen.getByRole('button', { name: 'Start recording' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Refresh recording status' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Pan right' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
  })
})
