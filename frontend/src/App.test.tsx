import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { camera, liveCamera, recording, recordingStatus, response, responses } from './test-fixtures'
import { giveVideoFrames, MockMediaSource, MockSocket, mockStreamingBrowser } from './live-test-fixtures'

let overrides: Record<string, () => Response | Promise<Response>>
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  overrides = {}
  fetchMock = vi.fn<typeof fetch>(async (url) => {
    const path = String(url)
    if (overrides[path]) return overrides[path]()
    if (path === '/api/logout') return response(null, 204)
    if (!(path in responses)) throw new Error(`Unexpected request: ${path}`)
    return response(responses[path])
  })
  vi.stubGlobal('fetch', fetchMock)
})

async function openConsole() {
  render(<App />)
  await screen.findByRole('heading', { name: 'Camera' })
  // Let the camera, status and settings responses arrive.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}
async function openLogin() {
  overrides['/api/session'] = () => response({}, 401)
  render(<App />)
  await screen.findByRole('heading', { name: 'Sign in to your console' })
}
async function fillLogin(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText('Username'), 'operator')
  await user.type(screen.getByLabelText('Password'), 'not-a-real-password')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
}

describe('Camera console', () => {
  it('opens passwordless mode with a warning and supports ending/reconnecting a session', async () => {
    overrides['/api/session'] = () => response({ authenticated: true, csrf_token: 'test-csrf-token', auth_disabled: true })
    const user = userEvent.setup()
    await openConsole()
    expect(screen.getByRole('alert')).toHaveTextContent('Console login is disabled')
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/login')).toBe(false)
    await user.click(screen.getByRole('button', { name: 'End session' }))
    await screen.findByRole('heading', { name: 'Session ended' })
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Reconnect' }))
    await screen.findByRole('heading', { name: 'Camera' })
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/session')).toHaveLength(2)
  })

  it('offers explicit reconnection on passwordless expiry instead of a password form or retry loop', async () => {
    overrides['/api/session'] = () => response({ authenticated: true, csrf_token: 'test-csrf-token', auth_disabled: true })
    overrides['/api/camera'] = () => response({}, 401)
    const user = userEvent.setup()
    render(<App />)
    await screen.findByRole('heading', { name: 'Session ended' })
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/session')).toHaveLength(1)
    delete overrides['/api/camera']
    await user.click(screen.getByRole('button', { name: 'Reconnect' }))
    await screen.findByRole('heading', { name: 'Camera' })
  })

  it('returns to password login if the server disables passwordless mode during reconnection', async () => {
    overrides['/api/session'] = () => response({ authenticated: true, csrf_token: 'test-csrf-token', auth_disabled: true })
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'End session' }))
    await screen.findByRole('heading', { name: 'Session ended' })
    overrides['/api/session'] = () => response({}, 401)
    await user.click(screen.getByRole('button', { name: 'Reconnect' }))
    await screen.findByRole('heading', { name: 'Sign in to your console' })
  })


  it.each(['ptz', 'firewall', 'logout'] as const)('offers passwordless reconnection after a cross-tab CSRF mismatch on %s', async target => {
    mockStreamingBrowser()
    overrides['/api/session'] = () => response({ authenticated: true, csrf_token: 'test-csrf-token', auth_disabled: true })
    overrides['/api/camera'] = () => response(liveCamera)
    overrides['/api/ptz'] = () => response({}, 403)
    let rejectFirewall = false
    overrides['/api/camera-internet'] = () => rejectFirewall ? response({}, 403) : response({ configured: true, access: 'allowed', mode: 'persistent', restore_at: null, message: 'Fixture' })
    if (target === 'logout') overrides['/api/logout'] = () => response({}, 403)
    const user = userEvent.setup()
    await openConsole()
    if (target === 'ptz') {
      await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
      await user.click(screen.getByRole('button', { name: 'Pan left' }))
    }
    else if (target === 'logout') await user.click(screen.getByRole('button', { name: 'End session' }))
    else {
      await user.click(screen.getByRole('button', { name: 'Settings' }))
      await waitFor(() => expect(screen.getByRole('button', { name: 'Block internet' })).toBeEnabled())
      rejectFirewall = true
      await user.click(screen.getByRole('button', { name: 'Block internet' }))
    }
    await screen.findByRole('heading', { name: 'Session ended' })
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    rejectFirewall = false
    await user.click(screen.getByRole('button', { name: 'Reconnect' }))
    await screen.findByRole('heading', { name: target === 'ptz' || target === 'logout' ? 'Camera' : 'Settings', level: 1 })
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/session')).toHaveLength(2)
  })


  it('signs in without writing credentials or tokens to browser persistence', async () => {
    const storage = vi.spyOn(Storage.prototype, 'setItem')
    const user = userEvent.setup()
    await openLogin()
    await fillLogin(user)
    await screen.findByRole('heading', { name: 'Camera' })
    expect(fetchMock).toHaveBeenCalledWith('/api/login', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', body: JSON.stringify({ username: 'operator', password: 'not-a-real-password' }),
    }))
    expect(storage).not.toHaveBeenCalled()
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })

  it('shows invalid credentials, clears the password, and allows retry', async () => {
    overrides['/api/login'] = () => response({}, 401)
    const user = userEvent.setup()
    await openLogin()
    await fillLogin(user)
    expect(await screen.findByRole('alert')).toHaveTextContent('Check your username and password')
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled()
    delete overrides['/api/login']
    await user.type(screen.getByLabelText('Password'), 'retry-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    await screen.findByRole('heading', { name: 'Camera' })
  })

  it('keeps all hardware controls disabled with reasons and never renders fake media or inline styles', async () => {
    const user = userEvent.setup()
    await openConsole()
    expect(screen.getByRole('region', { name: 'Offline video placeholder' })).toHaveTextContent('No live feed yet')
    for (const name of ['Snapshot', 'Audio']) {
      const button = screen.getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription(/vailable/)
    }
    await user.click(screen.getByRole('button', { name: 'Recording controls' }))
    expect(screen.getByRole('button', { name: 'Start recording' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Start recording' })).toHaveAccessibleDescription(/Server recording and storage are not configured/)
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    for (const name of ['Tilt up', 'Pan left', 'Stop', 'Pan right', 'Tilt down']) {
      const button = screen.getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription('Not probed: no hardware adapter configured.')
    }
    expect(document.querySelector('video, audio, canvas, iframe, [style]')).toBeNull()
    expect(fetchMock.mock.calls.every(([url, init]) => String(url) === '/api/session' ? init?.method === 'POST' : !init?.method || init.method === 'GET')).toBe(true)
  })

  it('gives each page its own URL and displays only server-confirmed empty history', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'History' }))
    const heading = screen.getByRole('heading', { name: 'History' })
    await waitFor(() => expect(heading).toHaveFocus())
    expect(screen.getByRole('button', { name: 'History' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('No recordings yet')).toBeInTheDocument()
    expect(screen.getByText('Motion log (0)')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    expect(screen.getByRole('heading', { name: 'Settings' })).toBeInTheDocument()
    expect(screen.getByText('Running')).toBeInTheDocument()
    expect(screen.getByText('0.1.0')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/settings')
    await user.click(screen.getByRole('button', { name: 'Live' }))
    expect(window.location.pathname).toBe('/')
  })

  it.each([['/history', 'History'], ['/settings', 'Settings'], ['/unknown', 'Camera']])('opens %s on the %s page after a refresh', async (path, name) => {
    window.history.replaceState(null, '', path)
    render(<App />)
    expect(await screen.findByRole('heading', { name, level: 1 })).toBeInTheDocument()
  })

  it('opens the requested page after signing in', async () => {
    window.history.replaceState(null, '', '/settings')
    const user = userEvent.setup()
    await openLogin()
    overrides['/api/login'] = () => response(responses['/api/session'])
    await fillLogin(user)
    expect(await screen.findByRole('heading', { name: 'Settings', level: 1 })).toBeInTheDocument()
  })

  it('follows Back and Forward, refreshing History and moving focus', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'History' }))
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const eventRequests = () => fetchMock.mock.calls.filter(([url]) => String(url) === '/api/events').length
    const before = eventRequests()
    act(() => window.history.back())
    const heading = await screen.findByRole('heading', { name: 'History', level: 1 })
    await waitFor(() => expect(heading).toHaveFocus())
    await waitFor(() => expect(eventRequests()).toBeGreaterThan(before))
    act(() => window.history.forward())
    expect(await screen.findByRole('heading', { name: 'Settings', level: 1 })).toBeInTheDocument()
  })

  it('leaves focus alone when only the hash changes, as with the skip link', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const heading = screen.getByRole('heading', { name: 'Settings', level: 1 })
    await waitFor(() => expect(heading).toHaveFocus())
    const button = screen.getByRole('button', { name: 'Settings' })
    button.focus()
    act(() => { window.dispatchEvent(new PopStateEvent('popstate')) })
    await new Promise(resolve => requestAnimationFrame(resolve))
    expect(button).toHaveFocus()
  })

  it('does not add a history entry when the current page is selected again', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const entries = window.history.length
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    expect(window.history.length).toBe(entries)
  })

  it('recovers from a session-check network error', async () => {
    overrides['/api/session'] = () => Promise.reject(new TypeError('offline'))
    const user = userEvent.setup()
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the server')
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    delete overrides['/api/session']
    await user.click(screen.getByRole('button', { name: 'Retry connection' }))
    await screen.findByRole('heading', { name: 'Camera' })
  })

  it('distinguishes unavailable history from an empty library and retries a failed resource', async () => {
    overrides['/api/recordings'] = () => response({}, 503)
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'History' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Recordings unavailable')
    expect(screen.getByRole('heading', { name: 'Recordings unavailable' })).toBeInTheDocument()
    expect(screen.queryByText('No recordings yet')).not.toBeInTheDocument()
    delete overrides['/api/recordings']
    await user.click(screen.getByRole('button', { name: 'Retry recordings' }))
    await screen.findByText('No recordings yet')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('fails closed on an unexpected supported capability response', async () => {
    overrides['/api/camera'] = () => response({ ...camera, capabilities: [{ ...camera.capabilities[0], state: 'supported' }] })
    await openConsole()
    expect(screen.getByRole('alert')).toHaveTextContent('No camera state has been assumed')
    expect(screen.getByRole('button', { name: 'Snapshot' })).toBeDisabled()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
  })

  it('returns to sign-in when a protected resource reports an expired session', async () => {
    overrides['/api/camera'] = () => response({}, 401)
    render(<App />)
    await screen.findByRole('heading', { name: 'Sign in to your console' })
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  })

  it('retains the console if logout fails, then signs out using CSRF and shows confirmation', async () => {
    overrides['/api/logout'] = () => response({}, 503)
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('You are still signed in')
    expect(screen.getByRole('heading', { name: 'Camera' })).toBeInTheDocument()
    delete overrides['/api/logout']
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await screen.findByRole('heading', { name: 'Sign in to your console' })
    expect(screen.getByRole('status')).toHaveTextContent('You have been signed out')
    expect(fetchMock).toHaveBeenCalledWith('/api/logout', expect.objectContaining({ method: 'POST', headers: { Accept: 'application/json', 'X-CSRF-Token': 'test-csrf-token' } }))
  })

  it('integrates live configuration, safe actual identity, automatic camera refresh and unchanged Settings firewall', async () => {
    mockStreamingBrowser()
    overrides['/api/camera'] = () => response({ ...liveCamera, model: '<img src=x onerror=alert(1)>', hardware_version: 'Reported hardware' })
    overrides['/api/system'] = () => response({ mode: 'live', camera_configured: true, recording_armed: false, storage: { configured: false }, version: 'test-live' })
    overrides['/api/health'] = () => response({ status: 'ok', mode: 'live' })
    const user = userEvent.setup()
    await openConsole()
    expect(screen.queryByLabelText('Camera configuration notice')).not.toBeInTheDocument()
    expect(screen.queryByText('Demo mode · No camera connected')).not.toBeInTheDocument()
    expect(MockSocket.instances).toHaveLength(1)
    act(() => { MockMediaSource.instances[0].open(); MockSocket.instances[0].negotiate() })
    const video = screen.getByLabelText('Configured camera stream') as HTMLVideoElement
    giveVideoFrames(video); fireEvent.playing(video)
    const nonDiagnosticCalls = () => fetchMock.mock.calls.filter(([url]) => url !== '/api/settings/connection-status').length
    const count = nonDiagnosticCalls()
    vi.useFakeTimers()
    try { await act(async () => { vi.advanceTimersByTime(60000) }) } finally { vi.useRealTimers() }
    expect(nonDiagnosticCalls()).toBe(count)
    fireEvent(window, new Event('online')) // Automatic refresh; there is no manual button.
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera')).toHaveLength(2))
    expect(MockSocket.instances).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const identity = screen.getByRole('heading', { name: 'Camera and server' }).closest('section')!
    expect(within(identity).getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(identity.querySelector('img')).toBeNull()
    expect(within(identity).getByText('Reported hardware')).toBeInTheDocument()
    expect(within(identity).getByText('Live camera')).toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: 'Camera internet access' })).toBeInTheDocument()
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera-internet')).toHaveLength(1)
    expect(MockSocket.instances[0].close).toHaveBeenCalledOnce()
    const afterSettings = nonDiagnosticCalls()
    vi.useFakeTimers()
    try { await act(async () => { vi.advanceTimersByTime(60000) }) } finally { vi.useRealTimers() }
    expect(nonDiagnosticCalls()).toBe(afterSettings)
  })

  it('reports server-armed motion clips in live mode without enabling tracking', async () => {
    const user = userEvent.setup()
    overrides['/api/system'] = () => response({ mode: 'live', camera_configured: true, recording_armed: true, storage: { configured: true }, version: 'test' })
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    expect(screen.getByText('Recording on motion').nextElementSibling).toHaveTextContent('Ready')
    expect(await screen.findByRole('switch', { name: 'Record on motion' })).toBeInTheDocument()
  })

  it('loads the recording library again on History entry and reports configured storage without arming automatic recording', async () => {
    const user = userEvent.setup()
    overrides['/api/recording'] = () => response(recordingStatus)
    overrides['/api/system'] = () => response({ ...responses['/api/system'] as object, storage: { configured: true } })
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Recording controls' }))
    expect(screen.getByRole('button', { name: 'Start recording' })).toBeEnabled()
    overrides['/api/recordings'] = () => response({ items: [recording], source: 'server' })
    await user.click(screen.getByRole('button', { name: 'History' }))
    expect(await screen.findByRole('button', { name: 'Play recording' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    expect(screen.getByText('Recording on motion').nextElementSibling).toHaveTextContent('Not active')
    expect(await screen.findByText('4.0 KiB')).toBeInTheDocument()
    expect(screen.getByText('Recording storage configured').nextElementSibling).toHaveTextContent('Yes')
  })

  it.each(['/api/recording', '/api/recordings'])('offers passwordless reconnection after %s refuses the session', async endpoint => {
    overrides['/api/session'] = () => response({ authenticated: true, csrf_token: 'csrf', auth_disabled: true })
    overrides[endpoint] = () => response({ detail: 'secret' }, 403)
    render(<App />)
    await screen.findByRole('heading', { name: 'Session ended' })
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('secret')
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/session')).toHaveLength(1)
  })

  it.each(['pending', 'uncertain'])('preserves %s PTZ safety state through failed camera refresh and recovery', async state => {
    mockStreamingBrowser()
    overrides['/api/camera'] = () => response(liveCamera)
    let finish!: (value: Response) => void
    overrides['/api/ptz'] = () => state === 'pending'
      ? new Promise(resolve => { finish = resolve }) : response({}, 502)
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    await user.click(screen.getByRole('button', { name: 'Small step' }))
    await user.click(screen.getByRole('button', { name: 'Pan left' }))
    if (state === 'uncertain') expect(screen.getByRole('alert')).toHaveTextContent('Movement status is uncertain')
    await user.click(screen.getByRole('button', { name: 'More controls' }))
    overrides['/api/camera'] = () => response({}, 502)
    fireEvent(window, new Event('online'))
    await screen.findByRole('button', { name: 'Retry camera' })
    expect(MockSocket.instances[0].close).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
    overrides['/api/camera'] = () => response(liveCamera)
    await user.click(screen.getByRole('button', { name: 'Retry camera' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry camera' })).not.toBeInTheDocument())
    expect(MockSocket.instances).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Small step' })).toHaveAttribute('aria-pressed', 'true')
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/ptz')).toHaveLength(1)
    overrides['/api/ptz'] = () => response({ status: 'accepted', action: 'stop', message: 'Accepted' })
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    if (state === 'pending') {
      expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
      await act(async () => finish(response({ status: 'accepted', action: 'left', message: 'stale result' })))
    }
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeEnabled()
    expect(screen.getByText('Stopped.')).toBeVisible()
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/ptz')).toHaveLength(2)
  })


  it.each([true, false])('monitors PTZ and continues slow recovery (recovery succeeds: %s) without moving', async succeeds => {
    mockStreamingBrowser()
    const unavailable = { ...liveCamera, capabilities: liveCamera.capabilities.map(c => c.id === 'ptz' ? { ...c, state: 'temporarily_unavailable' } : c) }
    let calls = 0
    overrides['/api/camera'] = () => response(++calls > 1 && succeeds ? liveCamera : unavailable)
    vi.useFakeTimers()
    try {
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      fireEvent.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
      expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
      for (const delay of [2500, 5000, 10000, 30000, 30000]) {
        await act(async () => { await vi.advanceTimersByTimeAsync(delay) })
      }
      expect(screen.getByRole('button', { name: 'Pan left' }).hasAttribute('disabled')).toBe(!succeeds)
      expect(calls).toBe(succeeds ? 4 : 6)
      expect(fetchMock.mock.calls.some(([url]) => url === '/api/ptz')).toBe(false)
    } finally { vi.useRealTimers() }
  })

  it('continues discovery recovery after a failed HTTP retry, then monitors health', async () => {
    mockStreamingBrowser()
    let calls = 0
    overrides['/api/camera'] = () => {
      calls++
      if (calls === 2) return response({}, 502)
      return response(calls > 2 ? liveCamera : { ...liveCamera, capabilities: liveCamera.capabilities.map(c => c.id === 'ptz' ? { ...c, state: 'temporarily_unavailable' } : c) })
    }
    vi.useFakeTimers()
    try {
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
      fireEvent.click(screen.getByRole('button', { name: 'Pan & tilt controls' }))
      expect(screen.getByRole('button', { name: 'Pan left' })).toBeDisabled()
      await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
      expect(screen.getByRole('button', { name: 'Pan & tilt controls' })).toHaveAttribute('aria-expanded', 'true')
      expect(screen.getByRole('button', { name: 'Pan left' })).toBeEnabled()
      await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
      await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
      expect(calls).toBe(5)
      expect(fetchMock.mock.calls.some(([url]) => url === '/api/ptz')).toBe(false)
    } finally { vi.useRealTimers() }
  })


  it('cancels scheduled camera recovery on unmount', async () => {
    mockStreamingBrowser()
    overrides['/api/camera'] = () => response({ ...liveCamera, capabilities: liveCamera.capabilities.map(c => c.id === 'ptz' ? { ...c, state: 'temporarily_unavailable' } : c) })
    vi.useFakeTimers()
    try {
      const view = render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      view.unmount()
      await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera')).toHaveLength(1)
    } finally { vi.useRealTimers() }
  })

  it.each(['http', 'network'])('recovers even when the first camera request fails (%s), without replaying commands', async failure => {
    mockStreamingBrowser()
    let calls = 0
    overrides['/api/camera'] = () => {
      if (++calls > 1) return response(liveCamera)
      if (failure === 'network') throw new TypeError('offline')
      return response({}, 502)
    }
    vi.useFakeTimers()
    try {
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(screen.getByRole('button', { name: 'Retry camera' })).toBeVisible()
      await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
      expect(screen.queryByRole('button', { name: 'Retry camera' })).not.toBeInTheDocument()
      expect(MockSocket.instances).toHaveLength(1)
      expect(calls).toBe(2)
      expect(fetchMock.mock.calls.some(([url]) => url === '/api/ptz')).toBe(false)
    } finally { vi.useRealTimers() }
  })

  it('suspends camera monitoring while hidden and resumes on visibility', async () => {
    mockStreamingBrowser()
    overrides['/api/camera'] = () => response(liveCamera)
    vi.useFakeTimers()
    try {
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
      await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera')).toHaveLength(1)
      hidden.mockReturnValue(false)
      await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera')).toHaveLength(2)
      hidden.mockRestore()
    } finally { vi.useRealTimers() }
  })


})
