import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { api } from './api'
import type { ConnectionSettings, ConnectionStatus, DiscoveredConnections } from './api'
import { connectionSettings, connectionStatus, liveCamera, response, responses } from './test-fixtures'
import { mockStreamingBrowser } from './live-test-fixtures'

const discovered: DiscoveredConnections = {
  camera_ipv4: '192.168.4.20', rtsp_url: 'rtsp://192.168.1.46:9554/stream1',
  onvif_url: 'http://192.168.1.46:3020/onvif/device_service', onvif_events_origin: '',
}
let settings: ConnectionSettings
let diagnostics: ConnectionStatus
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  mockStreamingBrowser()
  settings = { ...connectionSettings, camera_password_set: true, values: {
    ...connectionSettings.values, router_url: 'http://192.168.1.46', camera_ipv4: discovered.camera_ipv4,
    camera_mode: 'live', camera_username: 'local-user', rtsp_url: 'rtsp://192.168.1.46:8554/stream2',
    onvif_url: 'http://192.168.1.46:2020/onvif/device_service',
  } }
  diagnostics = structuredClone(connectionStatus) as ConnectionStatus
  Object.assign(diagnostics.checks.find(c => c.id === 'discovery')!, { status: 'error', title: 'Router discovery', detail: 'Enter the router administrator password to detect camera addresses automatically.', fields: ['router_password'] })
  Object.assign(diagnostics.checks.find(c => c.id === 'credentials')!, { status: 'unknown', fields: [] })
  Object.assign(diagnostics.checks.find(c => c.id === 'video')!, { status: 'waiting' })
  fetchMock = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/settings/connection-status') return response(diagnostics)
    if (url === '/api/settings/connections') {
      if (init?.method === 'PUT') {
        const { router_password, camera_password, ...values } = JSON.parse(String(init.body))
        const cameraChanged = values.rtsp_url !== settings.values.rtsp_url || camera_password !== null
        settings = { ...settings, values, revision: settings.revision + 1, restart_required: cameraChanged,
          router_password_set: router_password === null ? settings.router_password_set : !!router_password }
        diagnostics = { checks: diagnostics.checks.map(c => c.id === 'discovery' ? { ...c, status: 'ok', fields: [], detail: 'Camera mappings read automatically.' } : c), discovered }
      }
      return response(settings)
    }
    return response(url === '/api/camera' ? liveCamera : responses[String(url)])
  })
  vi.stubGlobal('fetch', fetchMock)
})

async function openSettings() {
  render(<App />)
  await screen.findByRole('heading', { name: 'Camera' })
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
  await screen.findByLabelText('Router password')
}
const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')

describe('automatic camera mapping setup', () => {
  it('asks only for the missing router password, then detects mapped addresses without manual URL editing', async () => {
    await openSettings()
    const password = screen.getByLabelText('Router password')
    expect(password).toHaveAttribute('aria-invalid', 'true')
    expect(password.closest('details')).toHaveAttribute('open')
    expect(screen.getByLabelText('Camera password')).not.toHaveAttribute('aria-invalid')
    expect(screen.getByRole('button', { name: 'Save password & detect camera' })).toBeDisabled()
    fireEvent.change(password, { target: { value: 'router-private-value' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save password & detect camera' }))
    await waitFor(() => expect(screen.getByLabelText('RTSP URL')).toHaveTextContent('rtsp://192.168.1.46:9554/stream2'))
    expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent(discovered.onvif_url)
    expect(screen.getByLabelText('RTSP URL')).toHaveAttribute('data-detected', 'true')
    expect(screen.getByLabelText('RTSP URL')).not.toHaveAttribute('aria-invalid')
    expect(screen.getByLabelText('Router password')).toHaveValue('')
    expect(puts()).toHaveLength(1)
    expect(JSON.parse(String(puts()[0][1]?.body))).toMatchObject({ router_password: 'router-private-value', camera_password: null, rtsp_url: 'rtsp://192.168.1.46:8554/stream2' })
    // A changed mapped port is still a new credential destination. Authorize it
    // with an explicit password instead of silently forwarding an existing one.
    expect(screen.getByLabelText('Camera password')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    expect(screen.getByText(/Camera addresses detected automatically/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'camera-private-value' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save connections' }))
    await waitFor(() => expect(puts()).toHaveLength(2))
    expect(JSON.parse(String(puts()[1][1]?.body))).toMatchObject({ router_password: null, camera_password: 'camera-private-value', rtsp_url: 'rtsp://192.168.1.46:9554/stream2', onvif_url: discovered.onvif_url })
  })

  it('keeps entered camera credentials when automatic address discovery finishes in the background', async () => {
    let finish!: (value: Response) => void
    const original = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation((url, init) => url === '/api/settings/connection-status' ? new Promise(resolve => { finish = resolve }) : original(url, init))
    await openSettings()
    fireEvent.change(screen.getByLabelText('Camera username'), { target: { value: 'keep-this-account' } })
    fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'keep-this-draft' } })
    await act(async () => finish(response({ ...diagnostics, discovered })))
    expect(screen.getByLabelText('RTSP URL')).toHaveTextContent('rtsp://192.168.1.46:9554/stream2')
    expect(screen.getByLabelText('Camera username')).toHaveValue('keep-this-account')
    expect(screen.getByLabelText('Camera password')).toHaveValue('keep-this-draft')
    expect(puts()).toHaveLength(0)
  })

  it('does not replace a working video address or require an unnecessary router password', async () => {
    diagnostics = { checks: (structuredClone(connectionStatus) as ConnectionStatus).checks,
      discovered: { ...discovered, onvif_url: settings.values.onvif_url } }
    await openSettings()
    expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(settings.values.rtsp_url)
    expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save password & detect camera' })).not.toBeInTheDocument()
    expect(puts()).toHaveLength(0)
  })

  it.each(['other-router', 'other-camera'])('does not auto-apply stale discovery for an %s', async which => {
    diagnostics.discovered = which === 'other-router' ? { ...discovered, rtsp_url: 'rtsp://192.168.1.99:9554/stream1' } : { ...discovered, camera_ipv4: '192.168.4.99' }
    await openSettings()
    expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(settings.values.rtsp_url)
    expect(puts()).toHaveLength(0)
  })

  it('explains a deployment 404 without claiming it is automatically retrying', async () => {
    const original = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation((url, init) => url === '/api/settings/connection-status' ? Promise.resolve(response({}, 404)) : original(url, init))
    await openSettings()
    expect(screen.getByRole('region', { name: 'Setup checklist' })).toHaveTextContent('Update the web proxy and API together')
    expect(screen.queryByText(/Retrying automatically/)).not.toBeInTheDocument()
    expect(screen.queryByText('Server request failed (404). Please try again.')).not.toBeInTheDocument()
  })

  it.each([
    { ...discovered, rtsp_url: 'rtsp://user:secret@192.168.1.46/stream1' },
    { ...discovered, onvif_url: 'javascript:alert(1)' },
    { ...discovered, camera_ipv4: '999.168.4.20' },
  ])('rejects malformed or credential-bearing discovered endpoints', async invalid => {
    fetchMock.mockResolvedValueOnce(response({ ...diagnostics, discovered: invalid }))
    await expect(api.connectionStatus()).rejects.toThrow('No camera state has been assumed')
  })
})
