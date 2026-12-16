import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { camera, liveCamera, response, responses } from './test-fixtures'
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
  await screen.findByRole('heading', { name: 'Live view' })
  await waitFor(() => expect(screen.queryByText('Loading server diagnostics…')).not.toBeInTheDocument())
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
    await screen.findByRole('heading', { name: 'Live view' })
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
    await screen.findByRole('heading', { name: 'Live view' })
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
    overrides['/api/camera-internet'] = () => rejectFirewall ? response({}, 403) : response({ configured: true, access: 'blocked', mode: 'blocked', restore_at: null, message: 'Fixture' })
    if (target === 'logout') overrides['/api/logout'] = () => response({}, 403)
    const user = userEvent.setup()
    await openConsole()
    if (target === 'ptz') await user.click(screen.getByRole('button', { name: 'Pan left' }))
    else if (target === 'logout') await user.click(screen.getByRole('button', { name: 'End session' }))
    else {
      await user.click(screen.getByRole('button', { name: 'Settings' }))
      await waitFor(() => expect(screen.getByRole('button', { name: 'Block Internet now' })).toBeEnabled())
      rejectFirewall = true
      await user.click(screen.getByRole('button', { name: 'Block Internet now' }))
    }
    await screen.findByRole('heading', { name: 'Session ended' })
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    rejectFirewall = false
    await user.click(screen.getByRole('button', { name: 'Reconnect' }))
    await screen.findByRole('heading', { name: 'Live view' })
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/session')).toHaveLength(2)
  })


  it('signs in without writing credentials or tokens to browser persistence', async () => {
    const storage = vi.spyOn(Storage.prototype, 'setItem')
    const user = userEvent.setup()
    await openLogin()
    await fillLogin(user)
    await screen.findByRole('heading', { name: 'Live view' })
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
    await screen.findByRole('heading', { name: 'Live view' })
  })

  it('keeps all hardware controls disabled with reasons and never renders fake media or inline styles', async () => {
    await openConsole()
    expect(screen.getByRole('region', { name: 'Offline video placeholder' })).toHaveTextContent('not a live feed')
    expect(screen.getAllByText('Unknown')).toHaveLength(7)
    for (const name of ['Start recording', 'Snapshot', 'Audio', 'Tilt up', 'Pan left', 'Stop', 'Pan right', 'Tilt down', 'Auto tracking']) {
      const button = screen.getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription('Not probed: no hardware adapter configured.')
    }
    expect(document.querySelector('video, audio, canvas, iframe, [style]')).toBeNull()
    expect(fetchMock.mock.calls.every(([url, init]) => String(url) === '/api/session' ? init?.method === 'POST' : !init?.method || init.method === 'GET')).toBe(true)
  })

  it('uses client-state navigation at the root and displays only server-confirmed empty history', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'History' }))
    const heading = screen.getByRole('heading', { name: 'History' })
    await waitFor(() => expect(heading).toHaveFocus())
    expect(screen.getByRole('button', { name: 'History' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('No recordings yet')).toBeInTheDocument()
    expect(screen.getByText('No events to show')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start recording' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    expect(screen.getByRole('heading', { name: 'Settings & diagnostics' })).toBeInTheDocument()
    expect(screen.getByText('OK · demo API only')).toBeInTheDocument()
    expect(screen.getByText('0.1.0')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/')
    expect(window.location.hash).toBe('')
  })

  it('recovers from a session-check network error', async () => {
    overrides['/api/session'] = () => Promise.reject(new TypeError('offline'))
    const user = userEvent.setup()
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the server')
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    delete overrides['/api/session']
    await user.click(screen.getByRole('button', { name: 'Retry connection' }))
    await screen.findByRole('heading', { name: 'Live view' })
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
    expect(screen.getAllByText('Unknown')).toHaveLength(7)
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
    expect(screen.getByRole('heading', { name: 'Live view' })).toBeInTheDocument()
    delete overrides['/api/logout']
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await screen.findByRole('heading', { name: 'Sign in to your console' })
    expect(screen.getByRole('status')).toHaveTextContent('You have been signed out')
    expect(fetchMock).toHaveBeenCalledWith('/api/logout', expect.objectContaining({ method: 'POST', headers: { Accept: 'application/json', 'X-CSRF-Token': 'test-csrf-token' } }))
  })

  it('does not present a healthy API as a verified camera in settings', async () => {
    const user = userEvent.setup()
    await openConsole()
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const identity = screen.getByRole('heading', { name: 'Camera identity' }).closest('section')!
    expect(within(identity).getByText('Hardware verified').nextElementSibling).toHaveTextContent('No')
    expect(screen.getByText('A healthy API does not indicate a connected or working camera.')).toBeInTheDocument()
  })

  it('integrates live configuration, safe actual identity, manual camera refresh and unchanged Settings firewall', async () => {
    mockStreamingBrowser()
    overrides['/api/camera'] = () => response({ ...liveCamera, model: '<img src=x onerror=alert(1)>', hardware_version: 'Reported hardware' })
    overrides['/api/system'] = () => response({ mode: 'live', camera_configured: true, recording_armed: false, storage: { configured: false }, version: 'test-live' })
    overrides['/api/health'] = () => response({ status: 'ok', mode: 'live' })
    const user = userEvent.setup()
    await openConsole()
    expect(screen.getByText('Live mode · Camera configured')).toBeInTheDocument()
    expect(screen.queryByText('Demo mode · No camera connected')).not.toBeInTheDocument()
    expect(MockSocket.instances).toHaveLength(1)
    act(() => { MockMediaSource.instances[0].open(); MockSocket.instances[0].negotiate() })
    const video = screen.getByLabelText('Configured camera stream') as HTMLVideoElement
    giveVideoFrames(video); fireEvent.playing(video)
    const count = fetchMock.mock.calls.length
    vi.useFakeTimers()
    try { await act(async () => { vi.advanceTimersByTime(60000) }) } finally { vi.useRealTimers() }
    expect(fetchMock).toHaveBeenCalledTimes(count)
    await user.click(screen.getByRole('button', { name: 'Refresh camera' }))
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera')).toHaveLength(2))
    expect(MockSocket.instances).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    const identity = screen.getByRole('heading', { name: 'Camera identity' }).closest('section')!
    expect(within(identity).getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(identity.querySelector('img')).toBeNull()
    expect(within(identity).getByText('Reported hardware')).toBeInTheDocument()
    expect(screen.getByText('OK · live API')).toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: 'Camera Internet firewall' })).toBeInTheDocument()
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/camera-internet')).toHaveLength(1)
    expect(MockSocket.instances[0].close).toHaveBeenCalledOnce()
    const afterSettings = fetchMock.mock.calls.length
    vi.useFakeTimers()
    try { await act(async () => { vi.advanceTimersByTime(60000) }) } finally { vi.useRealTimers() }
    expect(fetchMock).toHaveBeenCalledTimes(afterSettings)
  })

})
