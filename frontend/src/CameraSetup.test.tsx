import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { api } from './api'
import type { ConnectionSettings, ConnectionStatus } from './api'
import { connectionSettings, connectionStatus, liveCamera, response, responses } from './test-fixtures'
import { MockSocket, mockStreamingBrowser } from './live-test-fixtures'

const CONNECT = '/api/settings/connect', FIND = '/api/settings/find-router', STATUS = '/api/settings/connection-status', SETTINGS = '/api/settings/connections'
const configured: ConnectionSettings = { ...connectionSettings, revision: 4, router_password_set: true, camera_password_set: true, values: {
  router_url: 'http://192.168.1.46', camera_ipv4: '192.168.4.2', camera_mode: 'live', camera_username: 'local-user', transcode_audio: true,
  rtsp_url: 'rtsp://192.168.1.46:8554/stream1', onvif_url: 'http://192.168.1.46:2020/onvif/device_service', onvif_events_origin: '' } }
let settings: ConnectionSettings
let status: ConnectionStatus
let overrides: Record<string, () => Response | Promise<Response>>
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
function check(id: string, changes: object) { Object.assign(status.checks.find(c => c.id === id)!, changes) }
function cameraOffline() {
  check('discovery', { status: 'error', title: 'Camera offline', detail: 'The router is working, but the camera is not connected to its Wi-Fi.' })
  check('credentials', { status: 'unknown' }); check('video', { status: 'waiting' })
}
beforeEach(() => {
  mockStreamingBrowser()
  settings = structuredClone(configured)
  status = structuredClone(connectionStatus) as ConnectionStatus
  overrides = {}
  fetchMock = vi.fn<typeof fetch>(async url => {
    const path = String(url)
    if (overrides[path]) return overrides[path]()
    if (path === STATUS) return response(status)
    if (path === SETTINGS) return response(settings)
    return response(path === '/api/camera' ? liveCamera : responses[path])
  })
  vi.stubGlobal('fetch', fetchMock)
})
const calls = (path: string) => fetchMock.mock.calls.filter(([url]) => url === path)
const card = () => within(screen.getByRole('region', { name: 'Camera connection' }))
async function openSettings() {
  render(<App />)
  await screen.findByRole('heading', { name: 'Camera' })
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
  await screen.findByRole('region', { name: 'Camera connection' })
}
function firstRun() {
  settings = structuredClone(connectionSettings)
  check('configuration', { status: 'error', fields: ['camera_mode', 'camera_username', 'camera_password'] })
  check('video', { status: 'optional' })
}
function fill(label: string, value: string) { fireEvent.change(screen.getByLabelText(label), { target: { value } }) }

