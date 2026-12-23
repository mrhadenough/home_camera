import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { api } from './api'
import type { ConnectionStatus } from './api'
import { connectionSettings, connectionStatus, liveCamera, response, responses } from './test-fixtures'
import { MockSocket, mockStreamingBrowser } from './live-test-fixtures'

const ready = (): ConnectionStatus => structuredClone(connectionStatus) as ConnectionStatus
function failure(id: string, fields: string[], detail: string, status = 'error'): ConnectionStatus {
  const value = ready()
  Object.assign(value.checks.find(c => c.id === id)!, { fields, detail, status })
  return value
}
let status: ConnectionStatus
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  mockStreamingBrowser()
  status = ready()
  fetchMock = vi.fn<typeof fetch>(async url => {
    if (url === '/api/settings/connection-status') return response(status)
    if (url === '/api/camera') return response(liveCamera)
    if (url === '/api/settings/connections') return response({ ...connectionSettings, camera_password_set: true, values: { ...connectionSettings.values, camera_mode: 'live', camera_username: 'local-user', rtsp_url: 'rtsp://192.168.1.20/stream1', onvif_url: 'http://192.168.1.20:2020/onvif/device_service' } })
    return response(responses[String(url)])
  })
  vi.stubGlobal('fetch', fetchMock)
})

async function openSettings() {
  render(<App />)
  await screen.findByRole('heading', { name: 'Camera' })
  fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
  await screen.findByLabelText('Camera password')
}

describe('automatic connection checklist', () => {
  it('removes the live intro, keeps connection checks inside the viewer header, and badges Settings', async () => {
    status = failure('credentials', ['camera_username', 'camera_password'], 'Camera login was rejected. Check your local Camera Account.')
    render(<App />)
    const badge = await screen.findByRole('img', { name: 'Settings need attention' })
    expect(screen.getByRole('button', { name: 'Settings' })).toContainElement(badge)
    expect(screen.queryByText('Live view')).not.toBeInTheDocument()
    expect(screen.queryByText('Watch and control your camera.')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Camera configuration notice')).not.toBeInTheDocument()
    const header = document.querySelector('.viewer-top')!
    expect(within(header as HTMLElement).getByRole('button', { name: 'Camera account' })).toBeInTheDocument()
    expect(screen.queryByText('Loading server diagnostics…')).not.toBeInTheDocument()
    fireEvent.click(within(header as HTMLElement).getByRole('button', { name: 'Camera account' }))
    await screen.findByLabelText('Camera password')
    expect(screen.getByRole('region', { name: 'Setup checklist' })).toHaveTextContent('Camera login was rejected')
    expect(screen.getByLabelText('Camera password')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Camera username')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('RTSP URL')).not.toHaveAttribute('aria-invalid')
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    fireEvent.click(screen.getByRole('button', { name: 'Show input ↓' }))
    expect(screen.getByLabelText('Camera username')).toHaveFocus()
  })

  it('does not claim the password is wrong or highlight it when the camera address is unreachable', async () => {
    status = failure('video', ['rtsp_url'], 'Camera address did not respond. Check power and the video address; password not verified.')
    Object.assign(status.checks.find(c => c.id === 'credentials')!, { status: 'unknown', detail: 'Camera account has not been tested.' })
    await openSettings()
    expect(screen.getByLabelText('RTSP URL')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Camera password')).not.toHaveAttribute('aria-invalid')
    expect(screen.getByRole('region', { name: 'Setup checklist' })).toHaveTextContent('password not verified')
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false)
  })

  it('automatically refreshes status without overwriting an unsaved account or replaying commands', async () => {
    vi.useFakeTimers()
    try {
      status = failure('video', ['rtsp_url'], 'Video address is unreachable.')
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      fireEvent.change(screen.getByLabelText('Camera username'), { target: { value: 'keep-this-draft' } })
      fireEvent.change(screen.getByLabelText('Camera password'), { target: { value: 'unsaved-password' } })
      status = failure('credentials', ['camera_username', 'camera_password'], 'Camera login was rejected.')
      await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
      expect(screen.getByLabelText('Camera username')).toHaveValue('keep-this-draft')
      expect(screen.getByLabelText('Camera password')).toHaveValue('unsaved-password')
      expect(screen.getByLabelText('Camera password')).toHaveAttribute('aria-invalid', 'true')
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/settings/connections')).toHaveLength(1)
      expect(fetchMock.mock.calls.filter(([url]) => url === '/api/settings/connection-status')).toHaveLength(2)
      expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false)
      expect(fetchMock.mock.calls.some(([url]) => url === '/api/ptz')).toBe(false)
    } finally { vi.useRealTimers() }
  })

  it('clears the navigation badge after recovery without remounting video', async () => {
    vi.useFakeTimers()
    try {
      status = failure('video', ['rtsp_url'], 'Waiting for camera.', 'waiting')
      render(<App />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(screen.getByRole('img', { name: 'Settings need attention' })).toBeInTheDocument()
      expect(MockSocket.instances).toHaveLength(1)
      status = ready()
      await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
      expect(screen.queryByRole('img', { name: 'Settings need attention' })).not.toBeInTheDocument()
      expect(MockSocket.instances).toHaveLength(1)
    } finally { vi.useRealTimers() }
  })

  it('opens advanced options and focuses the exact input from the compact checklist', async () => {
    status = failure('control', ['onvif_url'], 'Check the movement address. Video is not blocked.')
    await openSettings()
    const input = screen.getByLabelText('ONVIF URL')
    fireEvent.click(screen.getByRole('button', { name: /Pan & tilt: Needs attention/ }))
    expect(input.closest('details')).toHaveAttribute('open')
    expect(input).toHaveFocus()
    expect(screen.getByLabelText('Camera password')).not.toHaveAttribute('aria-invalid')
  })

  it('reports diagnostics failures with automatic retry and keeps raw error responses out of the UI', async () => {
    fetchMock.mockImplementation(async url => url === '/api/settings/connection-status' ? response({ detail: 'private upstream error' }, 502) : response(url === '/api/camera' ? liveCamera : responses[String(url)]))
    await openSettings()
    await waitFor(() => expect(screen.getByRole('region', { name: 'Setup checklist' })).toHaveTextContent('Retrying automatically'))
    expect(document.body).not.toHaveTextContent('private upstream error')
  })

  it.each([
    { checks: [] },
    { checks: ready().checks.map(c => ({ ...c, status: 'verified-password' })) },
    { checks: ready().checks.map(c => ({ ...c, fields: ['arbitrary_field'] })) },
    { checks: ready().checks.map(c => ({ ...c, id: 'video' })) },
  ])('rejects invalid diagnostic contracts instead of assuming a working camera', async invalid => {
    fetchMock.mockResolvedValueOnce(response(invalid))
    await expect(api.connectionStatus()).rejects.toThrow('No camera state has been assumed')
  })
})
