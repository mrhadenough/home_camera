import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ConnectionSettings from './ConnectionSettings'
import type { ConnectionCheck, ConnectionSettings as Settings, DiscoveredConnections } from './api'
import { connectionSettings, response, session } from './test-fixtures'

const hostname = 'esp32-nat-router.local'
const detected: DiscoveredConnections = {
  camera_ipv4: '192.168.4.2', rtsp_url: `rtsp://${hostname}:8554/stream1`,
  onvif_url: `http://${hostname}:2020/onvif/device_service`, onvif_events_origin: `http://${hostname}:1024`,
}
const video = (status: ConnectionCheck['status']): ConnectionCheck[] => [
  { id: 'video', status, title: 'Video', detail: 'Video check', fields: [] },
]
let saved: Settings
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  saved = { ...structuredClone(connectionSettings), camera_password_set: true,
    router_transport: { hostname, router_url: `http://${hostname}` }, values: {
      ...connectionSettings.values, router_url: 'http://192.168.1.46', camera_ipv4: '192.168.4.2',
      camera_mode: 'live', camera_username: 'local-user', rtsp_url: 'rtsp://192.168.1.46:8554/stream2',
      onvif_url: 'http://192.168.1.46:2020/onvif/device_service', onvif_events_origin: 'http://192.168.1.46:1024',
    } }
  fetchMock = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/router-network') return response({ enabled: true, hostname, active_ipv4: '192.168.1.42',
      observed_ipv4: '192.168.1.42', state: 'ready', checked_at: null, changed_at: null })
    if (init?.method === 'PUT') {
      const { camera_password, router_password, ...values } = JSON.parse(String(init.body))
      saved = { ...saved, values, revision: saved.revision + 1 }
    }
    return response(saved)
  })
  vi.stubGlobal('fetch', fetchMock)
})
const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')
async function open(discovered: DiscoveredConnections | null = detected, checks = video('waiting')) {
  const props = { session, onSaved: vi.fn(), onExpired: vi.fn(), discovered: discovered ?? undefined, checks }
  const view = render(<ConnectionSettings {...props} />)
  await waitFor(() => expect(screen.getByLabelText('Camera username')).toBeEnabled())
  return { ...view, props }
}

it('uses one monitored hostname for all detected services without changing policy or requiring password re-entry', async () => {
  await open()
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(`rtsp://${hostname}:8554/stream2`)
  expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent(detected.onvif_url)
  expect(screen.getByLabelText('ONVIF events origin')).toHaveTextContent(detected.onvif_events_origin)
  expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
  expect(screen.getByLabelText('Camera password')).not.toHaveAttribute('aria-invalid')
  expect(puts()).toHaveLength(0)
})

it('updates detected ports while preserving the saved router identity and explicit credential authorization', async () => {
  const discovered = { ...detected, rtsp_url: `rtsp://${hostname}:9554/stream1` }
  await open(discovered)
  await waitFor(() => expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(`rtsp://${hostname}:9554/stream2`))
  fireEvent.submit(screen.getByRole('form'))
  expect(screen.getByRole('alert')).toHaveTextContent('Camera destination changed')
  expect(puts()).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'explicit-camera-password' } })
  fireEvent.submit(screen.getByRole('form'))
  await screen.findByText(/^Connections saved\./)
  expect(JSON.parse(String(puts()[0][1]?.body))).toMatchObject({
    router_url: 'http://192.168.1.46', rtsp_url: 'rtsp://192.168.1.46:9554/stream2',
    camera_password: 'explicit-camera-password', router_password: null,
  })
  expect(screen.getByLabelText('RTSP URL')).not.toHaveTextContent('192.168.1.46')
  expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
})

it('reconsiders the same mappings after working video becomes unavailable', async () => {
  const discovered = { ...detected, rtsp_url: `rtsp://${hostname}:9554/stream1` }
  const { rerender, props } = await open(discovered, video('ok'))
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(':8554/stream2')
  rerender(<ConnectionSettings {...props} checks={video('error')} />)
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(':9554/stream2')
})