describe('camera setup', () => {
  it('shows one status and no form or addresses when the camera works', async () => {
    await openSettings()
    expect(await screen.findByRole('button', { name: 'Change connection' })).toBeEnabled()
    expect(card().getByRole('status')).toHaveTextContent('Camera is working')
    expect(screen.queryByLabelText('Camera password')).not.toBeInTheDocument()
    expect(screen.getByText('Technical details').parentElement).not.toHaveAttribute('open')
    expect(screen.queryByRole('img', { name: 'Settings need attention' })).not.toBeInTheDocument()
  })

  it('says the camera is offline instead of blaming a password or address', async () => {
    cameraOffline()
    check('configuration', { status: 'waiting', detail: 'The video service is starting.' }) // Less useful than the real cause.
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Camera offline' }))
    expect(await screen.findByRole('button', { name: 'Check again' })).toBeEnabled()
    expect(card().getByRole('status')).toHaveTextContent('not connected to its Wi-Fi')
    expect(screen.queryByLabelText('Camera password')).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Settings need attention' })).toBeInTheDocument()
  })

  it.each([['router_password', 'Router password', 'discovery'], ['camera_password', 'Camera password', 'credentials']])('opens the form and marks only %s when it is rejected', async (field, label, id) => {
    check(id, { status: 'error', title: 'Login rejected', fields: [field] })
    check('video', { status: 'waiting' })
    await openSettings()
    expect(await screen.findByLabelText(label)).toHaveAttribute('aria-invalid', 'true')
    const other = label === 'Router password' ? 'Camera password' : 'Router password'
    expect(screen.getByLabelText(other)).not.toHaveAttribute('aria-invalid')
    expect(screen.getByLabelText(label)).toHaveValue('')
  })

  it('sets up a camera from an address and two logins, then waits for the server to apply it', async () => {
    firstRun()
    await openSettings()
    await screen.findByLabelText('Router address')
    expect(card().getByRole('status')).toHaveTextContent('Connect your camera')
    fill('Router address', '192.168.1.46'); fill('Router password', 'router-secret'); fill('Camera username', 'local-user'); fill('Camera password', 'camera-secret')
    overrides[CONNECT] = () => { settings = { ...configured, restart_required: true }; return response({ ...settings, applying: true }) }
    vi.useFakeTimers()
    try {
      fireEvent.submit(screen.getByRole('form', { name: 'Connect camera' }))
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(card().getByRole('status')).toHaveTextContent('Applying your settings')
      expect(screen.queryByLabelText('Camera password')).not.toBeInTheDocument()
      const [, init] = calls(CONNECT)[0]
      expect(JSON.parse(String(init?.body))).toEqual({ router_url: '192.168.1.46', router_password: 'router-secret', camera_username: 'local-user', camera_password: 'camera-secret', camera_ipv4: '', transcode_audio: false })
      expect(init?.headers).toMatchObject({ 'X-CSRF-Token': 'test-csrf-token', 'If-Match': '0' })
      overrides[SETTINGS] = () => response({}, 502) // The API is restarting.
      await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
      expect(card().getByRole('status')).toHaveTextContent('Applying your settings')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      delete overrides[SETTINGS]
      settings = { ...configured }; status = structuredClone(connectionStatus) as ConnectionStatus
      await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
      expect(card().getByRole('status')).toHaveTextContent('Camera is working')
      expect(calls(CONNECT)).toHaveLength(1)
    } finally { vi.useRealTimers() }
  })

  it('explains what to do if the server never applies the settings', async () => {
    await openSettings()
    fireEvent.click(await screen.findByRole('button', { name: 'Change connection' }))
    overrides[CONNECT] = () => { settings = { ...configured, restart_required: true }; return response({ ...settings, applying: true }) }
    vi.useFakeTimers()
    try {
      fireEvent.submit(screen.getByRole('form', { name: 'Connect camera' }))
      await act(async () => { await vi.advanceTimersByTimeAsync(61000) })
      expect(card().getByRole('alert')).toHaveTextContent('make camera-apply')
    } finally { vi.useRealTimers() }
  })

  it('shows the server’s advice, keeps what was typed and allows a retry', async () => {
    firstRun()
    await openSettings()
    await screen.findByLabelText('Router address')
    fill('Router address', '192.168.1.46'); fill('Camera username', 'local-user'); fill('Camera password', 'camera-secret')
    overrides[CONNECT] = () => response({ detail: 'Enter the router password' }, 422)
    fireEvent.submit(screen.getByRole('form', { name: 'Connect camera' }))
    expect(await card().findByRole('alert')).toHaveTextContent('Enter the router password.')
    expect(screen.getByLabelText('Camera password')).toHaveValue('camera-secret')
    expect(screen.getByRole('button', { name: 'Connect camera' })).toBeEnabled()
  })

  it('finds the router on request, never on its own', async () => {
    firstRun()
    await openSettings()
    const find = await screen.findByRole('button', { name: 'Find it for me' })
    expect(calls(FIND)).toHaveLength(0)
    overrides[FIND] = () => response({ routers: ['http://192.168.1.42'] })
    fireEvent.click(find)
    await waitFor(() => expect(screen.getByLabelText('Router address')).toHaveValue('http://192.168.1.42'))
    overrides[FIND] = () => response({ routers: ['http://192.168.1.42', 'http://192.168.1.50'] })
    fireEvent.click(screen.getByRole('button', { name: 'Find it for me' }))
    fireEvent.click(await screen.findByRole('button', { name: '192.168.1.50' }))
    expect(screen.getByLabelText('Router address')).toHaveValue('http://192.168.1.50')
    overrides[FIND] = () => response({ routers: [] })
    fireEvent.click(screen.getByRole('button', { name: 'Find it for me' }))
    expect(await screen.findByText(/No router was found/)).toBeInTheDocument()
    expect(calls(CONNECT)).toHaveLength(0)
  })

  it('does not ask for an address the server already follows', async () => {
    settings.router_transport = { hostname: 'esp32-nat-router.local', router_url: 'http://esp32-nat-router.local' }
    await openSettings()
    fireEvent.click(await screen.findByRole('button', { name: 'Change connection' }))
    expect(screen.getByText('Router found automatically: esp32-nat-router.local')).toBeInTheDocument()
    expect(screen.queryByLabelText('Router address')).not.toBeInTheDocument()
    overrides[CONNECT] = () => response({ ...settings, applying: false })
    fireEvent.submit(screen.getByRole('form', { name: 'Connect camera' }))
    await screen.findByRole('button', { name: 'Change connection' })
    expect(JSON.parse(String(calls(CONNECT)[0][1]?.body))).toMatchObject({ router_url: '', router_password: null, camera_password: null })
  })

  it('never replaces a draft or remounts video while status refreshes', async () => {
    cameraOffline()
    vi.useFakeTimers()
    try {
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(MockSocket.instances).toHaveLength(1)
      await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
      expect(MockSocket.instances).toHaveLength(1)
      fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      fireEvent.click(screen.getByRole('button', { name: 'Change connection' }))
      fill('Camera username', 'draft-user'); fill('Camera password', 'draft-secret')
      status = structuredClone(connectionStatus) as ConnectionStatus
      await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
      expect(card().getByRole('status')).toHaveTextContent('Camera is working')
      expect(screen.getByLabelText('Camera username')).toHaveValue('draft-user')
      expect(screen.getByLabelText('Camera password')).toHaveValue('draft-secret')
      expect(calls(CONNECT)).toHaveLength(0)
    } finally { vi.useRealTimers() }
  })

  it('returns to sign-in when the session expires during setup', async () => {
    await openSettings()
    fireEvent.click(await screen.findByRole('button', { name: 'Change connection' }))
    overrides[CONNECT] = () => response({}, 401)
    fireEvent.submit(screen.getByRole('form', { name: 'Connect camera' }))
    await screen.findByRole('heading', { name: 'Sign in to your console' })
  })

  it.each([
    { checks: [] },
    { checks: connectionStatus.checks.map(c => ({ ...c, status: 'verified-password' })) },
    { checks: connectionStatus.checks.map(c => ({ ...c, fields: ['arbitrary_field'] })) },
    { checks: connectionStatus.checks.map(c => ({ ...c, id: 'video' })) },
  ])('rejects invalid diagnostic contracts instead of assuming a working camera', async invalid => {
    fetchMock.mockResolvedValueOnce(response(invalid))
    await expect(api.connectionStatus()).rejects.toThrow('No camera state has been assumed')
  })
})
