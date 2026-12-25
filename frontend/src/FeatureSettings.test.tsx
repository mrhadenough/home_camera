import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FeatureSettings from './FeatureSettings'
import { api } from './api'
import { featureSettings, response, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>(async (_url, init) => response(init?.method === 'PUT'
    ? { ...featureSettings, values: JSON.parse(init.body as string) } : featureSettings))
  vi.stubGlobal('fetch', fetchMock)
})

async function open(props = {}) {
  const onSaved = vi.fn(), onExpired = vi.fn()
  const view = render(<FeatureSettings session={session} onSaved={onSaved} onExpired={onExpired} {...props} />)
  await screen.findByRole('checkbox', { name: 'Motion history' })
  return { ...view, onSaved, onExpired }
}

describe('Runtime settings', () => {
  // Record on motion and Notify in Slack on motion are switches in their own card; this form only follows them.
  const serverHas = (values: Partial<typeof featureSettings.values>) => fetchMock.mockResolvedValueOnce(response({ ...featureSettings, values: { ...featureSettings.values, ...values } }))
  const box = (name: string) => screen.getByRole('checkbox', { name })
  it('makes pictures and videos separate opt-ins that follow the motion switches', async () => {
    const user = userEvent.setup()
    serverHas({ onvif_events_enabled: true, slack_notifications_enabled: true })
    await open()
    expect(screen.queryByRole('checkbox', { name: 'Record on motion' })).not.toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'Send notifications' })).not.toBeInTheDocument()
    for (const name of ['Include pictures', 'Include videos']) expect(box(name)).not.toBeChecked()
    expect(box('Include pictures')).toBeEnabled()
    expect(box('Include videos')).toBeDisabled() // Needs motion clips.
    expect(box('Include videos')).toHaveAccessibleDescription(/Record on motion/)
    await user.click(box('Include pictures'))
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(JSON.parse(String(fetchMock.mock.lastCall?.[1]?.body))).toMatchObject({ slack_notifications_enabled: true, slack_pictures_enabled: true, slack_videos_enabled: false })
  })
  it('offers videos only with both motion switches on, and drops extras when Motion history goes off', async () => {
    const user = userEvent.setup()
    serverHas({ onvif_events_enabled: true, motion_recording_enabled: true, slack_notifications_enabled: true, slack_pictures_enabled: true })
    await open()
    expect(box('Include videos')).toBeEnabled()
    await user.click(box('Include videos'))
    await user.click(box('Motion history'))
    expect(box('Include pictures')).not.toBeChecked()
    expect(box('Include videos')).not.toBeChecked()
  })
  it('keeps Slack options off until notifications are on', async () => {
    await open()
    expect(box('Include pictures')).toBeDisabled()
    expect(box('Include pictures')).toHaveAccessibleDescription(/Notify in Slack on motion/)
    expect(box('Include videos')).toBeDisabled()
  })
  it('saves explicit switches with CSRF and disarms motion when a dependency is turned off', async () => {
    const user = userEvent.setup()
    serverHas({ onvif_events_enabled: true, motion_recording_enabled: true })
    const { onSaved } = await open()
    expect(screen.getByRole('slider', { name: 'Pan & tilt speed' })).toHaveValue('1')
    expect(screen.getByText('100%')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save settings' })).toBeDisabled()
    await user.click(box('Recording'))
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Settings saved')
    expect(onSaved).toHaveBeenCalledOnce()
    expect(fetchMock).toHaveBeenLastCalledWith('/api/settings', expect.objectContaining({
      method: 'PUT', headers: expect.objectContaining({ 'X-CSRF-Token': session.csrf_token, 'If-Match': '0' }),
      body: JSON.stringify({ ...featureSettings.values, recording_enabled: false, onvif_events_enabled: true, motion_recording_enabled: false }),
    }))
    await user.click(box('Recording'))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('reconciles server state after a failed save before permitting more changes', async () => {
    const user = userEvent.setup()
    await open()
    fireEvent.change(screen.getByRole('slider', { name: 'Pan & tilt speed' }), { target: { value: '0.5' } })
    fetchMock.mockResolvedValueOnce(response({}, 409))
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Stop any active recording')
    expect(screen.getByRole('slider')).toHaveValue('0.5')
    expect(screen.getByRole('button', { name: 'Save settings' })).toBeDisabled()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    fetchMock.mockResolvedValueOnce(response({ ...featureSettings, revision: 1, values: { ...featureSettings.values, ptz_velocity: 0.5 } }))
    await user.click(screen.getByRole('button', { name: 'Reload settings' }))
    await waitFor(() => expect(screen.getByRole('slider')).toBeEnabled())
    expect(screen.getByRole('slider')).toHaveValue('0.5')
    fireEvent.change(screen.getByRole('slider'), { target: { value: '0.6' } })
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Settings saved')
  })

  it('loads persisted settings on entry and disables unavailable features', async () => {
    fetchMock.mockResolvedValueOnce(response({ ...featureSettings,
      values: { ...featureSettings.values, recording_enabled: false }, availability: { events: false, recording: false, ptz: false, slack: false } }))
    await open()
    expect(screen.getByRole('checkbox', { name: 'Recording' })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'Motion history' })).toBeDisabled()
    expect(screen.getByRole('slider')).toBeDisabled()
    expect(screen.getByText('Recording limits').parentElement).not.toHaveAttribute('open')
    const count = fetchMock.mock.calls.length
    vi.useFakeTimers()
    try { await act(async () => { await vi.advanceTimersByTimeAsync(60000) }) } finally { vi.useRealTimers() }
    expect(fetchMock).toHaveBeenCalledTimes(count)
  })

  it('allows retry after load failure and expires on a refused save', async () => {
    fetchMock.mockResolvedValueOnce(response({}, 503))
    const user = userEvent.setup()
    const onExpired = vi.fn()
    render(<FeatureSettings session={{ ...session, auth_disabled: true }} onExpired={onExpired} onSaved={vi.fn()} />)
    await user.click(await screen.findByRole('button', { name: 'Retry settings' }))
    await user.click(await screen.findByRole('checkbox', { name: 'Motion history' }))
    fetchMock.mockResolvedValueOnce(response({}, 403))
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    await waitFor(() => expect(onExpired).toHaveBeenCalledOnce())
  })

  it('does not duplicate pending saves or apply responses after unmount', async () => {
    const user = userEvent.setup()
    const { unmount, onSaved } = await open()
    await user.click(screen.getByRole('checkbox', { name: 'Motion history' }))
    let resolve!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(r => { resolve = r }))
    await user.dblClick(screen.getByRole('button', { name: 'Save settings' }))
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(1)
    unmount()
    await act(async () => resolve(response(featureSettings)))
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('shows a committed enable after a lost response rather than letting an old Off baseline hide it', async () => {
    const user = userEvent.setup()
    await open()
    await user.click(screen.getByRole('checkbox', { name: 'Motion history' }))
    fetchMock.mockRejectedValueOnce(new TypeError('response lost'))
    await user.click(screen.getByRole('button', { name: 'Save settings' }))
    await screen.findByRole('alert')
    expect(screen.getByRole('checkbox', { name: 'Motion history' })).toBeDisabled()
    fetchMock.mockResolvedValueOnce(response({ ...featureSettings, revision: 1, values: { ...featureSettings.values, onvif_events_enabled: true } }))
    await user.click(screen.getByRole('button', { name: 'Reload settings' }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'Motion history' })).toBeEnabled())
    expect(screen.getByRole('checkbox', { name: 'Motion history' })).toBeChecked()
    await user.click(screen.getByRole('checkbox', { name: 'Motion history' }))
    expect(screen.getByRole('button', { name: 'Save settings' })).toBeEnabled()
  })


  it('validates feature responses and requests without assuming success', async () => {
    fetchMock.mockResolvedValueOnce(response({ ...featureSettings, values: { ...featureSettings.values, motion_recording_enabled: true } }))
    await expect(api.settings()).rejects.toThrow('does not match')
    expect(() => api.setSettings({ ...featureSettings.values, ptz_velocity: Number.NaN }, session.csrf_token, 0)).toThrow('Invalid feature settings')
    expect(() => api.setSettings(featureSettings.values, '', 0)).toThrow('CSRF')
    expect(() => api.setSettings(featureSettings.values, session.csrf_token, -1)).toThrow('revision')
  })
})