it('refreshes auto-derived addresses without discarding entered account credentials', async () => {
  const { rerender, props } = await open({ ...detected, rtsp_url: `rtsp://${hostname}:9554/stream1` })
  fireEvent.change(screen.getByLabelText('Camera username'), { target: { value: 'my-account-draft' } })
  fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'my-password-draft' } })
  rerender(<ConnectionSettings {...props} discovered={{ ...detected, rtsp_url: `rtsp://${hostname}:9555/stream1` }} />)
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(':9555/stream2')
  expect(screen.getByLabelText('Camera username')).toHaveValue('my-account-draft')
  expect(screen.getByLabelText('Camera password')).toHaveValue('my-password-draft')
  expect(puts()).toHaveLength(0)
})

it('can discover first-time endpoints after the user starts entering the camera account', async () => {
  Object.assign(saved.values, { rtsp_url: '', onvif_url: '', onvif_events_origin: '', camera_username: '' })
  saved.camera_password_set = false
  const { rerender, props } = await open(null)
  fireEvent.change(screen.getByLabelText('Camera username'), { target: { value: 'first-account' } })
  fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'first-password' } })
  rerender(<ConnectionSettings {...props} discovered={detected} />)
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(detected.rtsp_url)
  fireEvent.submit(screen.getByRole('form'))
  await screen.findByText(/^Connections saved\./)
  expect(JSON.parse(String(puts()[0][1]?.body))).toMatchObject({
    camera_username: 'first-account', camera_password: 'first-password', rtsp_url: 'rtsp://192.168.1.46:8554/stream1',
  })
})

it('does not apply discovery to a camera selector edited by the user', async () => {
  const { rerender, props } = await open()
  fireEvent.change(screen.getByLabelText('Camera IPv4'), { target: { value: '192.168.4.3' } })
  rerender(<ConnectionSettings {...props} discovered={{ ...detected, rtsp_url: `rtsp://${hostname}:9554/stream1` }} />)
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(':8554/stream2')
  expect(screen.getByLabelText('Camera IPv4')).toHaveValue('192.168.4.3')
})

it('updates control mappings independently of working video and clears removed optional mappings', async () => {
  const { rerender, props } = await open({ ...detected, onvif_url: `http://${hostname}:9020/onvif/device_service` }, video('ok'))
  await waitFor(() => expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent(':9020/onvif/device_service'))
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(':8554/stream2')
  rerender(<ConnectionSettings {...props} discovered={{ ...detected, onvif_url: '', onvif_events_origin: '' }} />)
  expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent('Not detected')
  expect(screen.getByLabelText('ONVIF events origin')).toHaveTextContent('Not detected')
})


it('ignores a standalone event mapping until its ONVIF control mapping is available', async () => {
  await open({ ...detected, onvif_url: '' })
  await waitFor(() => expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent('Not detected'))
  expect(screen.getByLabelText('ONVIF events origin')).toHaveTextContent('Not detected')
  fireEvent.submit(screen.getByRole('form'))
  await screen.findByText(/^Connections saved\./)
  expect(JSON.parse(String(puts()[0][1]?.body))).toMatchObject({ onvif_url: '', onvif_events_origin: '' })
})

it('moves router-derived endpoints with an explicitly authorized shared router address change', async () => {
  saved.router_transport = undefined
  saved.router_password_set = true
  await open(null)
  fireEvent.change(screen.getByLabelText('Router URL'), { target: { value: 'http://192.168.1.42' } })
  expect(screen.getByLabelText('RTSP URL')).toHaveTextContent('rtsp://192.168.1.42:8554/stream2')
  expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent('http://192.168.1.42:2020/onvif/device_service')
  fireEvent.change(screen.getByLabelText('Router password'), { target: { value: 'explicit-router-password' } })
  fireEvent.submit(screen.getByRole('form'))
  expect(screen.getByRole('alert')).toHaveTextContent('Camera destination changed')
  expect(puts()).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'explicit-camera-password' } })
  fireEvent.submit(screen.getByRole('form'))
  await screen.findByText(/^Connections saved\./)
  expect(JSON.parse(String(puts()[0][1]?.body))).toMatchObject({
    router_url: 'http://192.168.1.42', rtsp_url: 'rtsp://192.168.1.42:8554/stream2',
    onvif_url: 'http://192.168.1.42:2020/onvif/device_service',
    router_password: 'explicit-router-password', camera_password: 'explicit-camera-password',
  })
})
