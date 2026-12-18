import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LiveCamera from './LiveCamera'
import { camera, disabledRecordingStatus, liveCamera, response, session } from './test-fixtures'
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
  const refresh = vi.fn()
  return { ...render(<LiveCamera camera={value} session={session} onExpired={expired} onRefresh={refresh} />), expired, refresh }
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
  { trigger: 'Digital zoom controls', title: 'Digital zoom', close: 'Close digital zoom' },
  { trigger: 'More controls', title: 'More controls', close: 'Close more controls' },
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
    for (const name of ['Tilt up', 'Pan left', 'Pan right', 'Tilt down', 'Stop', 'Start recording', 'Auto tracking', 'Refresh camera']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    expect(screen.queryByRole('combobox', { name: 'Step duration' })).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Browser digital zoom' })).not.toBeInTheDocument()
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
    await user.click(screen.getByRole('button', { name: 'Digital zoom controls' }))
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

  it('keeps demo camera-free and refreshes diagnostics only when explicitly requested', async () => {
    const user = userEvent.setup()
    const { refresh } = open(camera)
    expect(MockSocket.instances).toHaveLength(0)
    expect(document.querySelector('video, canvas')).toBeNull()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    expect(screen.getAllByText('Unknown')).toHaveLength(7)
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    await user.click(screen.getByRole('button', { name: 'Refresh camera' }))
    expect(refresh).toHaveBeenCalledOnce()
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

  it('only enables explicit unmute/mute after audio negotiation; recording/tracking remain disabled', async () => {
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
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    expect(screen.getByRole('button', { name: 'Auto tracking' })).toBeDisabled()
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

  it('sanitizes stream errors, manually reconnects, and cleans up old resources', async () => {
    const user = userEvent.setup()
    const { unmount } = open()
    const old = MockSocket.instances[0]
    act(() => old.message(JSON.stringify({ type: 'error', value: 'rtsp://user:password@private' })))
    expect(screen.getByRole('status')).toHaveTextContent('Offline')
    expect(document.body).not.toHaveTextContent('password')
    expect(old.close).toHaveBeenCalledOnce()
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    await user.click(screen.getByRole('button', { name: 'Reconnect video' }))
    expect(MockSocket.instances).toHaveLength(2)
    expect(screen.getByRole('status')).toHaveTextContent('Connecting')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-1')
    const current = MockSocket.instances[1]
    unmount()
    expect(current.close).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test-2')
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
    await user.click(screen.getByRole('button', { name: 'Digital zoom controls' }))
    const zoom = screen.getByLabelText('Browser digital zoom')
    expect(zoom).toBeDisabled()
    const video = playFrames()
    for (const [value, className] of [['1.5', 'zoom-1-5'], ['2', 'zoom-2'], ['3', 'zoom-3'], ['1', 'zoom-1']]) {
      await user.selectOptions(zoom, value)
      expect(video).toHaveClass(className)
    }
    expect(video.parentElement).toHaveClass('video-clip')
    expect(screen.getByRole('button', { name: 'Snapshot' })).toHaveAccessibleDescription(/full, unzoomed/)
    expect(document.querySelector('[style]')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
    await user.selectOptions(zoom, '3')
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    await user.click(screen.getByRole('button', { name: 'Reconnect video' }))
    await user.click(screen.getByRole('button', { name: 'Digital zoom controls' }))
    expect(zoom).toHaveValue('1')
    expect(zoom).toBeDisabled()
    expect(video).toHaveClass('zoom-1')
  })
})
